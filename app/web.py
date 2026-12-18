#!/usr/bin/env python3
"""KI-Gateway Web-Oberfläche (Benutzer kiweb, nur 127.0.0.1:8080, nach außen über Caddy/HTTPS).

  /setup          Einrichtungsassistent (mit Einrichtungscode aus install.sh)
  /einstellungen  dieselben Formulare für Admins
  /system         Version, Update, Sicherungen
  /               Seite „KI-Zugang“ für Lehrkräfte (Kalender, Budget-Erhöhung)
  /abrechnung     Monatsabrechnung mit CSV

Privilegierte Schritte (Geheimnisse, LiteLLM, Caddy, Update) gehen als Auftrag an ki-gateway-jobs (root).
kisync wird über eine Path-Unit auf web.json/settings.json angestoßen.
"""
import calendar
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time

import requests
from flask import (Flask, abort, flash, redirect, render_template, request, send_file, session, url_for)
from jinja2 import Environment, FileSystemLoader
from ldap3 import BASE
from ldap3.utils.conv import escape_filter_chars as esc
from werkzeug.middleware.proxy_fix import ProxyFix

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kigw  # noqa: E402

DIENST = "kiweb"
LOGFILE = "/var/log/ki-gateway/web.log"
SCHRITTE = [("linuxmuster", "linuxmuster"), ("modelle", "Anbieter und Modelle"), ("https", "HTTPS"),
            ("budgets", "Budgets und Deckel"), ("rollen", "Rollen"), ("verteilung", "Verteilung")]
PFLICHT = {"linuxmuster", "modelle", "rollen"}
WOCHENTAGE = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
MONATE = ["", "Januar", "Februar", "März", "April", "Mai", "Juni", "Juli",
          "August", "September", "Oktober", "November", "Dezember"]

app = Flask(__name__, template_folder=os.path.join(kigw.APPDIR, "templates"))
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=0, x_proto=1, x_host=1)   # Adresse: echte_ip()
app.secret_key = kigw.geheimnis("web-secret", DIENST) or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict", SESSION_COOKIE_SECURE=True,
                  SESSION_COOKIE_NAME="kigw", PERMANENT_SESSION_LIFETIME=dt.timedelta(hours=8),
                  MAX_CONTENT_LENGTH=600 * 1024 * 1024)   # Update-Pakete enthalten das Image
app.jinja_env.filters["euro"] = lambda x: f"{x:.2f}".replace(".", ",")
app.jinja_env.filters["preis"] = lambda x: f"{x:g}".replace(".", ",") if isinstance(x, (int, float)) else ""
app.jinja_env.filters["euro_genau"] = lambda x: (f"{x:.2f}" if x >= 1 or x == 0 else f"{x:.4f}").replace(".", ",")
# Shell-Skript, kein HTML: kein Escaping; alle eingesetzten Werte sind vorher geprüft (Host, Pfad, Schlüssel)
SKRIPTE = Environment(loader=FileSystemLoader(os.path.join(kigw.APPDIR, "templates")), autoescape=False,  # noqa: S701
                      keep_trailing_newline=True)
FEHLVERSUCHE = {}            # Einrichtungscode: Adresse -> Zeitpunkte
ANMELDEFEHLER = {}           # Anmeldung: "ip:<adresse>" / "user:<name>" -> Zeitpunkte
ANMELDE_GRENZEN = {"ip": 20, "user": 5}
ANMELDE_FENSTER = 900        # Sekunden


@app.context_processor
def vorlagen_daten():
    S = kigw.lade_settings()
    return {"S": S, "version": kigw.version(), "schritte": SCHRITTE}


# ---------------------------------------------------------------- Hilfsfunktionen
def protokoll(text):
    try:
        with open(LOGFILE, "a") as f:
            f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {echte_ip()} {session.get('user', '-')}: {text}\n")
    except OSError:
        pass


def ldap():
    return kigw.ldap_dienst(kigw.lade_settings(), DIENST)


def zahl(text, name, mini, maxi):
    try:
        x = float(str(text).replace(",", ".").replace("€", "").strip())
    except ValueError:
        raise kigw.Fehler(f"{name}: bitte eine Zahl eingeben.") from None
    if not mini <= x <= maxi:
        raise kigw.Fehler(f"{name}: erlaubt sind {mini:g} bis {maxi:g}.")
    return round(x, 2)


def liste(text):
    return [t for t in re.split(r"[\s,;]+", text or "") if t]


def datum_aus(wert):
    if isinstance(wert, dt.datetime):
        return wert.astimezone().date()
    t = str(wert or "")[:8]
    return dt.date(int(t[:4]), int(t[4:6]), int(t[6:8])) if t.isdigit() else None


def lade_json(pfad):
    try:
        with open(pfad) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def lade_web():
    d = lade_json(kigw.WEBDATA)
    d.setdefault("termine", {})
    d.setdefault("erhoehungen", {})
    return d


def aendere_web(fn):
    def wrap(d):
        d.setdefault("termine", {})
        d.setdefault("erhoehungen", {})
        return fn(d)
    return kigw.aendere_json(kigw.WEBDATA, wrap)


def token(a, neu=None):
    """Kennung eines Keys für LiteLLM: im Web neu erzeugt (kisync übernimmt ihn gleich), sonst aus dem Zustand."""
    return (neu or {}).get("token") or a.get("token") or kigw.key_token(a["key"])


def litellm(methode, pfad, **kw):
    r = requests.request(methode, kigw.LITELLM_URL + pfad, timeout=kw.pop("timeout", 15),
                         headers={"Authorization": f"Bearer {kigw.geheimnis('master-key', DIENST)}"}, **kw)
    r.raise_for_status()
    return r


def erledigt(schritt):
    def f(S):
        if schritt not in S["erledigt"]:
            S["erledigt"].append(schritt)
    kigw.aendere_settings(f)


def auftrag_pruefen(res):
    if res.get("status") == "fehler":
        raise kigw.Fehler(res.get("meldung", "Fehler"))
    if res.get("status") != "ok":
        raise kigw.Fehler("Der Auftrag läuft noch, bitte in einer Minute neu laden.")
    return res


# ---------------------------------------------------------------- Zugriffsschutz
@app.before_request
def schutz():
    session.permanent = True
    session.setdefault("csrf", secrets.token_hex(16))
    if request.method == "POST" and not hmac.compare_digest(request.form.get("csrf", ""), session["csrf"]):
        abort(400)
    ep = request.endpoint or ""
    if ep in ("health", "zertifikat", "static"):
        return None
    S = kigw.lade_settings()
    if not S["einrichtung_fertig"]:
        if ep == "setup" or (ep in ("abschnitt", "fertigstellen", "server_skript", "system", "system_update",
                                    "system_sicherung", "sicherung_laden", "auftrag_status") and session.get("setup_ok")):
            return None
        return redirect(url_for("setup"))
    if ep in ("login", "setup"):
        return None
    if "user" not in session:
        return redirect(url_for("login"))
    if session.get("nur_zugang") and ep not in ("mein_zugang", "key_erzeugen", "logout"):
        return redirect(url_for("mein_zugang"))       # Azubis sehen nur ihren eigenen Zugang
    return None


def echte_ip():
    """Adresse des Rechners: Caddy hängt sie an X-Forwarded-For an; hinter einem Reverse Proxy (HAProxy)
    steht davor die Adresse, die der Proxy gemeldet hat."""
    kette = [t.strip() for t in request.headers.get("X-Forwarded-For", "").split(",") if t.strip()]
    if kigw.lade_settings()["https"]["modus"] == "proxy" and len(kette) >= 2:
        return kette[-2]
    return kette[-1] if kette else (request.remote_addr or "-")


