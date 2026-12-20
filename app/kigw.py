"""Gemeinsame Bausteine für KI-Gateway: Pfade, Einstellungen, Geheimnisse, LDAPS, Datenbank, Aufträge.

Teile (je ein Container, siehe docker-compose.yml):
  web        - kiweb: Web-Oberfläche (schreibt settings.json, web.json, legt Aufträge ab), keine Docker-Rechte
  kisync     - kisync: Abgleich linuxmuster -> LiteLLM (schreibt state/ und die Zugangsdateien)
  steuerung  - root mit Docker (helper.py): Geheimnisse, LiteLLM, Caddy, Update, Sicherung, Löschfrist
  abholung   - SSH für den linuxmuster-Server (nur rrsync)
"""
import copy
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import secrets
import socket
import ssl
import subprocess
import time

BASIS = "/var/lib/ki-gateway"
WEBDIR = f"{BASIS}/web"                  # gehört kiweb: alles, was die Web-Oberfläche schreibt
SETTINGS = f"{WEBDIR}/settings.json"
ANMELDUNGEN = f"{WEBDIR}/anmeldungen.json"   # offene Anmeldungen: Kennung, Benutzer, Beginn, Rolle (höchstens 12 Stunden)
WEBDATA = f"{WEBDIR}/web.json"           # Termine und Budget-Erhöhungen (Seite „KI-Zugang“)
STATEDIR = f"{BASIS}/state"              # von kisync geschrieben
STATE = f"{STATEDIR}/state.json"          # Gruppen bis 1.0.0-rc4 (Keys je Freigabe), nur noch für die Abrechnung
AZUBIS = f"{STATEDIR}/azubis.json"        # ein Key je Azubi: Pseudonym, Prüfsumme, heutiger Stand (schreibt kisync)
LEHRKRAEFTE = f"{STATEDIR}/lehrkraefte.json"
DECKEL = f"{STATEDIR}/deckel.json"
VERZEICHNIS = f"{STATEDIR}/verzeichnis.json"          # Klassennamen, Azubis laufender Freigaben (schreibt kisync)
ALTPROJEKTE = f"{STATEDIR}/altprojekte.json"          # laufende p_ki_-Projekte beim Update auf 1.0.0-rc4
SALTFILE = f"{STATEDIR}/salt"
AUFTRAEGE = f"{BASIS}/auftraege"         # gehört kiweb (ein Ordner = ein Mount, damit rename klappt)
JOBS = f"{AUFTRAEGE}/jobs"               # Aufträge an den Root-Dienst (Path-Unit)
JOBS_NEU = f"{AUFTRAEGE}/neu"            # hier entstehen Aufträge, bevor sie nach jobs/ wandern
UPLOADS = f"{AUFTRAEGE}/uploads"         # hochgeladene Update-Pakete
RESULTS = f"{BASIS}/results"             # Antworten der Steuerung
STATUS = f"{RESULTS}/status.json"        # Zustand der Container (schreibt die Steuerung)
LETZTER_LAUF = f"{BASIS}/state/letzter-lauf.json"   # letzter Abgleich (schreibt kisync)
BACKUPS = f"{BASIS}/backups"
ARCHIVDIR = f"{BASIS}/archiv"            # Monatssummen der Abrechnung (root, für kigw lesbar)
ARCHIV = f"{ARCHIVDIR}/abrechnung.json"
PUBLIC = f"{BASIS}/public"               # CA-Zertifikat zum Herunterladen
SETUPCODE = f"{WEBDIR}/setup-code.sha256"
NOTFALL = "notfall"                      # Rolle einer Anmeldung mit dem Einrichtungscode
SECRETS = "/etc/ki-gateway/secrets"      # je Dienst ein Ordner, Dateien 600
KEYDIR = "/srv/kisync/keys"              # Zugangsdateien zum Abholen durch den Schulserver
TERMINEDIR = "/srv/kisync/termine"       # KI-Termine.csv vom Schulserver
LITELLM_URL = os.environ.get("KIGW_LITELLM_URL", "http://127.0.0.1:4000")
DB_HOST = os.environ.get("KIGW_DB_HOST", "127.0.0.1")
IMAGE = os.environ.get("KIGW_IMAGE", "ghcr.io/ahe-wara/ki-gateway")
LOGDIR = "/var/log/ki-gateway"
SSHDIR = "/etc/ki-gateway/ssh"           # Host-Schlüssel und authorized_keys der Abholung
APPDIR = os.path.dirname(os.path.abspath(__file__))
# VERSION liegt im Image neben dem Code (/app), im Quellbaum eine Ebene höher
RELEASE = APPDIR if os.path.exists(os.path.join(APPDIR, "VERSION")) else os.path.dirname(APPDIR)

