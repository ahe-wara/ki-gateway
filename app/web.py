#!/usr/bin/env python3
"""KI-Gateway Web-Oberfläche (Benutzer kiweb, nur 127.0.0.1:8080, nach außen über Caddy/HTTPS).

  /setup          Einrichtungsassistent (mit Einrichtungscode aus install.sh)
  /einstellungen  dieselben Formulare für Admins
  /system         Version, Update, Sicherungen
  /               Freigaben der Lehrkraft (Klassen, Kalender, Budget)
  /zugang         „Mein KI-Zugang“ für Azubis und Lehrkräfte
  /abrechnung     Monatsabrechnung mit CSV

Privilegierte Schritte (Geheimnisse, LiteLLM, Caddy, Update) gehen als Auftrag an ki-gateway-jobs (root).
kisync sieht alle 3 Sekunden nach, ob sich web.json/settings.json geändert haben.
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
import verzeichnis  # noqa: E402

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
ANMELDUNG_MAX = 12 * 3600    # feste Obergrenze je Anmeldung in Sekunden; ohne Klick endet sie schon nach 8 Stunden
ANMELDUNGEN_PRO_KONTO = 10   # ältere enden


@app.context_processor
def vorlagen_daten():
    S = kigw.lade_settings()
    return {"S": S, "version": kigw.version(), "schritte": SCHRITTE}


# ---------------------------------------------------------------- Hilfsfunktionen
def protokoll(text):
    wer = session.get("user", "-") + (f" ({session['name']})" if session.get("lehrkraft") else "")
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text)
    try:
        with open(LOGFILE, "a") as f:
            f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {echte_ip()} {wer}: {text}\n")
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


def lade_json(pfad):
    try:
        with open(pfad) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def lade_web():
    d = lade_json(kigw.WEBDATA)
    d.setdefault("termine", {})
    return d


def aendere_web(fn):
    """web.json ändern. Danach steht unter "klassentage" fest, wer welche Klasse an welchem Tag zuerst freigegeben hat."""
    def wrap(d):
        heute = dt.date.today()
        d.setdefault("termine", {})
        if "klassentage" not in d:                # Umstieg von 1.0.0-rc4 (Keys je Freigabe)
            d.pop("erhoehungen", None)
            d["neue_keys"] = {k: v for k, v in d.get("neue_keys", {}).items() if k == "lehrkraefte"}
            d["klassentage"] = kigw.belegung(d, heute)
        erg = fn(d)
        d["klassentage"] = kigw.belegung(d, heute)
        return erg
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
def anmeldungen_aendern(fn):
    """Liste der offenen Anmeldungen ändern und abgelaufene vergessen."""
    def wrap(d):
        for k in [k for k, a in d.items() if time.time() - a["seit"] > ANMELDUNG_MAX]:
            del d[k]
        return fn(d)
    return kigw.aendere_json(kigw.ANMELDUNGEN, wrap)


def anmeldung_beginnen(user, name, rolle, gruppen=()):
    """Im Cookie steht nur die Kennung; was sie darf, entscheidet bei jedem Aufruf anmeldung_gueltig()."""
    sid = secrets.token_hex(16)

    def neu(d):
        d[sid] = {"user": user, "rolle": rolle, "gruppen": sorted(gruppen), "seit": time.time()}
        for k in sorted((k for k, a in d.items() if a["user"] == user), key=lambda k: -d[k]["seit"])[ANMELDUNGEN_PRO_KONTO:]:
            del d[k]
    anmeldungen_aendern(neu)
    session.clear()
    session.update(sid=sid, name=name, csrf=secrets.token_hex(16))
    return anmeldung_gueltig(kigw.lade_settings())


def anmeldung_gueltig(S):
    """Läuft die Anmeldung noch, und mit welchen Rechten? Ohne LDAP: kisync prüft stündlich Konto, Rolle und Gruppen
    und trägt beendete Anmeldungen ein; die Benutzerlisten unter „Rollen“ gelten sofort."""
    sid = session.get("sid", "")
    a = lade_json(kigw.ANMELDUNGEN).get(sid)
    if not a or time.time() - a["seit"] > ANMELDUNG_MAX or sid in lade_json(kigw.VERZEICHNIS).get("beendet", []):
        return False
    R, azubi, notfall = S["rollen"], a["rolle"] == "student", a["rolle"] == kigw.NOTFALL
    hat = lambda art: not azubi and not notfall and (a["user"] in R[f"{art}_benutzer"] or R[f"{art}_gruppe"] in a["gruppen"])
    session.update(user=a["user"], lehrkraft=a["rolle"] == "teacher", nur_zugang=azubi, admin=notfall or hat("admin"),
                   abrechnung=hat("abrechnung"), setup_ok=notfall)
    return any(session[k] for k in ("lehrkraft", "nur_zugang", "admin", "abrechnung"))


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
    war = session.get("user")
    if not anmeldung_gueltig(S) and war:
        protokoll("Anmeldung beendet (abgelaufen, Konto gesperrt oder Rolle entzogen)")
        session.clear()
        session["csrf"] = secrets.token_hex(16)
        if ep != "login":
            flash("Ihre Anmeldung ist beendet. Bitte neu anmelden.")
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
            anmeldung_beginnen("einrichtung", "Einrichtung", kigw.NOTFALL)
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
        if not anmeldung_gueltig(kigw.lade_settings()) or not session["admin"]:
            return redirect(url_for("start"))     # sich selbst die Admin-Rolle entzogen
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
    A = {"tagesbudget": zahl(f.get("tagesbudget"), "Tagesbudget", 0.01, 100),
         "rpm": int(zahl(f.get("rpm"), "Anfragen pro Minute", 1, 1000)),
         "max_tagesbudget": zahl(f.get("max_tagesbudget"), "Obergrenze", 0.01, 500),
         "schritt": zahl(f.get("schritt"), "Erhöhungsschritt", 0.01, 50)}
    if A["max_tagesbudget"] < A["tagesbudget"]:
        raise kigw.Fehler("Die Obergrenze darf nicht kleiner als das Tagesbudget sein.")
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
    if not session["setup_ok"]:                   # neue Gruppe: wer speichert, behält seine Rolle ohne neue Anmeldung
        c.search(S["ldap"]["basedn"], f"(&(objectClass=user)(sAMAccountName={esc(session['user'])}))", attributes=["cn"])
        gruppen = rollen_gruppen(c, S["ldap"]["basedn"], c.entries[0].entry_dn, R) if c.entries else []
        anmeldungen_aendern(lambda d: d[session["sid"]].update(gruppen=gruppen) if session["sid"] in d else None)
    return {"meldung": "Rollen gespeichert. Entzogene Rollen gelten sofort, neu eingetragene Gruppen ab der nächsten Anmeldung."}, True


def post_verteilung(f, _files):
    adresse = f.get("adresse", "").strip()
    home = bool(f.get("home"))
    if (adresse or home) and not kigw.gueltiger_host(adresse):
        raise kigw.Fehler("Bitte die Adresse angeben, unter der der Schulserver das Gateway erreicht.")
    kigw.aendere_settings(lambda s: s["verteilung"].update(adresse=adresse, home=home))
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
        gw=V["adresse"], port=port, hostkey=hostkey, version=kigw.version(),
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

    def beenden(d):                               # alle Anmeldungen mit dem Einrichtungscode, auch in anderen Browsern
        for k in [k for k, a in d.items() if a["rolle"] == kigw.NOTFALL]:
            del d[k]
    anmeldungen_aendern(beenden)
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


def verzeichnis_stand():
    """Abgleich mit linuxmuster für die Seite „System“."""
    V, web = verzeichnis.laden(), lade_web()
    z = lambda k: dt.datetime.fromisoformat(V[k]).strftime("%d.%m.%Y %H:%M") if V.get(k) else None
    return {"alles": z("klassen_zeit"), "konten": z("konten_zeit"), "fehler": V["fehler"], "klassen": len(V["klassen"]),
            "azubis": len(V["azubis"]), "zurueck": V["zurueckgestellt"],
            "lk_weg": sorted(f.get("titel") or i for i, f in kigw.freigaben(web).items() if f["lk_weg"] and any(
                t >= dt.date.today() for t in kigw.freigabe_tage(web, i, f, ausgesetzt=True)))}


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
                           lite=litellm_version(), verz=verzeichnis_stand(), sicherungen=sicherungen, lauf=lauf, neu=neueste_version(),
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


def rollen_gruppen(conn, basedn, user_dn, R):
    """Für Admins oder Abrechnung eingetragene Gruppen, in denen das Konto ist."""
    return sorted(g for g in {R["admin_gruppe"], R["abrechnung_gruppe"]} if mitglied(conn, basedn, user_dn, g))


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
                     attributes=verzeichnis.PERSON)
            e = c.entries[0]
            if not verzeichnis.konto_ok(e):       # gleiche Regel wie bei der stündlichen Prüfung
                raise kigw.Fehler("Konto gesperrt")
            R, rolle = S["rollen"], str(e.sophomorixRole)
            gruppen = rollen_gruppen(c, basedn, e.entry_dn, R)
            eingetragen = user in R["admin_benutzer"] + R["abrechnung_benutzer"] or gruppen
            if not (rolle in ("teacher", "student") or eingetragen):
                raise kigw.Fehler("keine Rolle")
            anmeldung_beginnen(user, f"{e.givenName} {e.sn}", rolle, gruppen)
            if rolle == "student" and eingetragen:
                protokoll("Azubi-Konto in Admin/Abrechnung eingetragen - nur „Mein KI-Zugang“ freigegeben")
            arten = (("admin", "Admin"), ("lehrkraft", "Lehrkraft"), ("abrechnung", "Abrechnung"), ("nur_zugang", "Azubi"))
            protokoll(f"angemeldet ({' '.join(text for k, text in arten if session[k])})")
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
    anmeldungen_aendern(lambda d: d.pop(session.get("sid", ""), None))
    session.clear()
    return redirect(url_for("login"))


# ---------------------------------------------------------------- Freigaben der Lehrkräfte
def meine_freigaben():
    return {i: f for i, f in kigw.freigaben(lade_web()).items() if session["user"] in f.get("lehrkraefte", [])}


def freigabe_pruefen(i):
    f = meine_freigaben().get(i) if session.get("lehrkraft") else None
    if not f:
        abort(403)
    return f


def nur_lehrkraft():
    if not session.get("lehrkraft"):
        abort(403)


@app.route("/")
def start():
    if session.get("nur_zugang"):
        return redirect(url_for("mein_zugang"))
    if not session.get("lehrkraft"):
        return redirect(url_for("abrechnung") if session.get("abrechnung") else url_for("system"))
    heute, web, V = dt.date.today(), lade_web(), verzeichnis.laden()
    laufend, beendet = [], []
    for i, f in meine_freigaben().items():
        tage = sorted(kigw.freigabe_tage(web, i, f, ausgesetzt=True))
        kommend = [t for t in tage if t >= heute]
        z = {"ausgesetzt": f["lk_weg"],
             "id": i, "titel": f.get("titel") or i, "klassen": f.get("klassen", []), "einzeln": len(f.get("dazu", [])),
             "kommend": kommend, "letzter": tage[-1] if tage else None,
             "azubis": len(verzeichnis.mitglieder(V, f)) if kommend else 0}
        (laufend if kommend else beendet).append(z)
    fg, tag = kigw.freigaben(web), heute.isoformat()
    heute_frei = [{"klasse": k, "lehrkraft": fg[t[tag]].get("lehrkraft") or "–", "titel": fg[t[tag]].get("titel") or t[tag]}
                  for k, t in sorted(kigw.belegung(web, heute).items())
                  if tag in t and session["user"] in V["klassen"].get(k, {}).get("lehrkraefte", [])]
    bald = [t for mo in kalender(heute) for w in mo["wochen"] for t in w if t.month == mo["monat"]]
    ausgesetzt = [{**z, "wahl": [t.isoformat() for t in z["tage"] if t in bald]} for z in kigw.ausgesetzte(web, heute)
                  if session["user"] in V["klassen"].get(z["klasse"], {}).get("lehrkraefte", [])]
    return render_template("liste.html", heute_frei=heute_frei, ausgesetzt=ausgesetzt, alle_klassen=sorted(V["klassen"]), heute=heute,
                           laufend=sorted(laufend, key=lambda z: (z["kommend"][0], z["titel"])),
                           beendet=sorted(beendet, key=lambda z: (z["letzter"] or dt.date.min, z["id"]), reverse=True))


def kalender(heute):
    monate = []
    j, mo = heute.year, heute.month
    for _ in range(3):
        monate.append({"titel": f"{MONATE[mo]} {j}", "monat": mo,
                       "wochen": calendar.Calendar(firstweekday=0).monthdatescalendar(j, mo)})
        j, mo = (j + 1, 1) if mo == 12 else (j, mo + 1)
    return monate


def zeitraum(f, heute):
    """Tage aus „von, bis, Wochentage“ ab heute."""
    von = dt.date.fromisoformat(f["von"])
    bis = dt.date.fromisoformat(f["bis"]) if f.get("bis") else von
    if (bis - heute).days > 366:
        raise kigw.Fehler("Zeitraum zu lang (höchstens ein Jahr).")
    wt = {int(x) for x in f.getlist("wt")}
    alle = [heute + dt.timedelta(days=n) for n in range(max(0, (bis - heute).days + 1))]
    return {t.isoformat() for t in alle if t >= von and t.weekday() in wt}


def belegte_tage_weglassen(web, f, tage, i=None):
    """Tage weglassen, an denen schon alle Klassen der Freigabe vergeben sind: (übrige Tage, Meldung).
    Teilweise belegte Tage bleiben: Die Freigabe gilt dann für die übrigen Klassen."""
    heute, fg = dt.date.today(), kigw.freigaben(web)
    bel, frei, texte = kigw.belegung(web, heute), [], {True: [], False: []}
    for t in sorted(tage):
        wer = kigw.belegt_von(bel, fg, f.get("klassen", []), t, i)
        voll = bool(wer) and len(wer) == len(f["klassen"]) and not f.get("dazu")
        if not voll:
            frei.append(t)
        if wer:
            texte[voll].append(f"{dt.date.fromisoformat(t):%d.%m.} " + ", ".join(f"{k} von {n}" for k, n in sorted(wer.items())))
    kurz = lambda x: "; ".join(x[:5]) + (f" und {len(x) - 5} weitere Tage" if len(x) > 5 else "")
    return frei, " ".join(([f"Schon freigegeben, daher nicht eingetragen: {kurz(texte[True])}."] if texte[True] else [])
                          + ([f"Für einzelne Klassen schon freigegeben: {kurz(texte[False])}."] if texte[False] else []))


def klassenauswahl(gewaehlt=()):
    """Klassen mit Markierung, ob die Lehrkraft in linuxmuster eingeschrieben ist."""
    klassen = verzeichnis.laden()["klassen"]
    fehlt = [{"name": k, "meine": True, "an": True, "weg": True} for k in gewaehlt if k not in klassen]
    return fehlt + [{"name": k, "meine": session["user"] in v["lehrkraefte"], "an": k in gewaehlt, "weg": False}
                    for k, v in sorted(klassen.items())]


def belegt_fuer_kalender():
    """{klasse: {datum: Lehrkraft}} für das Formular „Neue Freigabe“."""
    web = lade_web()
    fg = kigw.freigaben(web)
    return {k: {t: fg[i].get("lehrkraft") or "–" for t, i in tage.items()}
            for k, tage in kigw.belegung(web, dt.date.today()).items()}


def freigabe_angaben(f, vorher=()):
    """Titel, Klassen und Budget aus dem Formular prüfen."""
    titel = " ".join(f.get("titel", "").split())
    if not 1 <= len(titel) <= 60 or not titel.isprintable():
        raise kigw.Fehler("Bitte einen Titel mit höchstens 60 Zeichen angeben.")
    klassen = sorted(set(f.getlist("klasse")))
    if not set(klassen) <= set(verzeichnis.laden()["klassen"]) | set(vorher):
        raise kigw.Fehler("Diese Klasse gibt es in linuxmuster nicht.")
    A = kigw.lade_settings()["azubis"]
    return {"titel": titel, "klassen": klassen, "budget": zahl(f.get("budget"), "Tagesbudget", 0.01, A["max_tagesbudget"])}


@app.route("/freigabe/neu", methods=["GET", "POST"])
def freigabe_neu():
    nur_lehrkraft()
    heute, f = dt.date.today(), request.form if request.method == "POST" else request.args   # Link von der Startseite
    if request.method == "POST":
        try:
            neu = freigabe_angaben(f)
            tage = {dt.date.fromisoformat(t).isoformat() for t in f.getlist("tag")}
            if f.get("von"):
                tage |= zeitraum(f, heute)
            tage = sorted(t for t in tage if heute.isoformat() <= t <= (heute + dt.timedelta(days=366)).isoformat())
            if not tage:
                raise kigw.Fehler("Bitte mindestens einen Tag ab heute wählen.")
            neu.update(lehrkraefte=[session["user"]], lehrkraft=session["name"], dazu=[], ohne=[], angelegt=heute.isoformat())

            def anlegen(d):
                frei, meldung = belegte_tage_weglassen(d, neu, tage)
                if not frei:
                    raise kigw.Fehler(meldung)
                tage[:] = frei
                if meldung:
                    flash(meldung)
                while True:                       # neutrale Kennung: Titel und Klasse stehen nicht in LiteLLM
                    i = f"f-{heute:%y%m%d}-" + "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(4))
                    if i not in d.setdefault("freigaben", {}):
                        d["freigaben"][i], d["termine"][i] = neu, tage
                        return i
            i = aendere_web(anlegen)
            protokoll(f"Freigabe {i} „{neu['titel']}“ angelegt: Klassen {', '.join(neu['klassen']) or '-'}, "
                      f"{len(tage)} Tag(e) {tage[0]} bis {tage[-1]}, {neu['budget']:.2f} EUR/Tag")
            flash("Freigabe angelegt. Die Keys der Azubis entstehen in wenigen Sekunden." if neu["klassen"] else
                  "Freigabe angelegt. Jetzt unten Azubis dazunehmen.")
            return redirect(url_for("freigabe", i=i))
        except (kigw.Fehler, ValueError) as e:
            flash(f"Nicht gespeichert: {e if isinstance(e, kigw.Fehler) else 'Datum nicht verstanden.'}")
    return render_template("freigabe_neu.html", heute=heute, monate=kalender(heute), wochentage=WOCHENTAGE, f=f,
                           gewaehlt=set(f.getlist("tag")), wt=f.getlist("wt") or list("01234"),
                           klassen=klassenauswahl(set(f.getlist("klasse")) & set(verzeichnis.laden()["klassen"])),
                           belegt=belegt_fuer_kalender(),
                           A=kigw.lade_settings()["azubis"])


@app.route("/p/<i>")
def altes_projekt(i):
    return redirect(url_for("freigabe", i=i))


def verbrauch():
    """{pseudonym: Kosten heute} oder None, wenn die Datenbank nicht antwortet."""
    try:
        return kigw.verbrauch_heute(DIENST, dt.date.today())
    except Exception:  # noqa: BLE001
        return None


def darf_sehen(V, klasse, f=None):
    """Verbrauch einzelner Azubis sieht, wer in der Klasse eingeschrieben ist oder sie heute freigegeben hat."""
    return (session["user"] in V["klassen"].get(klasse, {}).get("lehrkraefte", [])
            or bool(f and session["user"] in f.get("lehrkraefte", [])))


def azubi_zeilen(sams, web, V):
    """Stand der Azubis heute: Key, geltende Freigabe, Verbrauch und Budget."""
    heute, A = dt.date.today(), kigw.lade_settings()["azubis"]
    keys, fg, kosten = lade_json(kigw.AZUBIS).get("keys", {}), kigw.freigaben(web), verbrauch()
    zug, tag = verzeichnis.zugaenge(V, web, kigw.laufende(web, heute), heute), heute.isoformat()
    erhoeht = web.get("erhoeht", {}).get(tag, {})
    zeilen = []
    for sam in sams:
        p, a, i = V["azubis"][sam], keys.get(sam), zug.get(sam, {}).get(tag)
        z = {"sam": sam, "name": p["name"], "klasse": p["klasse"], "key": bool(a), "freigabe": i, "spend": None, "budget": None,
             "lehrkraft": fg[i].get("lehrkraft") if i else "", "sichtbar": darf_sehen(V, p["klasse"], fg.get(i)),
             "erhoeht": erhoeht.get(sam, []) if i else []}
        if i:
            z["budget"] = kigw.tagesbudget(fg[i], A, z["erhoeht"])
            z["spend"] = None if kosten is None or not a else kosten.get(a["alias"], 0.0)
        zeilen.append(z)
    return sorted(zeilen, key=lambda z: (z["klasse"], z["name"].lower()))


@app.route("/freigabe/<i>")
def freigabe(i):
    return freigabe_seite(i)


def freigabe_seite(i, treffer=None, gesucht=""):
    f = freigabe_pruefen(i)
    A = kigw.lade_settings()["azubis"]
    heute, web, V = dt.date.today(), lade_web(), verzeichnis.laden()
    tage = kigw.freigabe_tage(web, i, f, ausgesetzt=True)
    kommend = sorted(t for t in tage if t >= heute)
    dabei = verzeichnis.mitglieder(V, f) if kommend else {}
    azubis = azubi_zeilen(dabei, web, V)
    klassen, monate = f.get("klassen", []), kalender(heute)
    bel, fg, belegt = kigw.belegung(web, heute), kigw.freigaben(web), {}
    for t in {t for mo in monate for w in mo["wochen"] for t in w if t >= heute}:
        wer = kigw.belegt_von(bel, fg, klassen, t.isoformat(), i)
        if wer:
            belegt[t] = {"text": ", ".join(f"{k}: schon freigegeben von {n}" for k, n in sorted(wer.items())),
                         "voll": len(wer) == len(klassen) and not f.get("dazu")}
    umgezogen = {p["frueher"] for p in dabei.values() if p.get("frueher")}
    return render_template("freigabe.html", i=i, f=f, heute=heute, tage=tage, monate=monate, kommend=kommend, belegt=belegt,
                           deckel=lade_json(kigw.DECKEL) or None, azubis=azubis, wochentage=WOCHENTAGE,
                           keys_da=any(z["key"] for z in azubis), A=A, budget=kigw.freigabe_budget(f, A),
                           auswahl=klassenauswahl(klassen), treffer=treffer, einzeln=f.get("dazu", []),
                           bereit=verzeichnis.bereit(V, f), fehler=V["fehler"], gesucht=gesucht,
                           weg=[k for k in klassen if V["klassen"] and (k not in V["klassen"] or k in umgezogen)],
                           ohne=[(s, V["azubis"].get(s, {}).get("name", s)) for s in f.get("ohne", [])])


def aendere_freigabe(i, fn):
    """Angaben einer Freigabe ändern; bei übernommenen Projekten entsteht dabei der Eintrag im Web."""
    def wrap(d):
        alt = kigw.freigaben(d)[i]
        neu = {k: alt.get(k, []) for k in ("klassen", "dazu", "ohne")}
        neu.update({k: alt[k] for k in ("titel", "budget", "lehrkraefte", "lehrkraft", "angelegt", "tage_im_web", "beendet")
                    if k in alt})
        fn(neu)
        d.setdefault("freigaben", {})[i] = neu
    aendere_web(wrap)


@app.post("/freigabe/<i>/aendern")
def aendern(i):
    vorher = freigabe_pruefen(i)
    try:
        neu = freigabe_angaben(request.form, vorher.get("klassen", []))
        aendere_freigabe(i, lambda f: f.update(neu))
        web = lade_web()
        kommend = {t.isoformat() for t in kigw.freigabe_tage(web, i, kigw.freigaben(web)[i]) if t >= dt.date.today()}
        _, text = belegte_tage_weglassen(web, neu, kommend, i)
        if text:
            flash("An Tagen, die schon jemand anderes freigegeben hat, gilt dessen Freigabe. "
                  + text.replace("Schon freigegeben, daher nicht eingetragen", "Schon freigegeben"))
        protokoll(f"Freigabe {i} „{neu['titel']}“ geändert: Klassen {', '.join(neu['klassen']) or '-'}, "
                  f"{neu['budget']:.2f} EUR/Tag")
        flash("Gespeichert. Die Änderung wirkt in wenigen Sekunden.")
    except kigw.Fehler as e:
        flash(f"Nicht gespeichert: {e}")
    return redirect(url_for("freigabe", i=i))


@app.post("/freigabe/<i>/suche")
def azubi_suche(i):
    """Azubis nach Namen suchen (direkt in linuxmuster, nichts davon wird gespeichert)."""
    f = freigabe_pruefen(i)
    text = request.form.get("suche", "").strip()
    treffer = []
    if len(text) < 2:
        flash("Bitte mindestens zwei Buchstaben eingeben.")
    else:
        try:
            S = kigw.lade_settings()
            m = "".join(f"({a}={esc(text)}*)" for a in ("sn", "givenName", "sAMAccountName"))
            dabei = verzeichnis.mitglieder(verzeichnis.laden(), f)
            treffer = sorted(({"sam": str(e.sAMAccountName), "name": f"{e.sn}, {e.givenName}",
                               "klasse": str(e.sophomorixAdminClass), "dabei": str(e.sAMAccountName) in dabei}
                              for e in verzeichnis.suche(ldap(), S["ldap"]["basedn"],
                                                         f"(&(objectClass=user)(sophomorixRole=student)(|{m}))", verzeichnis.PERSON)
                              if verzeichnis.konto_ok(e)), key=lambda t: t["name"].lower())
        except kigw.Fehler as e:
            flash(f"Nicht möglich: {e}")
    return freigabe_seite(i, treffer, text)


@app.post("/freigabe/<i>/azubi")
def azubi(i):
    """Einzelne Azubis dazunehmen oder abwählen."""
    f = freigabe_pruefen(i)
    sam, aktion = request.form.get("sam", ""), request.form.get("aktion", "")
    if not kigw.NAME_RE.match(sam) or aktion not in ("dazu", "ohne"):
        abort(400)
    V = verzeichnis.laden()
    klasse = None
    if aktion == "dazu" and sam not in f.get("ohne", []):
        try:
            klasse = verzeichnis.azubis_nach_namen(ldap(), kigw.lade_settings()["ldap"]["basedn"], [sam])[sam]["klasse"]
        except (kigw.Fehler, KeyError):
            flash("Nicht möglich: Konto in linuxmuster nicht gefunden.")
            return redirect(url_for("freigabe", i=i) + "#azubis")

    def setzen(n):
        for k in ("dazu", "ohne"):
            n[k] = [s for s in n[k] if s != sam]
        p = V["azubis"].get(sam, {})
        ueber_klasse = {klasse, p.get("klasse"), p.get("frueher")} & set(n["klassen"])
        if aktion == "ohne" and ueber_klasse:
            n["ohne"].append(sam)
        elif aktion == "dazu" and not ueber_klasse:
            n["dazu"].append(sam)
    aendere_freigabe(i, setzen)
    protokoll(f"Freigabe {i}: {sam} {'dazugenommen' if aktion == 'dazu' else 'abgewählt'}")
    flash("Gespeichert. Die Änderung wirkt in wenigen Sekunden.")
    return redirect(url_for("freigabe", i=i) + "#azubis")


@app.post("/abgleich")
def abgleich():
    """Knopf „Jetzt aktualisieren“: kisync gleicht sofort mit linuxmuster ab."""
    if not (session.get("lehrkraft") or session.get("admin")):
        abort(403)
    jetzt = dt.datetime.now().isoformat(timespec="milliseconds")
    bestaetigt = bool(session.get("admin") and request.form.get("bestaetigt"))

    def setzen(d):
        d["abgleich_anfordern"] = jetzt
        if bestaetigt:
            d["abgleich_bestaetigt"] = jetzt
    aendere_web(setzen)
    protokoll("Abgleich mit linuxmuster angefordert" + (" (fehlende Konten bestätigt)" if bestaetigt else ""))
    flash("Der Abgleich mit linuxmuster läuft. Nach einigen Sekunden neu laden.")
    ziel = request.form.get("zurueck", "")
    return redirect(url_for("freigabe", i=ziel) if ziel in meine_freigaben() else
                    url_for("freigabe_neu") if ziel == "neu" else
                    url_for("system") if ziel == "system" and session.get("admin") else url_for("start"))


@app.post("/freigabe/<i>/termine")
def termine(i):
    freigabe_pruefen(i)
    f, heute = request.form, dt.date.today()
    aktion = f.get("aktion", "")
    meldung = []

    def aendern(d):
        f_alt = kigw.freigaben(d)[i]
        tage = {t.isoformat() for t in kigw.freigabe_tage(d, i, {**f_alt, "beendet": False}, ausgesetzt=True)}
        if aktion == "tag":
            t = dt.date.fromisoformat(f["tag"])
            if not 0 <= (t - heute).days <= 366:
                return
            if t.isoformat() in tage:
                tage -= {t.isoformat()}
                meldung.append(f"{t:%d.%m.%Y} entfernt")
            else:
                frei, text = belegte_tage_weglassen(d, f_alt, {t.isoformat()}, i)
                tage |= set(frei)
                meldung.extend(([f"{t:%d.%m.%Y} freigegeben"] if frei else []) + ([text] if text else []))
        elif aktion == "zeitraum":
            frei, text = belegte_tage_weglassen(d, f_alt, zeitraum(f, heute) - tage, i)
            tage |= set(frei)
            meldung.extend([f"{len(frei)} Tag(e) hinzugefügt"] + ([text] if text else []))
        elif aktion == "alle_loeschen":
            tage = {t for t in tage if t < heute.isoformat()}
            meldung.append("Freigabe beendet. Neue Tage eintragen gibt sie wieder frei.")
        d["termine"][i] = sorted(tage)
        if "tage" in f_alt:                       # übernommenes Projekt: ab jetzt gelten die Tage aus dem Web
            d.setdefault("freigaben", {}).setdefault(i, {}).update(tage_im_web=True, beendet=False)

    try:
        aendere_web(aendern)          # kisync bemerkt die Änderung innerhalb von Sekunden
    except kigw.Fehler as e:
        meldung.append(f"Nicht gespeichert: {e}")
    except (ValueError, KeyError):
        meldung.append("Nicht gespeichert: Eingabe nicht verstanden.")
    for m in meldung:
        protokoll(f"Freigabe {i}: {m}")
        flash(m)
    return redirect(url_for("freigabe", i=i))


def erhoehen(sams, wo):
    """Tagesbudget für heute erhöhen. Gespeichert wird, wer um wie viel erhöht hat (Abrechnung); kisync setzt es um."""
    A = kigw.lade_settings()["azubis"]
    if lade_json(kigw.DECKEL).get("gesperrt"):
        flash("Der Schul-Deckel ist erreicht. Erhöhen ist erst wieder möglich, wenn er zurückgesetzt ist.")
        return
    heute, V = dt.date.today(), verzeichnis.laden()
    tag, erhoeht, grenze = heute.isoformat(), [], []

    def setzen(d):
        fg, zug = kigw.freigaben(d), verzeichnis.zugaenge(V, d, kigw.laufende(d, heute), heute)
        alle = d.setdefault("erhoeht", {})
        for alt in [t for t in alle if t < (heute - dt.timedelta(days=7)).isoformat()]:
            del alle[alt]                         # steht längst im Tagebuch der Abrechnung
        for sam in sams:
            i = zug.get(sam, {}).get(tag)
            if not i:
                continue
            liste = alle.setdefault(tag, {}).setdefault(sam, [])
            um = round(min(A["schritt"], A["max_tagesbudget"] - kigw.tagesbudget(fg[i], A, liste)), 2)
            if um > 0:
                liste.append({"von": session["user"], "name": session["name"], "um": um})
            (erhoeht if um > 0 else grenze).append(sam)
    aendere_web(setzen)
    e = lambda x: f"{x:.2f}".replace(".", ",")
    if erhoeht:
        protokoll(f"{wo}: Tagesbudget um {e(A['schritt'])} EUR erhöht (nur heute): {', '.join(sorted(erhoeht))}")
        flash(f"Tagesbudget für {len(erhoeht)} Azubi(s) um {e(A['schritt'])} € erhöht, gilt nur heute.")
    if grenze:
        flash(f"{len(grenze)} Azubi(s) sind schon an der Obergrenze von {e(A['max_tagesbudget'])} €. Mehr nur über die IT.")
    if not erhoeht and not grenze:
        flash("Nicht möglich: Heute ist niemand freigegeben.")


@app.post("/freigabe/<i>/budget")
def budget(i):
    V = verzeichnis.laden()
    dabei, wer = verzeichnis.mitglieder(V, freigabe_pruefen(i)), request.form.get("sam", "")
    if wer in dabei and not azubi_zeilen([wer], lade_web(), V)[0]["sichtbar"]:
        abort(403)
    erhoehen(sorted(dabei) if wer == "*alle*" else [wer] if wer in dabei else [], f"Freigabe {i}")
    return redirect(url_for("freigabe", i=i) + "#azubis")


# ---------------------------------------------------------------- Eine Klasse heute (auch ohne eigene Freigabe)
def klasse_pruefen(k):
    """(Verzeichnis, web, Freigabe heute oder None, darf Namen sehen). Namen und Verbrauch einzelner Azubis sieht nur,
    wer in der Klasse eingeschrieben ist oder sie heute freigegeben hat."""
    nur_lehrkraft()
    V, web, heute = verzeichnis.laden(), lade_web(), dt.date.today()
    if k not in V["klassen"]:
        abort(404)
    i = kigw.belegung(web, heute).get(k, {}).get(heute.isoformat())
    f = kigw.freigaben(web)[i] if i else None
    return V, web, f, darf_sehen(V, k, f)


@app.route("/klasse")
def klasse_suchen():
    nur_lehrkraft()
    k = request.args.get("name", "").strip()
    if k in verzeichnis.laden()["klassen"]:
        return redirect(url_for("klasse", k=k))
    flash("Diese Klasse gibt es in linuxmuster nicht.")
    return redirect(url_for("start"))


@app.route("/klasse/<k>")
def klasse(k):
    V, web, f, namen = klasse_pruefen(k)
    heute, A = dt.date.today(), kigw.lade_settings()["azubis"]
    azubis = [z for z in azubi_zeilen([s for s, p in V["azubis"].items() if p["klasse"] == k and p["ok"]], web, V) if z["freigabe"]]
    fg = kigw.freigaben(web)
    tage = [{"tag": dt.date.fromisoformat(t), "lehrkraft": fg[i].get("lehrkraft") or "–"}
            for t, i in sorted(kigw.belegung(web, heute).get(k, {}).items())]
    return render_template("klasse.html", k=k, f=f, azubis=azubis if namen else [], anzahl=len(azubis), namen=namen, A=A,
                           budget=kigw.freigabe_budget(f, A) if f else 0, heute=heute, tage=tage, deckel=lade_json(kigw.DECKEL))


@app.post("/klasse/<k>/budget")
def klasse_budget(k):
    V, _, _, namen = klasse_pruefen(k)
    dabei = [s for s, p in V["azubis"].items() if p["klasse"] == k and p["ok"]]
    wer = request.form.get("sam", "")
    if wer != "*alle*" and not (namen and wer in dabei):
        abort(403)
    erhoehen(dabei if wer == "*alle*" else [wer], f"Klasse {k}")
    return redirect(url_for("klasse", k=k))


# ---------------------------------------------------------------- Seite „Mein KI-Zugang“ (Azubis und Lehrkräfte)
KEYS_PRO_TAG = 5                                  # neue Keys je Person und Tag (Schutz vor Spielereien)


def eigene_zugaenge():
    """Zugang der angemeldeten Person: [(art, eintrag, gruppe)], art „azubis“ oder „lehrkraefte“."""
    sam = session["user"]
    erg = []
    if session.get("nur_zugang"):
        st = lade_json(kigw.AZUBIS)
        a = st.get("keys", {}).get(sam)
        if a:
            erg.append(("azubis", a, st))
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
        k = {"projekt": projekt, "titel": "", "von": "", "lehrkraft": projekt == "lehrkraefte",
             "maske": (neu or a).get("maske", ""),
             "abgeholt": bool(neu) or bool(a.get("key") and S["verteilung"]["home"]),
             "modelle": a.get("models") or [], "spend": None, "budget": a.get("max_budget"), "reset": None,
             "frei": None, "grund": "", "tage": []}
        if k["lehrkraft"]:
            k["frei"] = not st.get("gesperrt")
            k["grund"] = "gilt an allen Tagen, Monatsbudget" if k["frei"] else (st.get("deckel") or {}).get("gesperrt", "")
        else:
            h = a.get("heute") or {}
            heute = h.get("datum") == dt.date.today().isoformat()
            k["frei"], k["grund"] = h.get("aktiv") if heute else None, h.get("grund", "")
            if heute and h.get("freigabe"):
                k["titel"], k["von"] = h.get("titel", ""), h.get("lehrkraft", "")
            k["tage"] = [dt.date.fromisoformat(t) for t in a.get("tage", [])]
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
    Gruppe und Pseudonym gehen auf den neuen über. Der Klartext wird nirgends gespeichert."""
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
        if not info.get("key_alias"):
            raise kigw.Fehler("Key unbekannt")
        alias = info["key_alias"]
        litellm("POST", "/key/update", json={"key": alt, "key_alias": f"{alias}-ersetzt-{int(time.time())}"})
        litellm("POST", "/key/block", json={"key": alt})
        try:
            neu = litellm("POST", "/key/generate", json={
                "key_alias": alias, "team_id": info.get("team_id"), "budget_duration": info.get("budget_duration"),
                "max_budget": info.get("max_budget"), "spend": float(info.get("spend") or 0),
                "models": info.get("models") or [], "rpm_limit": info.get("rpm_limit"),
                "metadata": info.get("metadata") or {}}).json()["key"]
            if info.get("blocked"):               # heute keine Freigabe: auch der neue Key bleibt zu
                litellm("POST", "/key/block", json={"key": kigw.key_token(neu)})
        except (requests.RequestException, KeyError, ValueError):
            litellm("POST", "/key/update", json={"key": alt, "key_alias": alias})     # alten Key zurück
            if not info.get("blocked"):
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
    wer = "Lehrkräfte" if projekt == "lehrkraefte" else "Azubi"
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
                           summe=sum(p["kosten"] for p in projekte),
                           freigegeben=sum(p.get("budget", 0) for p in projekte), anfragen=sum(p["anfragen"] for p in projekte),
                           archiviert=f"{monat:%Y-%m}" in kigw.lade_archiv())