def anmeldung_gebremst(ip, user):
    jetzt = time.time()
    for k in list(ANMELDEFEHLER):
        ANMELDEFEHLER[k] = [t for t in ANMELDEFEHLER[k] if t > jetzt - ANMELDE_FENSTER]
        if not ANMELDEFEHLER[k]:
            del ANMELDEFEHLER[k]
    return (len(ANMELDEFEHLER.get(f"ip:{ip}", [])) >= ANMELDE_GRENZEN["ip"]
            or len(ANMELDEFEHLER.get(f"user:{user}", [])) >= ANMELDE_GRENZEN["user"])


def anmeldung_fehlgeschlagen(ip, user):
    for k in (f"ip:{ip}", f"user:{user}"):
        ANMELDEFEHLER.setdefault(k, []).append(time.time())


def nur_admin():
    if not session.get("admin"):
        abort(403)


def darf_abrechnung():
    if not (session.get("abrechnung") or session.get("admin")):
        abort(403)


@app.route("/health")
def health():
    return {"version": kigw.version(), "einrichtung_fertig": kigw.lade_settings()["einrichtung_fertig"]}


@app.route("/zertifikat")
def zertifikat():
    pfad = os.path.join(kigw.PUBLIC, "ki-gateway-ca.crt")
    if not os.path.exists(pfad):
        abort(404)
    return send_file(pfad, mimetype="application/x-x509-ca-cert", as_attachment=True,
                     download_name="ki-gateway-ca.crt")


# ---------------------------------------------------------------- Einrichtungscode
@app.route("/setup", methods=["GET", "POST"])
def setup():
    S = kigw.lade_settings()
    if session.get("setup_ok") and not S["einrichtung_fertig"]:
        offen = [s for s, _ in SCHRITTE if s not in S["erledigt"]]
        return redirect(url_for("abschnitt", schritt=offen[0] if offen else "verteilung"))
    if request.method == "POST":
        ip = echte_ip()
        versuche = [t for t in FEHLVERSUCHE.get(ip, []) if t > time.time() - 600]
        code = request.form.get("code", "").strip().upper().replace(" ", "")
        soll = open(kigw.SETUPCODE).read().strip() if os.path.exists(kigw.SETUPCODE) else ""
        if len(versuche) >= 10:
            flash("Zu viele Fehlversuche. Bitte 10 Minuten warten.")
        elif soll and hmac.compare_digest(hashlib.sha256(code.encode()).hexdigest(), soll):
            session.clear()
            session.update(setup_ok=True, admin=True, user="einrichtung", name="Einrichtung",
                           csrf=secrets.token_hex(16))
            protokoll("Einrichtungscode verwendet")
            if S["einrichtung_fertig"]:           # Notfallzugang: Code nur einmal gültig
                os.remove(kigw.SETUPCODE)
                flash("Notfallzugang: Bitte unter „Rollen“ einen Admin eintragen. Der Code ist jetzt verbraucht.")
                return redirect(url_for("abschnitt", schritt="rollen"))
            return redirect(url_for("setup"))
        else:
            FEHLVERSUCHE[ip] = versuche + [time.time()]
            protokoll("Einrichtungscode falsch")
            time.sleep(1)
            flash("Der Code stimmt nicht." if soll else "Kein Code aktiv. Auf dem Gateway: sudo ki-gateway neuer-code")
    return render_template("setup_code.html")


# ---------------------------------------------------------------- Abschnitte (Assistent und Einstellungen)
def setup_modus():
    return not kigw.lade_settings()["einrichtung_fertig"]


@app.route("/einstellungen")
def einstellungen():
    nur_admin()
    return redirect(url_for("abschnitt", schritt="linuxmuster"))


@app.route("/einstellungen/<schritt>", methods=["GET", "POST"])
def abschnitt(schritt):
    nur_admin()
    if schritt not in dict(SCHRITTE):
        abort(404)
    zusatz, weiter = {}, False
    if request.method == "POST":
        try:
            zusatz, weiter = HANDLER[schritt](request.form, request.files)
            if zusatz.get("meldung"):
                flash(zusatz["meldung"])
            protokoll(f"Einstellungen {schritt}: {request.form.get('aktion', 'speichern')}")
        except kigw.Fehler as e:
            flash(f"Nicht gespeichert: {e}")
            zusatz = {"bearbeiten": request.form.get("anbieter") if request.form.get("aktion") == "anbieter_speichern" else None}
        except requests.RequestException as e:
            flash(f"Keine Verbindung: {e.__class__.__name__}")
            zusatz = {"bearbeiten": request.form.get("anbieter") if request.form.get("aktion") == "anbieter_speichern" else None}
        if weiter and setup_modus():
            namen = [s for s, _ in SCHRITTE]
            i = namen.index(schritt)
            return redirect(url_for("abschnitt", schritt=namen[min(i + 1, len(namen) - 1)]))
        if weiter or not zusatz.get("bleiben"):
            return redirect(url_for("abschnitt", schritt=schritt, anbieter=zusatz.get("bearbeiten") or None))
    S = kigw.lade_settings()
    zusatz.setdefault("bearbeiten", request.args.get("anbieter"))
    return render_template("abschnitt.html", schritt=schritt, titel=dict(SCHRITTE)[schritt], setup=setup_modus(),
                           z=zusatz, pw_gesetzt=bool(kigw.geheimnis("ldap", DIENST)),
                           letzter_abruf=letzter_abruf(), ips=gateway_ips(), offen=PFLICHT - set(S["erledigt"]), pflicht=PFLICHT,
                           ca_vorhanden=os.path.exists(os.path.join(kigw.PUBLIC, "ki-gateway-ca.crt")),
                           vorlagen=kigw.VORLAGEN, arten=kigw.ARTEN, ssh_port=os.environ.get("KIGW_SSH_PORT", "2222"),
                           frei={f"{m['anbieter']}|{m['modell']}": m for m in S["modelle"]},
                           frei_von={a["id"]: [m["modell"] for m in S["modelle"] if m["anbieter"] == a["id"]]
                                     for a in S["anbieter"]})


def rootdse(server, port, fp):
    conn = kigw.ldap_verbindung({"server": server, "port": port, "fingerprint": fp}, None, None)
    conn.search("", "(objectClass=*)", search_scope=BASE, attributes=["defaultNamingContext"])
    return str(conn.entries[0].defaultNamingContext) if conn.entries else ""


def post_linuxmuster(f, _files):
    server, aktion = f.get("server", "").strip(), f.get("aktion")
    port = int(zahl(f.get("port") or 636, "Port", 1, 65535))
    if not kigw.gueltiger_host(server):
        raise kigw.Fehler("Bitte Adresse des linuxmuster-Servers angeben (z. B. 10.0.0.1).")
    z = kigw.zertifikat_holen(server, port)
    if aktion == "zertifikat":
        basedn = ""
        try:
            basedn = rootdse(server, port, z["fingerprint"])
        except kigw.Fehler:
            pass
        return {"bleiben": True, "zert": z, "server": server, "port": port, "basedn": basedn,
                "binddn": f"CN=global-binduser,OU=Management,OU=GLOBAL,{basedn}" if basedn else ""}, False
    if not f.get("bestaetigt") or f.get("fingerprint") != z["fingerprint"]:
        raise kigw.Fehler("Bitte zuerst „Zertifikat holen“ und den Fingerabdruck bestätigen.")
    pw = f.get("passwort", "") or kigw.geheimnis("ldap", DIENST)
    binddn, basedn = f.get("binddn", "").strip(), f.get("basedn", "").strip()
    if not binddn or not pw:
        raise kigw.Fehler("Lese-Benutzer und Passwort angeben.")
    L = {"server": server, "port": port, "fingerprint": z["fingerprint"]}
    conn = kigw.ldap_verbindung(L, binddn, pw)
    if not basedn:
        conn.search("", "(objectClass=*)", search_scope=BASE, attributes=["defaultNamingContext"])
        basedn = str(conn.entries[0].defaultNamingContext)
    zaehle = lambda filt: sum(1 for e in conn.extend.standard.paged_search(basedn, filt, attributes=["cn"],
                                                                           paged_size=500, generator=False)
                              if e.get("type") == "searchResEntry")
    n_l = zaehle("(&(objectClass=user)(sophomorixRole=teacher))")
    n_s = zaehle("(&(objectClass=user)(sophomorixRole=student))")
    n_p = zaehle("(&(objectClass=group)(sophomorixType=project))")
    if f.get("passwort"):
        auftrag_pruefen(kigw.auftrag("geheimnis", {"name": "ldap", "wert": pw}, warten=30))
    kigw.aendere_settings(lambda s: s["ldap"].update(server=server, port=port, fingerprint=z["fingerprint"],
                                                     basedn=basedn, binddn=binddn))
    erledigt("linuxmuster")
    return {"meldung": f"Verbindung per LDAPS in Ordnung: {n_l} Lehrkräfte, {n_s} Azubis, {n_p} Projekte."}, True