STANDARD = {
    "einrichtung_fertig": False,
    "schule": {"name": "", "logo": ""},          # unter „Rollen“ einstellbar
    "ldap": {"server": "", "port": 636, "fingerprint": "", "basedn": "", "binddn": ""},
    # Anbieter: {"id", "name", "art" (openai|anthropic|azure), "api_base", "api_version", "key_gesetzt",
    #            "kosten_vom_anbieter", "avv", "verfuegbar": [...], "von_hand": [...]}
    "anbieter": [],
    # freigegebene Modelle: {"anbieter", "modell", "azubis", "lehrkraefte", "preis_ein", "preis_aus"} (Euro/1 Mio. Tokens)
    "modelle": [],
    "standardmodell": "",                 # "anbieter/modell" -> Alias schul-modell
    "ausweichmodell": "",                 # "anbieter/modell" oder leer
    "https": {"hostname": "", "modus": "intern", "email": "", "proxy_ips": ""},
    # praefix, standard_tage, max_tage: nur noch für die Übernahme laufender p_ki_-Projekte (bis 1.0.0-rc3)
    "azubis": {"praefix": "p_ki_", "standard_tage": 1, "max_tage": 10, "tagesbudget": 0.50, "rpm": 10,
               "max_tagesbudget": 4.00, "schritt": 0.50},
    "deckel": {"tag": 15.00, "woche": 75.00},
    "datenschutz": {"einzelbuchungen_monate": 0},     # 0 = nicht löschen
    "lehrkraefte": {"aktiv": True, "monatsbudget": 10.00, "rpm": 20, "deckel_monat": 100.00, "nur_gruppe": ""},
    "rollen": {"admin_gruppe": "", "admin_benutzer": [], "abrechnung_gruppe": "", "abrechnung_benutzer": []},
    # home: Keys zusätzlich als Datei ins Home-Laufwerk (Server-Skript nötig); None = ältere Einstellungen
    "verteilung": {"adresse": "", "home": None,
                   "termine_csv": "/srv/samba/schools/default-school/share/teachers/KI-Termine.csv"},
    "erledigt": [],                       # Schritte des Einrichtungsassistenten
}

MODELL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,119}$")
HOST_RE = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


# Vorlagen für „Anbieter hinzufügen“. art: openai = OpenAI-kompatibel (die meisten Anbieter)
VORLAGEN = {
    "dgpt": {"name": "DeutschlandGPT", "art": "openai", "api_base": "https://api.deutschlandgpt.de/v2",
             "kosten_vom_anbieter": True},
    "openai_kompatibel": {"name": "OpenAI-kompatibler Anbieter", "art": "openai", "api_base": "https://"},
    "mistral": {"name": "Mistral", "art": "openai", "api_base": "https://api.mistral.ai/v1"},
    "openai": {"name": "OpenAI", "art": "openai", "api_base": "https://api.openai.com/v1"},
    "anthropic": {"name": "Anthropic", "art": "anthropic", "api_base": "https://api.anthropic.com"},
    "gemini": {"name": "Google Gemini", "art": "openai",
               "api_base": "https://generativelanguage.googleapis.com/v1beta/openai"},
    "azure": {"name": "Azure OpenAI", "art": "azure", "api_base": "https://NAME.openai.azure.com",
              "api_version": "2024-10-21"},
    "lokal": {"name": "Lokaler Server (Ollama, vLLM)", "art": "openai", "api_base": "http://10.0.0.X:11434/v1"},
}
ARTEN = {"openai": "OpenAI-kompatibel", "anthropic": "Anthropic", "azure": "Azure OpenAI"}
ID_RE = re.compile(r"^[a-z0-9]{1,20}$")