@app.route("/abrechnung.csv")
def abrechnung_csv():
    darf_abrechnung()
    monat = monat_aus(request.args.get("monat"))
    projekte = monatsabrechnung(monat)
    z4 = lambda x: f"{x:.4f}".replace(".", ",")
    # Texte aus linuxmuster: keine Formeln für Excel (=, +, -, @ am Anfang), kein Feldtrenner
    t = lambda x: ("'" + x if str(x).startswith(tuple("=+-@\t\r")) else str(x)).replace(";", ",")
    zeilen = ["Datum;Klasse;Lehrkraft;Freigabe;Aktion;Azubis;Budget EUR;Anfragen;Tokens;Verbraucht EUR"]
    for p in projekte:                            # ohne Tagebuch (Lehrkräfte-Keys, ältere Monate): eine Zeile je Monat
        for e in p.get("einzeln") or [{"tag": f"{monat:%Y-%m}", "titel": p["projekt"], "aktion": "", "azubis": p["azubis"],
                                       "budget": None, **{k: p[k] for k in ("anfragen", "tokens", "kosten")}}]:
            zeilen.append(";".join([e["tag"], t(p["klassen"]), t(p["lehrkraefte"]), t(e["titel"]), e["aktion"], str(e["azubis"]),
                                    "" if e["budget"] is None else z4(e["budget"]), str(e["anfragen"]), str(e["tokens"]),
                                    z4(e["kosten"])]))
    zeilen.append(";".join([f"{monat:%Y-%m}", "Summe", "", "", "", "", "", str(sum(p["anfragen"] for p in projekte)),
                            str(sum(p["tokens"] for p in projekte)), z4(sum(p["kosten"] for p in projekte))]))
    protokoll(f"Abrechnung {monat:%Y-%m} als CSV geladen")
    return ("\ufeff" + "\r\n".join(zeilen) + "\r\n", 200,
            {"Content-Type": "text/csv; charset=utf-8",
             "Content-Disposition": f"attachment; filename=ki-abrechnung-{monat:%Y-%m}.csv"})


if __name__ == "__main__":
    from waitress import serve
    serve(app, host=os.environ.get("KIGW_WEB_HOST", "127.0.0.1"), port=8080, threads=8)