def preis(text, name):
    text = (text or "").strip()
    return None if text == "" else zahl(text, name, 0, 1000)


def post_modelle(f, _files):
    aktion = f.get("aktion", "")
    S = kigw.lade_settings()
    aid = f.get("anbieter", "")
    if aktion == "hinzufuegen":
        v = kigw.VORLAGEN.get(f.get("vorlage", ""))
        if not v:
            raise kigw.Fehler("Bitte eine Vorlage wählen.")
        basis = f.get("vorlage").replace("_", "")[:12]
        neu = next(f"{basis}{n or ''}" for n in range(100) if not kigw.anbieter(S, f"{basis}{n or ''}"))
        eintrag = {"id": neu, "name": v["name"], "art": v["art"], "api_base": v["api_base"],
                   "api_version": v.get("api_version", ""), "key_gesetzt": False,
                   "kosten_vom_anbieter": v.get("kosten_vom_anbieter", False), "avv": False, "verfuegbar": [],
                   "von_hand": []}
        kigw.aendere_settings(lambda s: s["anbieter"].append(eintrag))
        return {"bleiben": True, "bearbeiten": neu,
                "meldung": f"{v['name']} hinzugefügt. Jetzt Adresse und Key eintragen."}, False
    a = kigw.anbieter(S, aid)
    if aktion in ("anbieter_speichern", "anbieter_entfernen", "laden") and not a:
        raise kigw.Fehler("Unbekannter Anbieter.")
    if aktion == "anbieter_entfernen":
        def weg(s):
            s["anbieter"] = [x for x in s["anbieter"] if x["id"] != aid]
            s["modelle"] = [x for x in s["modelle"] if x["anbieter"] != aid]
            for k in ("standardmodell", "ausweichmodell"):
                if s[k].startswith(aid + "/"):
                    s[k] = ""
        kigw.aendere_settings(weg)
        auftrag_pruefen(kigw.auftrag("apply", warten=120))
        return {"meldung": f"{a['name']} entfernt, sein Key ist gelöscht."}, False
    if aktion == "anbieter_speichern":
        name = f.get("name", "").strip()[:60] or a["name"]
        base = f.get("api_base", "").strip().rstrip("/")
        if a["art"] != "anthropic" and not kigw.gueltige_base(base):
            raise kigw.Fehler("Adresse: https://… (http:// nur für Server im Schulnetz).")
        version = f.get("api_version", "").strip()
        if version and not re.fullmatch(r"[0-9a-z.-]{4,30}", version):
            raise kigw.Fehler("Ungültige API-Version.")
        key = f.get("key", "").strip()
        if key and (len(key) > 400 or not key.isprintable() or " " in key):
            raise kigw.Fehler("Bitte den Key ohne Leerzeichen einfügen.")
        von_hand = [m for m in liste(f.get("von_hand", "")) if kigw.MODELL_RE.match(m)]
        test = dict(a, api_base=base, api_version=version)
        ids = a["verfuegbar"]
        if key or not a["key_gesetzt"]:
            ids = kigw.modelle_abrufen(test, key)        # prüft zugleich den Key
        if not ids and not von_hand and a["art"] != "azure":
            raise kigw.Fehler("Der Anbieter meldet keine Modelle. Modelle bitte von Hand eintragen.")

        def setzen(s):
            x = kigw.anbieter(s, aid)
            x.update(name=name, api_base=base, api_version=version, von_hand=von_hand,
                     verfuegbar=sorted(set(ids)), avv=bool(f.get("avv")),
                     kosten_vom_anbieter=bool(f.get("kosten_vom_anbieter")))
            if key:
                x["key_gesetzt"] = True
        kigw.aendere_settings(setzen)
        if key:
            auftrag_pruefen(kigw.auftrag("geheimnis", {"name": f"anbieter:{aid}", "wert": key}, warten=120))
        else:
            auftrag_pruefen(kigw.auftrag("apply", warten=120))
        return {"meldung": f"{name} gespeichert: {len(set(ids) | set(von_hand))} Modelle verfügbar. "
                           "Unten auswählen und freigeben."}, False
    if aktion == "laden":
        res = auftrag_pruefen(kigw.auftrag("modelle", {"anbieter": aid}, warten=40))
        kigw.aendere_settings(lambda s: kigw.anbieter(s, aid).update(verfuegbar=res["modelle"]))
        return {"meldung": f"{a['name']}: {res['meldung']}"}, False
    if aktion == "test":
        t0 = time.time()
        r = litellm("POST", "/v1/chat/completions", timeout=180, json={
            "model": "schul-modell", "messages": [{"role": "user", "content": "Antworte nur mit: Hallo Schule"}]})
        d = r.json()
        text = (d["choices"][0]["message"].get("content") or "").strip()
        kosten = float(r.headers.get("x-litellm-response-cost") or 0)
        return {"meldung": f"Testanfrage an schul-modell ({d.get('model', '?')}) in {time.time() - t0:.1f} s: "
                           f"„{text[:200]}“ - Kosten {kosten:.6f} €".replace(".", ",")}, False

    # Modellauswahl speichern
    modelle, namen = [], {}
    for x in S["anbieter"]:
        for m in sorted(set(x["verfuegbar"]) | set(x.get("von_hand", []))):
            k = f"{x['id']}|{m}"
            az, lk = bool(f.get("az|" + k)), bool(f.get("lk|" + k))
            if not (az or lk):
                continue
            if not x.get("avv"):
                raise kigw.Fehler(f"{x['name']}: Erst „Auftragsverarbeitung/Datenschutz geprüft“ bestätigen.")
            if m in namen:
                raise kigw.Fehler(f"Das Modell {m} ist bei {namen[m]} und {x['name']} freigegeben. Nur bei einem.")
            namen[m] = x["name"]
            pe, pa = preis(f.get("pe|" + k), f"Preis Eingabe {m}"), preis(f.get("pa|" + k), f"Preis Ausgabe {m}")
            if not x.get("kosten_vom_anbieter") and (pe is None or pa is None):
                raise kigw.Fehler(f"{m}: {x['name']} meldet keine Kosten. Bitte Preise in Euro pro 1 Mio. Tokens "
                                  "eintragen (0 für einen eigenen Server ohne Kosten).")
            modelle.append({"anbieter": x["id"], "modell": m, "azubis": az, "lehrkraefte": lk,
                            "preis_ein": pe, "preis_aus": pa})
    std, aus = f.get("standard", ""), f.get("ausweich", "")
    frei = {f"{x['anbieter']}/{x['modell']}": x for x in modelle}
    if std not in frei or not frei[std]["azubis"]:
        raise kigw.Fehler("Das Standardmodell (schul-modell) muss für Azubis freigegeben sein.")
    if aus and (aus not in frei or aus == std):
        raise kigw.Fehler("Das Ausweichmodell muss freigegeben sein und sich vom Standardmodell unterscheiden.")
    kigw.aendere_settings(lambda s: s.update(modelle=modelle, standardmodell=std, ausweichmodell=aus))
    auftrag_pruefen(kigw.auftrag("apply", warten=120))
    erledigt("modelle")
    return {"meldung": f"{len(modelle)} Modelle freigegeben, schul-modell = {std.split('/', 1)[1]}"
                       + (f", Ausweichmodell {aus.split('/', 1)[1]}" if aus else "")
                       + ". LiteLLM startet neu (ca. 30 Sekunden)."}, True