class Fehler(Exception):
    """Fehler mit verständlicher Meldung für die Oberfläche."""


def version(pfad=RELEASE):
    try:
        return open(os.path.join(pfad, "VERSION")).read().strip()
    except OSError:
        return "?"


def gueltiger_host(text):
    text = (text or "").strip()
    try:
        socket.inet_aton(text)
        return re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", text) is not None
    except OSError:
        return bool(HOST_RE.match(text))


# ---------------------------------------------------------------- Einstellungen
def _mischen(basis, neu):
    for k, v in neu.items():
        if isinstance(v, dict) and isinstance(basis.get(k), dict):
            _mischen(basis[k], v)
        else:
            basis[k] = v
    return basis


def migriere(s):
    """Einstellungen älterer Versionen umstellen (1.0: nur DeutschlandGPT unter "dgpt")."""
    alt = s.pop("dgpt", None)
    if alt and not s["anbieter"] and alt.get("key_gesetzt"):
        s["anbieter"] = [{"id": "dgpt", "name": "DeutschlandGPT", "art": "openai", "api_base": alt["api_base"],
                          "api_version": "", "key_gesetzt": True, "kosten_vom_anbieter": True, "avv": True,
                          "verfuegbar": alt.get("verfuegbar", []), "von_hand": []}]
        alle = list(dict.fromkeys(alt.get("modelle_azubis", []) + alt.get("modelle_lehrkraefte", [])))
        s["modelle"] = [{"anbieter": "dgpt", "modell": m, "azubis": m in alt.get("modelle_azubis", []),
                         "lehrkraefte": m in alt.get("modelle_lehrkraefte", []), "preis_ein": None,
                         "preis_aus": None} for m in alle]
        if alt.get("standardmodell"):
            s["standardmodell"] = "dgpt/" + alt["standardmodell"]
    s["erledigt"] = ["modelle" if e == "deutschlandgpt" else e for e in s["erledigt"]]
    if s["verteilung"].get("home") is None:     # bis 1.0.0-rc2: Verteilung per Skript war der einzige Weg
        s["verteilung"]["home"] = "verteilung" in s["erledigt"]
    return s


# ---------------------------------------------------------------- Freigaben
# Im Web angelegt, in web.json: {"titel", "lehrkraefte": [sam], "lehrkraft": Name, "klassen": [...], "dazu": [sam],
# "ohne": [sam], "budget": Euro/Tag, "angelegt"}; die Tage stehen in web.json unter "termine".
def lade_altprojekte():
    """Beim Update übernommene p_ki_-Projekte, aufgebaut wie Freigaben, mit "tage" aus Name, Kalender oder Terminliste."""
    try:
        with open(ALTPROJEKTE) as f:
            return json.load(f)["projekte"]
    except (OSError, ValueError, KeyError):
        return {}


def freigaben(web, alt=None):
    """Alle Freigaben: übernommene Projekte, darüber die Angaben aus dem Web."""
    erg = {i: dict(f) for i, f in (lade_altprojekte() if alt is None else alt).items()}
    for i, f in web.get("freigaben", {}).items():
        erg[i] = {**erg.get(i, {}), **f}
    weg = set(web["lk_weg"] if "lk_weg" in web else lade_lk_weg())
    for f in erg.values():                        # keine Lehrkraft mehr mit nutzbarem Konto: Freigabe ist ausgesetzt
        f["lk_weg"] = bool(f.get("lehrkraefte")) and set(f["lehrkraefte"]) <= weg
    return erg


def lade_lk_weg():
    """Lehrkräfte mit Freigaben, deren Konto in linuxmuster gesperrt oder gelöscht ist (stellt kisync fest)."""
    try:
        with open(VERZEICHNIS) as f:
            return json.load(f).get("lk_weg", [])
    except (OSError, ValueError):
        return []


def freigabe_tage(web, i, f, ausgesetzt=False):
    """Tage, an denen die Freigabe gilt; ausgesetzt=True: auch die Tage einer ausgesetzten Freigabe."""
    if f.get("beendet") or (f.get("lk_weg") and not ausgesetzt):
        return set()
    # übernommene Projekte: "tage" gilt, bis die Lehrkraft die Tage im Web zum ersten Mal ändert
    tage = f["tage"] if "tage" in f and not f.get("tage_im_web") else web.get("termine", {}).get(i, [])
    return {dt.date.fromisoformat(t) for t in tage}