def post_https(f, files):
    host = f.get("hostname", "").strip().lower()
    modus = f.get("modus", "intern")
    email = f.get("email", "").strip()
    if host and not kigw.gueltiger_host(host):
        raise kigw.Fehler("Ungültiger Hostname.")
    proxy_ips = f.get("proxy_ips", "").strip()
    if modus == "proxy" and not all(re.fullmatch(r"[0-9a-fA-F.:]+(/\d{1,3})?", p) for p in liste(proxy_ips) or ["-"]):
        raise kigw.Fehler("Proxy: bitte die IP-Adresse(n) des Reverse Proxy angeben, z. B. 10.0.0.254.")
    if modus not in ("intern", "letsencrypt", "eigen", "proxy"):
        raise kigw.Fehler("Bitte eine Zertifikatsart wählen.")
    if modus == "letsencrypt" and (not re.fullmatch(r"[^@\s\"{}]+@[^@\s\"{}]+\.[a-z]{2,}", email) or "." not in host):
        raise kigw.Fehler("Let's Encrypt braucht einen öffentlichen Hostnamen und eine E-Mail-Adresse.")
    cert = files.get("cert")
    key = files.get("key")
    kigw.aendere_settings(lambda s: s["https"].update(hostname=host, modus=modus, email=email, proxy_ips=proxy_ips))
    if modus == "eigen" and cert and cert.filename:
        res = kigw.auftrag("tls", {"cert": cert.read(100000).decode("utf-8", "replace"),
                                   "key": key.read(100000).decode("utf-8", "replace") if key else ""}, warten=60)
    else:
        res = kigw.auftrag("apply", warten=60)
    auftrag_pruefen(res)
    erledigt("https")
    adresse = f"https://{host}" if host else "die IP-Adresse"
    return {"meldung": f"HTTPS übernommen. Das Gateway ist erreichbar unter {adresse}; "
                       f"die Keys zeigen auf {adresse}/v1."}, True


def post_budgets(f, _files):
    praefix = f.get("praefix", "").strip()
    if not re.fullmatch(r"[a-z0-9_]{2,20}", praefix):
        raise kigw.Fehler("Präfix: nur Kleinbuchstaben, Ziffern und _, z. B. p_ki_.")
    A = {"praefix": praefix,
         "standard_tage": int(zahl(f.get("standard_tage"), "Laufzeit ohne Zahl", 1, 60)),
         "max_tage": int(zahl(f.get("max_tage"), "Höchste Laufzeit", 1, 365)),
         "tagesbudget": zahl(f.get("tagesbudget"), "Tagesbudget", 0.01, 100),
         "rpm": int(zahl(f.get("rpm"), "Anfragen pro Minute", 1, 1000)),
         "max_tagesbudget": zahl(f.get("max_tagesbudget"), "Obergrenze", 0.01, 500),
         "schritt": zahl(f.get("schritt"), "Erhöhungsschritt", 0.01, 50)}
    if A["max_tagesbudget"] < A["tagesbudget"] or A["max_tage"] < A["standard_tage"]:
        raise kigw.Fehler("Obergrenzen dürfen nicht kleiner als die Standardwerte sein.")
    D = {"tag": zahl(f.get("deckel_tag"), "Tagesdeckel", 0, 100000),
         "woche": zahl(f.get("deckel_woche"), "Wochendeckel", 0, 100000)}
    gruppe = f.get("nur_gruppe", "").strip()
    if gruppe:
        if not kigw.NAME_RE.match(gruppe):
            raise kigw.Fehler("Ungültiger Gruppenname.")
        c = ldap()
        c.search(kigw.lade_settings()["ldap"]["basedn"], f"(&(objectClass=group)(cn={esc(gruppe)}))", attributes=["cn"])
        if not c.entries:
            raise kigw.Fehler(f"Gruppe {gruppe} gibt es in linuxmuster nicht.")
    LK = {"aktiv": bool(f.get("lk_aktiv")), "monatsbudget": zahl(f.get("lk_budget"), "Monatsbudget", 0.01, 1000),
          "rpm": int(zahl(f.get("lk_rpm"), "Anfragen pro Minute (Lehrkräfte)", 1, 1000)),
          "deckel_monat": zahl(f.get("lk_deckel"), "Monatsdeckel Lehrkräfte", 0, 100000), "nur_gruppe": gruppe}

    monate = int(zahl(f.get("einzelbuchungen_monate", "0"), "Löschfrist", 0, 120))
    if 0 < monate < 2:
        raise kigw.Fehler("Löschfrist: mindestens 2 Monate (oder 0 = nicht löschen), damit die Abrechnung vollständig ist.")

    def setzen(s):
        s["azubis"].update(A)
        s["deckel"].update(D)
        s["lehrkraefte"].update(LK)
        s["datenschutz"]["einzelbuchungen_monate"] = monate
    kigw.aendere_settings(setzen)
    erledigt("budgets")
    return {"meldung": "Budgets und Deckel gespeichert. kisync übernimmt sie sofort."}, True


def post_rollen(f, _files):
    S = kigw.lade_settings()
    R = {"admin_gruppe": f.get("admin_gruppe", "").strip(), "admin_benutzer": liste(f.get("admin_benutzer", "").lower()),
         "abrechnung_gruppe": f.get("abrechnung_gruppe", "").strip(),
         "abrechnung_benutzer": liste(f.get("abrechnung_benutzer", "").lower())}
    if not R["admin_gruppe"] and not R["admin_benutzer"]:
        raise kigw.Fehler("Mindestens einen Admin (Benutzer oder Gruppe) eintragen, sonst kommt niemand mehr hinein.")
    c = ldap()
    for g in filter(None, (R["admin_gruppe"], R["abrechnung_gruppe"])):
        if not kigw.NAME_RE.match(g):
            raise kigw.Fehler(f"Ungültiger Gruppenname: {g}")
        c.search(S["ldap"]["basedn"], f"(&(objectClass=group)(cn={esc(g)}))", attributes=["cn"])
        if not c.entries:
            raise kigw.Fehler(f"Gruppe {g} gibt es in linuxmuster nicht.")
    for u in R["admin_benutzer"] + R["abrechnung_benutzer"]:
        if not kigw.NAME_RE.match(u):
            raise kigw.Fehler(f"Ungültiger Benutzername: {u}")
        c.search(S["ldap"]["basedn"], f"(&(objectClass=user)(sAMAccountName={esc(u)}))", attributes=["cn"])
        if not c.entries:
            raise kigw.Fehler(f"Benutzer {u} gibt es in linuxmuster nicht.")
    name = f.get("schulname", "").strip()[:120]
    logo = f.get("logo", "").strip()
    if logo and not re.fullmatch(r"https://[^\s\"'<>]{3,300}", logo):
        raise kigw.Fehler("Logo-Adresse muss mit https:// beginnen.")

    def setzen(s):
        s["rollen"].update(R)
        s["schule"].update(name=name, logo=logo)
    kigw.aendere_settings(setzen)
    erledigt("rollen")
    return {"meldung": "Rollen gespeichert. Sie gelten ab der nächsten Anmeldung."}, True