def laufende(web, heute, alt=None):
    """Freigaben mit mindestens einem Tag ab heute."""
    return {i: f for i, f in freigaben(web, alt).items() if any(t >= heute for t in freigabe_tage(web, i, f))}


def belegung(web, ab, alt=None):
    """Pro Klasse und Tag gilt eine Freigabe: {klasse: {"JJJJ-MM-TT": kennung}} für Tage ab `ab`.
    Wer zuerst da war, steht in web.json unter "klassentage" (schreibt die Web-Oberfläche bei jeder Änderung).
    Gibt die erste Lehrkraft den Tag zurück, rückt die nächste Freigabe mit diesem Tag nach."""
    erster, erg = web.get("klassentage", {}), {}
    for i, f in sorted(freigaben(web, alt).items(), key=lambda x: (x[1].get("angelegt") or "", x[0])):
        tage = [t.isoformat() for t in freigabe_tage(web, i, f) if t >= ab]
        for k in f.get("klassen", []):
            for t in tage:
                if t not in erg.setdefault(k, {}) or erster.get(k, {}).get(t) == i:
                    erg[k][t] = i
    return {k: v for k, v in erg.items() if v}


def ausgesetzte(web, ab):
    """Tage ab `ab`, die durch ausgesetzte Freigaben wegfallen und die noch niemand übernommen hat:
    [{"klasse", "lehrkraft", "tage": [date]}]."""
    bel, erg = belegung(web, ab), {}
    for i, f in freigaben(web).items():
        tage = {t for t in freigabe_tage(web, i, f, ausgesetzt=True) if t >= ab} if f["lk_weg"] else set()
        for k in f.get("klassen", []):
            frei = {t for t in tage if t.isoformat() not in bel.get(k, {})}
            if frei:
                erg.setdefault((k, f.get("lehrkraft") or "–"), set()).update(frei)
    return [{"klasse": k, "lehrkraft": n, "tage": sorted(t)} for (k, n), t in sorted(erg.items())]


def belegt_von(bel, fg, klassen, tag, ausser=None):
    """Klassen, die an dem Tag schon jemand anderes freigegeben hat: {klasse: Lehrkraft}."""
    wer = {k: bel.get(k, {}).get(tag) for k in klassen}
    return {k: fg[i].get("lehrkraft") or fg[i].get("titel") or i for k, i in wer.items() if i and i != ausser and i in fg}


def freigabe_budget(f, A):
    return min(float(f.get("budget") or A["tagesbudget"]), float(A["max_tagesbudget"]))


def tagesbudget(f, A, erhoehungen):
    """Budget eines Azubis heute: Budget der Freigabe und Erhöhungen [{"name", "um"}], zusammen bis zur Obergrenze."""
    return round(min(freigabe_budget(f, A) + sum(float(e["um"]) for e in erhoehungen), float(A["max_tagesbudget"])), 2)


def key_token(key):
    """So speichert LiteLLM einen Key (SHA-256); Sperren, Ändern und Abfragen gehen auch damit."""
    return hashlib.sha256(key.encode()).hexdigest()


def key_maske(key):
    return f"sk-…{key[-4:]}"


def key_eintrag(a, mit_klartext):
    """Älteren Eintrag (nur Klartext-Key) um Token und Maske ergänzen; Klartext nur behalten, wenn er gebraucht wird
    (Datei fürs Home-Laufwerk)."""
    if a.get("key"):
        a.setdefault("token", key_token(a["key"]))
        a.setdefault("maske", key_maske(a["key"]))
        if not mit_klartext:
            del a["key"]
    return a


def versionsschluessel(v):
    """Zum Vergleichen: 0.9.0 < 0.9.1 < 1.0.0-rc1 < 1.0.0."""
    basis, _, vorab = (v or "0").partition("-")
    zahlen = tuple(int(x) if x.isdigit() else 0 for x in basis.split("."))
    return zahlen + (0,) * (4 - len(zahlen)), 0 if vorab else 1, vorab