def post_verteilung(f, _files):
    adresse = f.get("adresse", "").strip()
    csv = f.get("termine_csv", "").strip()
    home = bool(f.get("home"))
    if (adresse or home) and not kigw.gueltiger_host(adresse):
        raise kigw.Fehler("Bitte die Adresse angeben, unter der der Schulserver das Gateway erreicht.")
    if not re.fullmatch(r"/[A-Za-z0-9._/-]{1,250}", csv):
        raise kigw.Fehler("Pfad der Terminliste: absoluter Pfad ohne Leerzeichen.")
    kigw.aendere_settings(lambda s: s["verteilung"].update(adresse=adresse, termine_csv=csv, home=home))
    erledigt("verteilung")
    if home:
        return {"meldung": "Gespeichert. Jetzt das Skript für den Schulserver herunterladen."}, False
    return {"meldung": "Gespeichert. Keys gibt es nur unter „Mein KI-Zugang“; Dateien in den Home-Laufwerken "
                       "werden beim nächsten Abholen entfernt."}, False


HANDLER = {"linuxmuster": post_linuxmuster, "modelle": post_modelle, "https": post_https,
           "budgets": post_budgets, "rollen": post_rollen, "verteilung": post_verteilung}


def gateway_ips():
    """Adressen des Gateways (der Web-Container sieht nur seine eigene; die Steuerung meldet die des Rechners)."""
    return lade_json(kigw.STATUS).get("ips", [])


def letzter_abruf():
    try:
        return dt.datetime.fromtimestamp(os.path.getmtime(os.path.join(kigw.TERMINEDIR, "letzter-abruf")))
    except OSError:
        return None


@app.route("/einstellungen/verteilung/skript")
def server_skript():
    nur_admin()
    S = kigw.lade_settings()
    V = S["verteilung"]
    if not kigw.gueltiger_host(V["adresse"]):
        flash("Zuerst die Adresse des Gateways speichern.")
        return redirect(url_for("abschnitt", schritt="verteilung"))
    hostkey = " ".join(open(os.path.join(kigw.SSHDIR, "ssh_host_ed25519_key.pub")).read().split()[:2])
    port = int(os.environ.get("KIGW_SSH_PORT", "2222"))
    text = SKRIPTE.get_template("server-skript.sh").render(
        gw=V["adresse"], port=port, csv=V["termine_csv"], hostkey=hostkey, version=kigw.version(),
        datum=f"{dt.datetime.now():%d.%m.%Y %H:%M}",
        key_keys=kigw.geheimnis("verteilung_keys", DIENST), key_termine=kigw.geheimnis("verteilung_termine", DIENST))
    protokoll("Server-Skript heruntergeladen")
    return text, 200, {"Content-Type": "text/x-shellscript; charset=utf-8",
                       "Content-Disposition": "attachment; filename=ki-gateway-server.sh"}


@app.post("/setup/fertig")
def fertigstellen():
    nur_admin()
    S = kigw.lade_settings()
    fehlt = [dict(SCHRITTE)[s] for s in PFLICHT if s not in S["erledigt"]]
    if fehlt:
        flash("Noch offen: " + ", ".join(fehlt))
        return redirect(url_for("setup"))
    kigw.aendere_settings(lambda s: s.update(einrichtung_fertig=True))
    if os.path.exists(kigw.SETUPCODE):
        os.remove(kigw.SETUPCODE)
    protokoll("Einrichtung abgeschlossen")
    session.clear()
    flash("Einrichtung abgeschlossen. Bitte mit dem linuxmuster-Konto eines Admins anmelden.")
    return redirect(url_for("login"))


# ---------------------------------------------------------------- System: Version, Update, Sicherungen
def litellm_version():
    """LiteLLM nennt seine Version in der API-Beschreibung (die Health-Seiten nicht mehr)."""
    try:
        r = requests.get(kigw.LITELLM_URL + "/openapi.json", timeout=5)
        r.raise_for_status()
        return f"bereit, Version {r.json().get('info', {}).get('version') or '?'}"
    except (requests.RequestException, ValueError):
        return "nicht erreichbar"


REPO = os.environ.get("KIGW_REPO", "ahe-wara/ki-gateway")
_NEUESTE = {}                                     # {"zeit": ..., "wert": ...}: GitHub höchstens alle 6 Stunden fragen


def neueste_version():
    """Neuere Version auf der Release-Seite? {"version", "sicherheit", "url"} oder None.
    Vorabversionen nur, wenn selbst eine Vorabversion läuft. „Sicherheitsupdate“ in den Release-Notizen markiert
    Sicherheitsupdates. Fehler (kein Internet, privates Repository) zeigen einfach nichts an."""
    if _NEUESTE and time.time() - _NEUESTE["zeit"] < (6 * 3600 if _NEUESTE["ok"] else 3600):
        return _NEUESTE["wert"]
    eigene = kigw.version()
    wert, ok = None, False
    try:
        r = requests.get(f"https://api.github.com/repos/{REPO}/releases?per_page=20", timeout=4,
                         headers={"Accept": "application/vnd.github+json"})
        r.raise_for_status()
        kandidaten = [x for x in r.json() if not x.get("draft") and (not x.get("prerelease") or "-" in eigene)
                      and re.fullmatch(r"v?[0-9][0-9A-Za-z.+-]{0,30}", x.get("tag_name", ""))]
        ok = True
        if kandidaten:
            neu = max(kandidaten, key=lambda x: kigw.versionsschluessel(x["tag_name"].lstrip("v")))
            v = neu["tag_name"].lstrip("v")
            if kigw.versionsschluessel(v) > kigw.versionsschluessel(eigene):
                spaeter = [x for x in kandidaten if kigw.versionsschluessel(x["tag_name"].lstrip("v"))
                           > kigw.versionsschluessel(eigene)]
                wert = {"version": v, "url": f"https://github.com/{REPO}/releases/tag/{neu['tag_name']}",
                        "sicherheit": any("sicherheitsupdate" in (x.get("body") or "").lower() for x in spaeter)}
    except Exception as e:                        # nur ein Hinweis: nie die Seite stören
        app.logger.info("Abfrage der Release-Seite: %s", e)
    _NEUESTE.update(zeit=time.time(), ok=ok, wert=wert)
    return wert


@app.route("/system")
def system():
    nur_admin()
    status = lade_json(kigw.STATUS)
    lauf = lade_json(kigw.LETZTER_LAUF)
    sicherungen = []
    for n in sorted(os.listdir(kigw.BACKUPS), reverse=True) if os.path.isdir(kigw.BACKUPS) else []:
        if n.endswith(".tar.gz"):
            p = os.path.join(kigw.BACKUPS, n)
            sicherungen.append({"name": n, "kb": os.path.getsize(p) // 1024,
                                "zeit": dt.datetime.fromtimestamp(os.path.getmtime(p))})
    return render_template("system.html", dienste=status.get("dienste", {}), stand=status.get("zeit"),
                           lite=litellm_version(), sicherungen=sicherungen, lauf=lauf, neu=neueste_version(),
                           auftrag_id=session.get("letzter_auftrag"))


@app.post("/system/update")
def system_update():
    nur_admin()
    aelter = bool(request.form.get("aelter"))
    version = request.form.get("version", "").strip().lstrip("v")
    if version:                                   # online: Image der Version aus dem Register holen
        if not re.fullmatch(r"[0-9][0-9A-Za-z.+-]{0,30}", version):
            flash("Bitte eine Versionsnummer wie 1.0.0 angeben.")
            return redirect(url_for("system"))
        res = kigw.auftrag("update", {"version": version, "aelter": aelter})
        protokoll(f"Update gestartet: Version {version} online")
        return redirect(url_for("auftrag_status", jid=res["id"]))
    datei = request.files.get("paket")
    if not datei or not datei.filename.endswith(".tar.gz"):
        flash("Bitte ein Update-Paket ki-gateway-<version>.tar.gz auswählen oder eine Version angeben.")
        return redirect(url_for("system"))
    uid = secrets.token_hex(8)
    ziel = os.path.join(kigw.UPLOADS, uid + ".tar.gz")
    datei.save(ziel)
    os.chmod(ziel, 0o600)
    res = kigw.auftrag("update", {"upload": uid, "aelter": aelter})
    protokoll(f"Update gestartet: {datei.filename}")
    return redirect(url_for("auftrag_status", jid=res["id"]))


@app.post("/system/sicherung")
def system_sicherung():
    nur_admin()
    res = kigw.auftrag("backup")
    protokoll("Sicherung gestartet")
    return redirect(url_for("auftrag_status", jid=res["id"]))


@app.route("/system/sicherung/<name>")
def sicherung_laden(name):
    nur_admin()
    if not re.fullmatch(r"ki-gateway-sicherung-[0-9-]+-v[0-9A-Za-z.+-]+\.tar\.gz", name):
        abort(404)
    pfad = os.path.join(kigw.BACKUPS, name)
    if not os.path.exists(pfad):
        abort(404)
    protokoll(f"Sicherung heruntergeladen: {name}")
    return send_file(pfad, as_attachment=True, download_name=name)


@app.route("/system/auftrag/<jid>")
def auftrag_status(jid):
    nur_admin()
    e = kigw.ergebnis(jid) or {"status": "wartet", "meldung": "Auftrag wartet auf den Start …"}
    return render_template("auftrag.html", e=e, jid=jid)


# ---------------------------------------------------------------- Anmeldung
def mitglied(conn, basedn, user_dn, gruppe):
    if not gruppe:
        return False
    conn.search(basedn, f"(&(objectClass=group)(cn={esc(gruppe)}))", attributes=["cn"])
    if not conn.entries:
        return False
    gdn = conn.entries[0].entry_dn
    conn.search(basedn, f"(&(distinguishedName={esc(user_dn)})(memberOf:1.2.840.113556.1.4.1941:={esc(gdn)}))",
                attributes=["cn"])
    return bool(conn.entries)


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        S = kigw.lade_settings()
        user = request.form.get("user", "").strip().lower().split("\\")[-1].split("@")[0]
        pw = request.form.get("pw", "")
        ip = echte_ip()
        if anmeldung_gebremst(ip, user):
            # nicht weiter bei linuxmuster probieren: schützt Passwörter und verhindert Kontosperren
            protokoll(f"Anmeldung gebremst ({user[:64]})")
            flash("Zu viele Fehlversuche. Bitte 15 Minuten warten.")
            return render_template("login.html")
        try:
            if not (kigw.NAME_RE.match(user) and pw):
                raise kigw.Fehler("leer")
            kigw.ldap_verbindung(S["ldap"], f"{user}@{kigw.domain(S['ldap']['basedn'])}", pw).unbind()
            c = ldap()
            basedn = S["ldap"]["basedn"]
            c.search(basedn, f"(&(objectClass=user)(sAMAccountName={esc(user)}))",
                     attributes=["sophomorixRole", "givenName", "sn"])
            e = c.entries[0]
            R = S["rollen"]
            lehrkraft = str(e.sophomorixRole) == "teacher"
            azubi = str(e.sophomorixRole) == "student"
            admin = user in R["admin_benutzer"] or mitglied(c, basedn, e.entry_dn, R["admin_gruppe"])
            abrechnung = user in R["abrechnung_benutzer"] or mitglied(c, basedn, e.entry_dn, R["abrechnung_gruppe"])
            if not (lehrkraft or admin or abrechnung or azubi):
                raise kigw.Fehler("keine Rolle")
            session.clear()
            session.update(user=user, name=f"{e.givenName} {e.sn}", lehrkraft=lehrkraft, admin=admin and not azubi,
                           abrechnung=abrechnung and not azubi, nur_zugang=azubi, csrf=secrets.token_hex(16))
            if azubi and (admin or abrechnung):
                protokoll("Azubi-Konto in Admin/Abrechnung eingetragen - nur „Mein KI-Zugang“ freigegeben")
            protokoll(f"angemeldet ({'Admin ' if admin else ''}{'Lehrkraft ' if lehrkraft else ''}"
                      f"{'Abrechnung ' if abrechnung else ''}{'Azubi' if azubi else ''})")
            return redirect(url_for("start"))
        except (kigw.Fehler, IndexError) as e:
            anmeldung_fehlgeschlagen(ip, user)
            protokoll(f"Anmeldung fehlgeschlagen ({user[:64]})")
            time.sleep(1)
            if "Zertifikat" in str(e):
                flash(str(e))
            else:
                flash("Anmeldung fehlgeschlagen. Bitte Benutzername und Passwort von linuxmuster prüfen.")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------------------------------------------------------------- Seite „KI-Zugang“ für Lehrkräfte
def meine_projekte():
    S = kigw.lade_settings()
    c = ldap()
    c.search(S["ldap"]["basedn"], "(&(objectClass=group)(sophomorixType=project)"
             f"(sophomorixAdmins={esc(session['user'])}))", attributes=["cn", "sophomorixCreationDate"])
    st = lade_json(kigw.STATE)
    praefix = S["azubis"]["praefix"]
    return {str(e.cn): {"dn": e.entry_dn, "angelegt": datum_aus(e.sophomorixCreationDate.value)}
            for e in c.entries if str(e.cn).startswith(praefix) or str(e.cn) in st}


def projekt_pruefen(projekt):
    p = meine_projekte().get(projekt)
    if not p:
        abort(403)
    return p


@app.route("/")
def start():
    if session.get("nur_zugang"):
        return redirect(url_for("mein_zugang"))
    if not session.get("lehrkraft"):
        return redirect(url_for("abrechnung") if session.get("abrechnung") else url_for("system"))
    projekte = meine_projekte()
    if len(projekte) == 1 and not session.get("admin"):
        return redirect(url_for("projekt", projekt=next(iter(projekte))))
    return render_template("liste.html", projekte=sorted(projekte))