def lade_settings():
    s = copy.deepcopy(STANDARD)
    if os.path.exists(SETTINGS):
        with open(SETTINGS) as f:
            _mischen(s, json.load(f))
    return migriere(s)


def anbieter(S, aid):
    return next((a for a in S["anbieter"] if a["id"] == aid), None)


def env_name(aid):
    return f"ANBIETER_{aid.upper()}_KEY"


def modellnamen(S, gruppe):
    """Modellnamen für die Keys einer Gruppe (azubis|lehrkraefte): schul-modell zuerst, dann die Auswahl."""
    return (["schul-modell"] if S["standardmodell"] else []) + [m["modell"] for m in S["modelle"] if m.get(gruppe)]


def privat(host):
    """Lokale Adressen dürfen ohne HTTPS angesprochen werden (eigener Server im Schulnetz)."""
    import ipaddress
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return "." not in host or host.endswith((".lan", ".local", ".intern", ".internal"))


def gueltige_base(url):
    m = re.fullmatch(r"(https?)://([A-Za-z0-9.-]+)(:\d+)?(/[A-Za-z0-9._/-]*)?", url or "")
    return bool(m) and (m.group(1) == "https" or privat(m.group(2)))


def modelle_abrufen(a, key):
    """Modellliste beim Anbieter abfragen. a = Anbieter-Eintrag. Azure: keine Liste (Deployments von Hand)."""
    import requests
    base = a["api_base"].rstrip("/")
    if a["art"] == "azure":
        return []
    if a["art"] == "anthropic":
        r = requests.get(base + "/v1/models", params={"limit": 1000}, timeout=20,
                         headers={"x-api-key": key, "anthropic-version": "2023-06-01"})
    else:
        r = requests.get(base + "/models", timeout=20, headers={"Authorization": f"Bearer {key}"} if key else {})
    if r.status_code in (401, 403):
        raise Fehler(f"Der Anbieter lehnt den Key ab (HTTP {r.status_code}).")
    r.raise_for_status()
    d = r.json()
    liste = d.get("data", d.get("models", [])) if isinstance(d, dict) else d
    ids = {str(m.get("id") or m.get("name") if isinstance(m, dict) else m) for m in liste}
    return sorted(i for i in ids if MODELL_RE.match(i))


def json_schreiben(pfad, daten, modus=0o640):
    tmp = f"{pfad}.tmp{os.getpid()}"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, modus), "w") as f:
        json.dump(daten, f, indent=2, sort_keys=True, ensure_ascii=False)
    os.chmod(tmp, modus)
    os.replace(tmp, pfad)