@app.route("/p/<projekt>")
def projekt(projekt):
    lp = projekt_pruefen(projekt)
    S = kigw.lade_settings()
    A = S["azubis"]
    heute = dt.date.today()
    web = lade_web()
    st = lade_json(kigw.STATE).get(projekt, {})
    tage = {dt.date.fromisoformat(t) for t in web["termine"].get(projekt, [])}
    m = re.search(r"-(\d{1,3})$", projekt)
    laufzeit = max(1, min(int(m.group(1)), A["max_tage"])) if m else A["standard_tage"]
    auto_ende = lp["angelegt"] + dt.timedelta(days=laufzeit - 1) if lp["angelegt"] else None
    gesperrt = None
    if st.get("team_id"):
        try:
            gesperrt = bool(litellm("GET", "/team/info", params={"team_id": st["team_id"]}).json()
                            .get("team_info", {}).get("blocked"))
        except requests.RequestException:
            pass
    monate = []
    j, mo = heute.year, heute.month
    for _ in range(3):
        monate.append({"titel": f"{MONATE[mo]} {j}", "monat": mo,
                       "wochen": calendar.Calendar(firstweekday=0).monthdatescalendar(j, mo)})
        j, mo = (j + 1, 1) if mo == 12 else (j, mo + 1)
    c = ldap()
    c.search(S["ldap"]["basedn"], "(&(objectClass=user)(sophomorixRole=student)"
             f"(memberOf:1.2.840.113556.1.4.1941:={esc(lp['dn'])}))",
             attributes=["sAMAccountName", "givenName", "sn", "sophomorixAdminClass"])
    azubis = []
    for e in sorted(c.entries, key=lambda e: (str(e.sn), str(e.givenName))):
        sam = str(e.sAMAccountName)
        a = st.get("azubis", {}).get(sam)
        z = {"sam": sam, "name": f"{e.sn}, {e.givenName}", "klasse": str(e.sophomorixAdminClass),
             "key": bool(a and not a.get("gesperrt")), "spend": None, "budget": None, "reset": None}
        if z["key"]:
            try:
                info = litellm("GET", "/key/info", params={"key": token(a)}).json().get("info", {})
                z["spend"] = float(info.get("spend") or 0)
                z["budget"] = float(info.get("max_budget") or A["tagesbudget"])
                if info.get("budget_reset_at"):
                    z["reset"] = dt.datetime.fromisoformat(info["budget_reset_at"].replace("Z", "+00:00")) \
                        .astimezone().strftime("%d.%m. %H:%M")
            except requests.RequestException:
                pass
        azubis.append(z)
    return render_template("projekt.html", projekt=projekt, heute=heute, tage=tage, monate=monate,
                           hat_kalender=projekt in web["termine"], auto_ende=auto_ende, laufzeit=laufzeit,
                           deckel=lade_json(kigw.DECKEL) or None, gesperrt=gesperrt, azubis=azubis,
                           kommend=sorted(t for t in tage if t >= heute), wochentage=WOCHENTAGE, A=A)


@app.post("/p/<projekt>/termine")
def termine(projekt):
    projekt_pruefen(projekt)
    f = request.form
    aktion = f.get("aktion", "")
    heute = dt.date.today()
    meldung = []

    def aendern(d):
        tage = set(d["termine"].get(projekt, []))
        if aktion == "tag":
            t = dt.date.fromisoformat(f["tag"])
            if t < heute:
                return
            if t.isoformat() in tage:
                tage.discard(t.isoformat())
                meldung.append(f"{t:%d.%m.%Y} entfernt")
            else:
                tage.add(t.isoformat())
                meldung.append(f"{t:%d.%m.%Y} freigegeben")
        elif aktion == "zeitraum":
            von = dt.date.fromisoformat(f["von"])
            bis = dt.date.fromisoformat(f["bis"]) if f.get("bis") else von
            wt = {int(x) for x in f.getlist("wt")}
            if (bis - von).days > 366:
                meldung.append("Zeitraum zu lang (höchstens ein Jahr).")
                return
            neu = 0
            t = max(von, heute)
            while t <= bis:
                if t.weekday() in wt and t.isoformat() not in tage:
                    tage.add(t.isoformat())
                    neu += 1
                t += dt.timedelta(days=1)
            meldung.append(f"{neu} Tag(e) hinzugefügt")
        elif aktion == "alle_loeschen":
            tage = {t for t in tage if t < heute.isoformat()}
            meldung.append("Alle kommenden Tage gelöscht. Die Gruppe ist gesperrt, bis Sie neue Tage eintragen.")
        d["termine"][projekt] = sorted(t for t in tage if t >= (heute - dt.timedelta(days=30)).isoformat())

    try:
        aendere_web(aendern)          # kisync.path stößt den Abgleich sofort an
    except (ValueError, KeyError):
        meldung.append("Eingabe nicht verstanden.")
    for m in meldung:
        protokoll(f"{projekt}: {m}")
        flash(m)
    return redirect(url_for("projekt", projekt=projekt))


@app.post("/p/<projekt>/budget")
def budget(projekt):
    projekt_pruefen(projekt)
    A = kigw.lade_settings()["azubis"]
    if lade_json(kigw.DECKEL).get("gesperrt"):
        flash("Der Schul-Deckel ist erreicht. Erhöhen ist erst wieder möglich, wenn er zurückgesetzt ist.")
        return redirect(url_for("projekt", projekt=projekt) + "#azubis")
    st = lade_json(kigw.STATE).get(projekt, {}).get("azubis", {})
    wer = request.form.get("sam", "")
    sams = [s for s, a in st.items() if not a.get("gesperrt")] if wer == "*alle*" else [wer]
    heute = dt.date.today().isoformat()
    erhoeht, grenze = [], 0
    for sam in sams:
        a = st.get(sam)
        if not a or a.get("gesperrt"):
            continue
        try:
            info = litellm("GET", "/key/info", params={"key": token(a)}).json().get("info", {})
            alt = float(info.get("max_budget") or A["tagesbudget"])
            neu = round(min(alt + A["schritt"], A["max_tagesbudget"]), 2)
            if neu <= alt:
                grenze += 1
                continue
            litellm("POST", "/key/update", json={"key": token(a), "max_budget": neu})
        except requests.RequestException:
            flash("LiteLLM nicht erreichbar.")
            break
        aendere_web(lambda d, sam=sam, neu=neu: d["erhoehungen"].setdefault(projekt, {}).__setitem__(
            sam, {"datum": heute, "budget": neu}))
        protokoll(f"{projekt}: Tagesbudget {sam} {alt:.2f} -> {neu:.2f} EUR (nur heute)")
        erhoeht.append(sam)
    e = lambda x: f"{x:.2f}".replace(".", ",")
    if erhoeht:
        flash(f"Tagesbudget für {len(erhoeht)} Azubi(s) um {e(A['schritt'])} € erhöht, gilt nur heute.")
    if grenze:
        flash(f"{grenze} Azubi(s) sind schon an der Obergrenze von {e(A['max_tagesbudget'])} €. Mehr nur über die IT.")
    return redirect(url_for("projekt", projekt=projekt) + "#azubis")


# ---------------------------------------------------------------- Seite „Mein KI-Zugang“ (Azubis und Lehrkräfte)
KEYS_PRO_TAG = 5                                  # neue Keys je Person und Tag (Schutz vor Spielereien)


def eigene_zugaenge():
    """Zugänge der angemeldeten Person: [(projekt, eintrag)], Lehrkräfte-Key unter „lehrkraefte“."""
    sam = session["user"]
    erg = []
    if session.get("nur_zugang"):
        for projekt, st in sorted(lade_json(kigw.STATE).items()):
            a = st.get("azubis", {}).get(sam)
            if a and not a.get("gesperrt"):
                erg.append((projekt, a, st))
    elif session.get("lehrkraft"):
        lk = lade_json(kigw.LEHRKRAEFTE)
        a = lk.get("keys", {}).get(sam)
        if a and not a.get("gesperrt"):
            erg.append(("lehrkraefte", a, lk))
    return erg


def api_adresse(S):
    host = S["https"]["hostname"] or request.host
    return f"https://{host}/v1"


@app.route("/zugang")
def mein_zugang():
    S = kigw.lade_settings()
    neue = lade_web().get("neue_keys", {})
    karten = []
    for projekt, a, st in eigene_zugaenge():
        a = kigw.key_eintrag(dict(a), True)       # ältere Einträge: Maske aus dem Klartext
        neu = neue.get(projekt, {}).get(session["user"])
        k = {"projekt": projekt, "lehrkraft": projekt == "lehrkraefte", "maske": (neu or a).get("maske", ""),
             "abgeholt": bool(neu) or bool(a.get("key") and S["verteilung"]["home"]),
             "modelle": a.get("models") or [], "spend": None, "budget": a.get("max_budget"), "reset": None,
             "frei": None, "grund": "", "tage": []}
        if k["lehrkraft"]:
            k["frei"] = not st.get("gesperrt")
            k["grund"] = "gilt an allen Tagen, Monatsbudget" if k["frei"] else (st.get("deckel") or {}).get("gesperrt", "")
        else:
            h = st.get("heute") or {}
            k["frei"] = h.get("aktiv") if h.get("datum") == dt.date.today().isoformat() else None
            k["grund"] = h.get("grund", "")
            k["tage"] = [dt.date.fromisoformat(t) for t in st.get("tage", [])]
        try:
            info = litellm("GET", "/key/info", params={"key": token(a, neu)}).json().get("info", {})
            k["spend"] = float(info.get("spend") or 0)
            k["budget"] = float(info.get("max_budget") or k["budget"] or 0)
        except requests.RequestException:
            pass
        karten.append(k)
    return render_template("zugang.html", karten=karten, api=api_adresse(S), neu=None)


@app.post("/zugang/neu")
def key_erzeugen():
    """Neuen Key erzeugen und genau einmal zeigen. Der alte wird sofort gesperrt; Budget, Verbrauch heute,
    Gruppe (Projekt) und Pseudonym gehen auf den neuen über. Der Klartext wird nirgends gespeichert."""
    S = kigw.lade_settings()
    sam, projekt = session["user"], request.form.get("projekt", "")
    treffer = [(p, a, st) for p, a, st in eigene_zugaenge() if p == projekt]
    if not treffer:
        abort(403)
    _, a, _ = treffer[0]
    heute = dt.date.today().isoformat()
    web = lade_web()
    zaehler = web.get("key_zaehler", {})
    if zaehler.get("datum") == heute and zaehler.get("anzahl", {}).get(sam, 0) >= KEYS_PRO_TAG:
        flash(f"Nicht möglich: Heute wurden schon {KEYS_PRO_TAG} neue Keys erzeugt. Morgen wieder.")
        return redirect(url_for("mein_zugang"))
    alt = token(a, web.get("neue_keys", {}).get(projekt, {}).get(sam))
    try:
        info = litellm("GET", "/key/info", params={"key": alt}).json().get("info", {})
        if info.get("blocked") or not info.get("key_alias"):
            raise kigw.Fehler("Key gesperrt")
        alias = info["key_alias"]
        litellm("POST", "/key/update", json={"key": alt, "key_alias": f"{alias}-ersetzt-{int(time.time())}"})
        litellm("POST", "/key/block", json={"key": alt})
        try:
            neu = litellm("POST", "/key/generate", json={
                "key_alias": alias, "team_id": info.get("team_id"), "budget_duration": info.get("budget_duration"),
                "max_budget": info.get("max_budget"), "spend": float(info.get("spend") or 0),
                "models": info.get("models") or [], "rpm_limit": info.get("rpm_limit"),
                "metadata": info.get("metadata") or {}}).json()["key"]
        except (requests.RequestException, KeyError, ValueError):
            litellm("POST", "/key/update", json={"key": alt, "key_alias": alias})     # alten Key zurück
            litellm("POST", "/key/unblock", json={"key": alt})
            raise
    except (requests.RequestException, kigw.Fehler, ValueError):
        protokoll(f"Neuer Key fehlgeschlagen ({projekt})")
        flash("Nicht möglich: Der Key konnte gerade nicht erzeugt werden. Bitte später noch einmal.")
        return redirect(url_for("mein_zugang"))

    def merken(d):
        d.setdefault("neue_keys", {}).setdefault(projekt, {})[sam] = {
            "token": kigw.key_token(neu), "maske": kigw.key_maske(neu), "zeit": dt.datetime.now().isoformat("T", "seconds")}
        z = d.get("key_zaehler", {})
        if z.get("datum") != heute:
            z = {"datum": heute, "anzahl": {}}
        z["anzahl"][sam] = z["anzahl"].get(sam, 0) + 1
        d["key_zaehler"] = z
    aendere_web(merken)                           # kisync übernimmt den neuen Key in seinen Zustand
    protokoll(f"Neuer Key erzeugt ({projekt}, {alias}); alter Key gesperrt")
    karte = {"projekt": projekt, "lehrkraft": projekt == "lehrkraefte", "maske": kigw.key_maske(neu)}
    antwort = app.make_response(render_template("zugang.html", karten=[], api=api_adresse(S), neu=neu, karte=karte,
                                                dateitext=zugangsdatei(projekt, api_adresse(S), neu, a)))
    antwort.headers["Cache-Control"] = "no-store"
    return antwort


def zugangsdatei(projekt, api, key, a):
    wer = "Lehrkräfte" if projekt == "lehrkraefte" else f"Projekt {projekt}"
    modelle = a.get("models") or ["schul-modell"]
    return (f"KI-Zugang ({wer})\n\nAPI-Adresse (OpenAI-kompatibel): {api}\nModell: {modelle[0]}\n"
            f"Weitere Modelle: {', '.join(modelle[1:]) or '-'}\nKey: {key}\n\n"
            "Den Key nicht weitergeben und nicht in Code-Repositories hochladen.\n")


# ---------------------------------------------------------------- Abrechnung
def monat_aus(text):
    try:
        j, m = (int(x) for x in str(text).split("-"))
        return dt.date(j, m, 1)
    except (ValueError, TypeError):
        return dt.date.today().replace(day=1)


def monatsabrechnung(monat):
    return kigw.monatsabrechnung(DIENST, monat)


@app.route("/abrechnung")
def abrechnung():
    darf_abrechnung()
    monat = monat_aus(request.args.get("monat"))
    projekte = monatsabrechnung(monat)
    nach = (monat + dt.timedelta(days=32)).replace(day=1)
    protokoll(f"Abrechnung {monat:%Y-%m} angesehen")
    return render_template("abrechnung.html", projekte=projekte, monat=monat,
                           monatsname=f"{MONATE[monat.month]} {monat.year}",
                           vor=(monat - dt.timedelta(days=1)).replace(day=1),
                           nach=nach if nach <= dt.date.today() else None,
                           summe=sum(p["kosten"] for p in projekte), anfragen=sum(p["anfragen"] for p in projekte),
                           archiviert=f"{monat:%Y-%m}" in kigw.lade_archiv())


@app.route("/abrechnung.csv")
def abrechnung_csv():
    darf_abrechnung()
    monat = monat_aus(request.args.get("monat"))
    projekte = monatsabrechnung(monat)
    z4 = lambda x: f"{x:.4f}".replace(".", ",")
    # Texte aus linuxmuster: keine Formeln für Excel (=, +, -, @ am Anfang), kein Feldtrenner
    t = lambda x: ("'" + x if str(x)[:1] in "=+-@\t\r" else str(x)).replace(";", ",")
    zeilen = ["Monat;Projekt;Lehrkraefte;Klassen;Personen mit Nutzung;Tage mit Nutzung;Anfragen;Tokens;Kosten EUR"]
    for p in projekte:
        zeilen.append(";".join([f"{monat:%Y-%m}", t(p["projekt"]), t(p["lehrkraefte"]), t(p["klassen"]), str(p["azubis"]),
                                str(p["tage"]), str(p["anfragen"]), str(p["tokens"]), z4(p["kosten"])]))
    zeilen.append(";".join([f"{monat:%Y-%m}", "Summe", "", "", "", "", str(sum(p["anfragen"] for p in projekte)),
                            str(sum(p["tokens"] for p in projekte)), z4(sum(p["kosten"] for p in projekte))]))
    protokoll(f"Abrechnung {monat:%Y-%m} als CSV geladen")
    return ("\ufeff" + "\r\n".join(zeilen) + "\r\n", 200,
            {"Content-Type": "text/csv; charset=utf-8",
             "Content-Disposition": f"attachment; filename=ki-abrechnung-{monat:%Y-%m}.csv"})


if __name__ == "__main__":
    from waitress import serve
    serve(app, host=os.environ.get("KIGW_WEB_HOST", "127.0.0.1"), port=8080, threads=8)