def aendere_json(pfad, fn, standard=None, modus=0o640):
    """Datei gesperrt lesen, mit fn ändern, atomar schreiben. Gibt das Ergebnis von fn zurück."""
    with open(pfad + ".lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        if os.path.exists(pfad):
            with open(pfad) as f:
                d = json.load(f)
        else:
            d = copy.deepcopy(standard) if standard is not None else {}
        erg = fn(d)
        json_schreiben(pfad, d, modus)
        return erg


def aendere_settings(fn):
    def wrap(d):
        voll = migriere(_mischen(copy.deepcopy(STANDARD), d))
        erg = fn(voll)
        d.clear()
        d.update(voll)
        return erg
    return aendere_json(SETTINGS, wrap)


def geheimnis(name, dienst):
    """Geheimnis des Dienstes lesen (/etc/ki-gateway/secrets/<dienst>/<name>), leer wenn nicht vorhanden."""
    try:
        with open(os.path.join(SECRETS, dienst, name)) as f:
            return f.read().strip()
    except OSError:
        return ""


def domain(basedn):
    return ".".join(t.split("=", 1)[1] for t in basedn.split(",") if t.strip().upper().startswith("DC="))


# ---------------------------------------------------------------- LDAPS mit Fingerabdruck
def zertifikat_holen(host, port=636):
    """Server-Zertifikat ohne Prüfung holen; Angaben zum Vergleich mit dem Fingerabdruck auf dem Server."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, int(port)), timeout=8) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as s:
                der = s.getpeercert(binary_form=True)
    except OSError as e:
        raise Fehler(f"Keine TLS-Verbindung zu {host}:{port} ({e}).") from e
    fp = hashlib.sha256(der).hexdigest()
    pem = ssl.DER_cert_to_PEM_cert(der)
    info = subprocess.run(["openssl", "x509", "-noout", "-subject", "-issuer", "-enddate", "-nameopt", "oneline"],
                          input=pem, capture_output=True, text=True).stdout
    felder = dict(z.split("=", 1) for z in info.splitlines() if "=" in z)
    return {"fingerprint": fp, "fingerprint_anzeige": fp_anzeige(fp),
            "subject": felder.get("subject", "").strip(), "issuer": felder.get("issuer", "").strip(),
            "bis": felder.get("notAfter", "").strip()}


def fp_anzeige(fp):
    return ":".join(fp[i:i + 2] for i in range(0, len(fp), 2)).upper()


def ldap_verbindung(L, user, password, fingerprint=None):
    """LDAPS-Verbindung; das Zertifikat muss zum bestätigten Fingerabdruck passen (Pinning).
    L = settings['ldap']. Wirft Fehler mit verständlicher Meldung."""
    from ldap3 import Connection, Server, Tls
    from ldap3.core.exceptions import LDAPException
    fp_soll = (fingerprint or L.get("fingerprint", "")).lower().replace(":", "")
    if not L.get("server") or not fp_soll:
        raise Fehler("linuxmuster-Verbindung ist noch nicht eingerichtet.")
    tls = Tls(validate=ssl.CERT_NONE)
    server = Server(L["server"], port=int(L.get("port", 636)), use_ssl=True, tls=tls, connect_timeout=8)
    conn = Connection(server, user=user, password=password, receive_timeout=20, read_only=True)
    try:
        conn.open()
        der = conn.socket.getpeercert(binary_form=True)
        if hashlib.sha256(der).hexdigest() != fp_soll:
            conn.unbind()
            raise Fehler("Das Zertifikat des linuxmuster-Servers hat sich geändert. "
                         "Admin: unter Einstellungen → linuxmuster neu bestätigen.")
        if not conn.bind():
            raise Fehler("Anmeldung abgelehnt (Benutzer oder Passwort falsch).")
    except LDAPException as e:
        raise Fehler(f"LDAP-Fehler: {e}") from e
    return conn


def ldap_dienst(S, dienst):
    L = S["ldap"]
    return ldap_verbindung(L, L["binddn"], geheimnis("ldap", dienst))


# ---------------------------------------------------------------- Datenbank (nur lesen)
def sql(dienst, abfrage, params=()):
    import psycopg2
    conn = psycopg2.connect(host=DB_HOST, port=5432, dbname="litellm", user="kigw_read",
                            password=geheimnis("db-read", dienst), connect_timeout=5)
    try:
        with conn.cursor() as cur:
            cur.execute(abfrage, params)
            return cur.fetchall()
    finally:
        conn.close()


def ausgaben_seit(dienst, seit, nur_team=None, ohne_team=None):
    """Kosten aller Buchungen in LiteLLM seit dem Zeitpunkt (aware datetime)."""
    q = 'select coalesce(sum(spend),0) from "LiteLLM_SpendLogs" where "startTime" >= %s'
    p = [seit.astimezone(dt.timezone.utc).replace(tzinfo=None)]
    if nur_team:
        q += " and team_id = %s"
        p.append(nur_team)
    if ohne_team:
        q += " and team_id is distinct from %s"
        p.append(ohne_team)
    return float(sql(dienst, q, p)[0][0] or 0)


# ---------------------------------------------------------------- Aufträge an den Root-Dienst
def auftrag(aktion, daten=None, warten=0):
    """Auftrag an die Steuerung ablegen (sie sieht alle 2 Sekunden nach). Mit warten>0 auf das Ergebnis warten."""
    jid = f"{int(time.time())}-{secrets.token_hex(6)}"
    tmp = os.path.join(JOBS_NEU, jid + ".json")
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump({"id": jid, "aktion": aktion, "daten": daten or {}}, f)
    os.rename(tmp, os.path.join(JOBS, jid + ".json"))
    if warten:
        return warte_auf(jid, warten)
    return {"id": jid, "status": "wartet"}


def ergebnis(jid):
    if not re.fullmatch(r"\d+-[0-9a-f]{12}", jid or ""):
        return None
    try:
        with open(os.path.join(RESULTS, jid + ".json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def warte_auf(jid, sekunden):
    ende = time.time() + sekunden
    while time.time() < ende:
        e = ergebnis(jid)
        if e and e.get("status") in ("ok", "fehler"):
            return e
        time.sleep(0.5)
    return {"id": jid, "status": "laeuft", "meldung": "Der Auftrag läuft noch."}


# ---------------------------------------------------------------- Abrechnung und Löschfrist
def loeschgrenze(monate, heute=None):
    """Erster Tag des ältesten Monats, dessen Einzelbuchungen bleiben: laufender Monat und `monate` volle Monate davor."""
    heute = heute or dt.date.today()
    n = heute.year * 12 + heute.month - 1 - int(monate)
    return dt.date(n // 12, n % 12 + 1, 1)


def lade_archiv():
    try:
        with open(ARCHIV) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def tagebuch_pfad(monat):
    """Wer an welchem Tag für wen freigegeben und erhöht hat, ein Monat je Datei (schreibt kisync):
    {"JJJJ-MM-TT": {"f": {kennung: [titel, lehrkraft]}, "a": {pseudonym: [klasse, kennung, budget]},
                    "e": {pseudonym: [[lehrkraft, um], ...]}}}"""
    return f"{STATEDIR}/tagebuch-{monat:%Y-%m}.json"


def lade_tagebuch(monat):
    try:
        with open(tagebuch_pfad(monat)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def aufteilen(kosten, budget, erhoehungen):
    """Kosten eines Azubis an einem Tag: bis zum Budget der Freigabe zu deren Lehrkraft, darüber der Reihe nach zu
    den Lehrkräften, die erhöht haben. Was darüber hinausgeht (letzte laufende Anfrage), zählt zum letzten Anteil."""
    teile = [budget] + [um for _, um in erhoehungen]
    erg = []
    for n, teil in enumerate(teile):
        anteil = kosten if n == len(teile) - 1 else min(kosten, teil)
        erg.append(anteil)
        kosten -= anteil
    return erg


def buchungen(dienst, von, bis):
    """Summen je Gruppe, Key und Tag: [(team_id, gruppe, pseudonym, datum, anfragen, tokens, kosten)]."""
    utc = lambda d: dt.datetime.combine(d, dt.time()).astimezone().astimezone(dt.timezone.utc).replace(tzinfo=None)
    return sql(dienst,
               'select coalesce(s.team_id, \'\'), coalesce(t.team_alias, \'\'), '
               'coalesce(s.metadata->>\'user_api_key_alias\', s.api_key), '
               '(s."startTime" at time zone \'UTC\' at time zone \'Europe/Berlin\')::date, count(*), '
               'coalesce(sum(s.prompt_tokens),0) + coalesce(sum(s.completion_tokens),0), coalesce(sum(s.spend),0) '
               'from "LiteLLM_SpendLogs" s left join "LiteLLM_TeamTable" t on t.team_id = s.team_id '
               'where s."startTime" >= %s and s."startTime" < %s group by 1, 2, 3, 4', (utc(von), utc(bis)))


def verbrauch_heute(dienst, heute):
    """Kosten je Pseudonym heute (LiteLLM bucht mit bis zu einer Minute Verzug)."""
    erg = {}
    for _, _, alias, _, _, _, kosten in buchungen(dienst, heute, heute + dt.timedelta(days=1)):
        erg[alias] = erg.get(alias, 0.0) + float(kosten)
    return erg


def monatsabrechnung(dienst, monat):
    """Kosten eines Monats nach Klasse und Lehrkraft, darin je Tag, was freigegeben, erhöht und verbraucht wurde.
    Gruppen ohne Tagebuch (Lehrkräfte-Keys, IT, Keys je Freigabe bis 1.0.0-rc4) stehen als eine Zeile je Gruppe da.
    Monate, deren Einzelbuchungen gelöscht sind, kommen aus dem Archiv."""
    archiv = lade_archiv()
    if f"{monat:%Y-%m}" in archiv:
        return archiv[f"{monat:%Y-%m}"]
    buch, gebucht, rest = lade_tagebuch(monat), {}, {}
    for team_id, gruppe, alias, tag, anfragen, tokens, kosten in buchungen(
            dienst, monat, (monat + dt.timedelta(days=32)).replace(day=1)):
        werte = (int(anfragen), int(tokens), float(kosten))
        if alias in buch.get(str(tag), {}).get("a", {}):
            gebucht[str(tag), alias] = [x + y for x, y in zip(gebucht.get((str(tag), alias), (0, 0, 0.0)), werte, strict=True)]
        else:
            r = rest.setdefault(team_id, {"gruppe": gruppe, "keys": set(), "tage": set(), "summe": [0, 0, 0.0]})
            r["keys"].add(alias)
            r["tage"].add(tag)
            r["summe"] = [x + y for x, y in zip(r["summe"], werte, strict=True)]

    zeilen = {}

    def buche(klasse, lehrkraft, tag, aktion, titel, alias, budget, anfragen, tokens, kosten):
        z = zeilen.setdefault((klasse, lehrkraft), {"projekt": set(), "keys": set(), "tage": set(), "einzeln": {}})
        z["projekt"].add(titel)
        if kosten or anfragen:
            z["keys"].add(alias)
            z["tage"].add(tag)
        e = z["einzeln"].setdefault((tag, aktion, titel), {"tag": tag, "aktion": aktion, "titel": titel, "azubis": set(),
                                                           "budget": 0.0, "anfragen": 0, "tokens": 0, "kosten": 0.0})
        e["azubis"].add(alias)
        for k, v in (("budget", budget), ("anfragen", anfragen), ("tokens", tokens), ("kosten", kosten)):
            e[k] += v

    for tag, b in buch.items():
        for alias, (klasse, i, budget) in b.get("a", {}).items():
            titel, lehrkraft = b["f"][i]
            erhoeht = b.get("e", {}).get(alias, [])
            anfragen, tokens, kosten = gebucht.get((tag, alias), (0, 0, 0.0))
            teile = aufteilen(kosten, budget, erhoeht)
            buche(klasse, lehrkraft, tag, "freigegeben", titel, alias, budget, anfragen, tokens, teile[0])
            for (name, um), teil in zip(erhoeht, teile[1:], strict=True):
                buche(klasse, name, tag, "erhöht", titel, alias, um, 0, 0, teil)

    projekte = []
    for (klasse, lehrkraft), z in zeilen.items():
        einzeln = [{**e, "azubis": len(e["azubis"]), "budget": round(e["budget"], 2)}
                   for _, e in sorted(z["einzeln"].items(), key=lambda x: (x[0][0], x[0][1] != "freigegeben", x[0][2]))]
        projekte.append({"projekt": ", ".join(sorted(z["projekt"])), "kennung": "", "lehrkraefte": lehrkraft,
                         "klassen": klasse, "azubis": len(z["keys"]), "tage": len(z["tage"]), "einzeln": einzeln,
                         **{k: sum(e[k] for e in einzeln) for k in ("budget", "anfragen", "tokens", "kosten")}})
    try:
        with open(STATE) as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    nach_team = {v.get("team_id"): (n, v) for n, v in st.items() if v.get("team_id")}
    for team_id, r in rest.items():
        name, v = nach_team.get(team_id, (r["gruppe"] or "ohne Freigabe (IT, Tests)", {}))
        info = v.get("info", {})
        anfragen, tokens, kosten = r["summe"]
        projekte.append({"projekt": info.get("titel") or name, "kennung": name if info.get("titel") else "",
                         "lehrkraefte": ", ".join(info.get("lehrkraefte", [])),
                         "klassen": ", ".join(info.get("klassen", [])), "azubis": len(r["keys"]), "tage": len(r["tage"]),
                         "anfragen": anfragen, "tokens": tokens, "kosten": kosten})
    projekte.sort(key=lambda p: (not p.get("einzeln"), p["klassen"] if p.get("einzeln") else "", -p["kosten"]))
    return projekte
