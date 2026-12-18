#!/usr/bin/env python3
"""helper - privilegierte Schritte für KI-Gateway (läuft als root).

Die Web-Oberfläche (Benutzer kiweb) legt Aufträge als JSON in /var/lib/ki-gateway/auftraege/jobs ab;
ki-gateway-jobs.path startet daraufhin ki-gateway-jobs.service = "helper.py jobs".
Aufträge sind nicht vertrauenswürdig: jede Angabe wird hier geprüft.

Von Hand (als root, siehe Befehl ki-gateway):
  helper.py apply | backup | restore DATEI | update DATEI [--litellm] | neuer-code | status
"""
import datetime as dt
import glob
import grp
import hashlib
import json
import os
import pwd
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kigw  # noqa: E402

OPT = "/opt/ki-gateway"
LITELLM_DIR = f"{OPT}/litellm"
ENV = f"{LITELLM_DIR}/.env"
TLS_DIR = "/etc/ki-gateway/tls"
CADDYFILE = "/etc/caddy/Caddyfile"
CADDY_CA = "/var/lib/caddy/.local/share/caddy/pki/authorities/local/root.crt"
CADDY_ADMIN = "unix//var/lib/caddy/admin.sock"     # Verwaltung von Caddy nur für caddy und root, nicht über TCP
COMPOSE = ["docker", "compose", "--project-directory", LITELLM_DIR, "-p", "kigw"]
DIENSTE = ("kisync", "kiweb")
MAX_SICHERUNGEN = 10
PROTOKOLL = []


def log(text):
    zeile = f"{time.strftime('%H:%M:%S')} {text}"
    PROTOKOLL.append(zeile)
    print(zeile, flush=True)


def run(cmd, **kw):
    kw.setdefault("stdin", subprocess.DEVNULL)
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0:
        raise kigw.Fehler(f"{' '.join(cmd[:4])} …: {(r.stderr or r.stdout).strip()[-600:]}")
    return r.stdout


def schreibe_wenn_anders(pfad, inhalt, modus=0o644, besitzer="root", gruppe="root"):
    alt = open(pfad).read() if os.path.isfile(pfad) and not os.path.islink(pfad) else None
    if alt == inhalt:
        return False
    tmp = pfad + ".neu"
    if os.path.lexists(tmp):                     # Ordner können einem Dienst gehören: keinen Links folgen
        os.unlink(tmp)
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, modus), "w") as f:
        f.write(inhalt)
    os.chmod(tmp, modus)
    os.chown(tmp, pwd.getpwnam(besitzer).pw_uid, grp.getgrnam(gruppe).gr_gid)
    os.replace(tmp, pfad)
    return True


def lese_env():
    env = {}
    if os.path.exists(ENV):
        for z in open(ENV):
            if "=" in z and not z.startswith("#"):
                k, v = z.rstrip("\n").split("=", 1)
                env[k] = v
    return env


def schreibe_env(env):
    return schreibe_wenn_anders(ENV, "".join(f"{k}={v}\n" for k, v in env.items()), 0o600)


def pruefe_geheimnis(wert):
    wert = (wert or "").strip()
    if not wert or len(wert) > 500 or any(c in wert for c in "\r\n\0") or not wert.isprintable():
        raise kigw.Fehler("Ungültiger Wert.")
    return wert


def setze_geheimnis(name, wert, dienste=DIENSTE):
    for d in dienste:
        ordner = os.path.join(kigw.SECRETS, d)
        os.makedirs(ordner, mode=0o700, exist_ok=True)
        schreibe_wenn_anders(os.path.join(ordner, name), wert + "\n", 0o600, d, d)


# ---------------------------------------------------------------- Konfiguration erzeugen und anwenden
def litellm_params(S, a, m):
    """LiteLLM-Parameter für ein Modell eines Anbieters."""
    p = {"api_key": f"os.environ/{kigw.env_name(a['id'])}"}
    if a["art"] == "anthropic":
        p["model"] = f"anthropic/{m}"
    elif a["art"] == "azure":
        p.update(model=f"azure/{m}", api_base=a["api_base"], api_version=a.get("api_version") or "2024-10-21")
    else:
        p.update(model=f"openai/{m}", api_base=a["api_base"])
        if not a.get("key_gesetzt"):
            p["api_key"] = "keiner"              # lokaler Server ohne Key
    eintrag = next((x for x in S["modelle"] if x["anbieter"] == a["id"] and x["modell"] == m), {})
    if not a.get("kosten_vom_anbieter"):
        # Eigene Preise in Euro pro 1 Mio. Tokens. Meldet der Anbieter selbst Kosten (DeutschlandGPT: usage.cost),
        # bleiben die Felder leer, sonst hätten sie Vorrang vor dem gemeldeten Betrag.
        p["input_cost_per_token"] = float(eintrag.get("preis_ein") or 0) / 1e6
        p["output_cost_per_token"] = float(eintrag.get("preis_aus") or 0) / 1e6
    return p


def nutzbar(a):
    """Anbieter mit sicherer Adresse (https, http nur im Schulnetz); Anthropic hat eine feste Adresse."""
    return bool(a) and (a["art"] == "anthropic" or kigw.gueltige_base(a["api_base"]))


def litellm_config(S):
    liste, namen = [], set()
    for x in S["modelle"]:
        a = kigw.anbieter(S, x["anbieter"])
        if not nutzbar(a) or not kigw.MODELL_RE.match(x["modell"]):
            continue
        if x["modell"] in namen or not (x.get("azubis") or x.get("lehrkraefte")):
            continue
        namen.add(x["modell"])
        liste.append({"model_name": x["modell"], "litellm_params": litellm_params(S, a, x["modell"])})
    alias = {}
    for name, wert in (("schul-modell", S["standardmodell"]), ("ausweich", S["ausweichmodell"])):
        aid, _, m = (wert or "").partition("/")
        a = kigw.anbieter(S, aid)
        if nutzbar(a) and m and kigw.MODELL_RE.match(m):
            alias[name] = m
            if name == "schul-modell":
                liste.append({"model_name": "schul-modell", "litellm_params": litellm_params(S, a, m)})
            elif m not in namen:
                liste.append({"model_name": m, "litellm_params": litellm_params(S, a, m)})
    cfg = {
        # Das Denken (Reasoning) der Modelle wird nicht abgeschaltet (Vorgabe des Modells gilt).
        "model_list": liste,
        "litellm_settings": {"drop_params": True},
        "general_settings": {"master_key": "os.environ/LITELLM_MASTER_KEY",
                             "database_url": "os.environ/DATABASE_URL",
                             # Datenschutz: keine Inhalte von Anfragen und Antworten in der Datenbank
                             "store_prompts_in_spend_logs": False},
    }
    if "ausweich" in alias and alias.get("schul-modell") != alias["ausweich"]:
        # Fällt das Standardmodell aus, beantwortet das Ausweichmodell die Anfrage
        cfg["router_settings"] = {"fallbacks": [{"schul-modell": [alias["ausweich"]]}]}
    return "# erzeugt von KI-Gateway (Einstellungen im Web) - nicht von Hand ändern\n" + json.dumps(cfg, indent=2) + "\n"


def env_abgleichen(S):
    """Keys der Anbieter in .env: alte Variable aus 1.0 übernehmen, Keys entfernter Anbieter löschen."""
    env = lese_env()
    if "DGPT_API_KEY" in env:
        env.setdefault(kigw.env_name("dgpt"), env["DGPT_API_KEY"])
        del env["DGPT_API_KEY"]
    ids = {kigw.env_name(a["id"]) for a in S["anbieter"]}
    for k in [k for k in env if k.startswith("ANBIETER_") and k not in ids]:
        del env[k]
    return schreibe_env(env)


def eigene_ips():
    ips = []
    for z in run(["ip", "-4", "-o", "addr", "show", "scope", "global"]).splitlines():
        teile = z.split()
        dev, ip = teile[1], teile[3].split("/")[0]
        if dev.startswith(("docker", "br-", "veth")):
            continue
        ips.append(ip)
    return ips


def caddyfile(S):
    H = S["https"]
    host = H["hostname"].strip()
    if host and not kigw.gueltiger_host(host):
        raise kigw.Fehler("Ungültiger Hostname.")
    modus = H["modus"] if H["modus"] in ("intern", "letsencrypt", "eigen", "proxy") else "intern"
    proxies = [p for p in re.split(r"[\s,]+", H.get("proxy_ips", "")) if re.fullmatch(r"[0-9a-fA-F.:]+(/\d{1,3})?", p)]
    vertrauen = f"\n\t\t\ttrusted_proxies {' '.join(proxies)}" if modus == "proxy" and proxies else ""
    ips = eigene_ips()
    ist_ip = bool(re.fullmatch(r"[\d.]+", host))
    if modus == "eigen" and not os.path.exists(f"{TLS_DIR}/cert.pem"):
        modus = "intern"
    if ist_ip or not host:
        modus = "intern"                      # für IP-Adressen gibt es nur das eigene Zertifikat
    glob_opt = [f"\tadmin {CADDY_ADMIN}", "\tskip_install_trust",
                f"\tdefault_sni {host or (ips[0] if ips else 'localhost')}"]
    email = H.get("email", "").strip()
    if modus == "letsencrypt" and re.fullmatch(r"[^@\s\"{}]+@[^@\s\"{}]+", email):
        glob_opt.append(f"\temail {email}")
    tls = {"intern": "\ttls internal", "eigen": f"\ttls {TLS_DIR}/cert.pem {TLS_DIR}/key.pem", "letsencrypt": "",
           "proxy": "\ttls internal"}
    bloecke = []
    if host and not ist_ip:
        bloecke.append(f"{host} {{\n{tls[modus]}\n\timport ki\n}}")
    rest = [ip for ip in ips if ip != host] if not ist_ip else [host] + [ip for ip in ips if ip != host]
    rest = list(dict.fromkeys(rest + ["localhost"]))
    bloecke.append(", ".join(f"https://{x}" for x in rest) + " {\n\ttls internal\n\timport ki\n}")
    return ("# erzeugt von KI-Gateway (Einstellungen → HTTPS) - nicht von Hand ändern\n"
            "{\n" + "\n".join(glob_opt) + "\n}\n\n"
            "(ki) {\n"
            "\trequest_body {\n\t\tmax_size 100MB\n\t}\n"
            "\t# OpenAI-kompatible API (LiteLLM), nur /v1 - die Verwaltung von LiteLLM bleibt intern\n"
            "\thandle /v1/* {\n\t\treverse_proxy 127.0.0.1:4000 {\n\t\t\tflush_interval -1" + vertrauen + "\n\t\t}\n\t}\n"
            "\thandle {\n\t\treverse_proxy 127.0.0.1:8080 {" + vertrauen + "\n\t\t}\n\t}\n"
            "}\n\n" + "\n\n".join(bloecke) + "\n")


def litellm_bereit(sekunden=180):
    ende = time.time() + sekunden
    while time.time() < ende:
        try:
            with urllib.request.urlopen(kigw.LITELLM_URL + "/health/liveliness", timeout=5) as r:  # noqa: S310 feste Adresse
                if r.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(3)
    return False


def db_rolle():
    """Lesezugang kigw_read für Web und kisync: nur die Tabellen für Abrechnung und Deckel."""
    pw = kigw.geheimnis("db-read", "kisync")
    if not re.fullmatch(r"[0-9a-f]{32,64}", pw):
        raise kigw.Fehler("Passwort für den Datenbank-Lesezugang fehlt.")
    vorhanden = run(COMPOSE + ["exec", "-T", "db", "psql", "-U", "litellm", "-d", "litellm", "-Atc",
                               "select count(*) from pg_tables where tablename in "
                               "('LiteLLM_SpendLogs','LiteLLM_TeamTable')"]).strip()
    if vorhanden != "2":
        log("Datenbank-Tabellen von LiteLLM noch nicht angelegt - Lesezugang folgt später")
        return False
    run(COMPOSE + ["exec", "-T", "db", "psql", "-U", "litellm", "-d", "litellm", "-v", "ON_ERROR_STOP=1", "-c",
                   "DO $$BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='kigw_read') THEN "
                   f"CREATE ROLE kigw_read LOGIN PASSWORD '{pw}'; ELSE ALTER ROLE kigw_read LOGIN PASSWORD '{pw}'; "
                   "END IF; END$$; GRANT CONNECT ON DATABASE litellm TO kigw_read; "
                   "GRANT USAGE ON SCHEMA public TO kigw_read; "
                   'GRANT SELECT ON "LiteLLM_SpendLogs", "LiteLLM_TeamTable" TO kigw_read;'])
    return True


def apply(neustart_litellm=False, warten=60):
    """Einstellungen umsetzen: LiteLLM-Konfiguration, Caddy, Datenbank-Lesezugang, CA-Zertifikat."""
    S = kigw.lade_settings()
    neu_env = env_abgleichen(S)
    neu_cfg = schreibe_wenn_anders(f"{LITELLM_DIR}/config.yaml", litellm_config(S))
    if neu_cfg or neu_env or neustart_litellm:
        log("LiteLLM-Konfiguration geändert - LiteLLM startet neu")
        run(COMPOSE + ["up", "-d", "--force-recreate", "litellm"], timeout=600)
    else:
        run(COMPOSE + ["up", "-d"], timeout=600)
    if schreibe_wenn_anders(CADDYFILE, caddyfile(S)):
        run(["caddy", "validate", "--adapter", "caddyfile", "--config", CADDYFILE])
        # reload spricht die Verwaltung von Caddy an; wechselt deren Adresse (Update), hilft nur ein Neustart
        if subprocess.run(["systemctl", "reload", "caddy"], capture_output=True).returncode != 0:
            run(["systemctl", "restart", "caddy"])
        log("HTTPS-Konfiguration (Caddy) neu geladen")
    if litellm_bereit(warten):
        db_rolle()
    else:
        log("LiteLLM antwortet noch nicht")
    for _ in range(10):                          # Caddy legt die interne CA beim ersten Zertifikat an
        if os.path.exists(CADDY_CA):
            schreibe_wenn_anders(f"{kigw.PUBLIC}/ki-gateway-ca.crt", open(CADDY_CA).read(), 0o644)
            break
        time.sleep(1)
    return "Einstellungen übernommen."


def tls_hochladen(daten):
    cert, key = daten.get("cert", ""), daten.get("key", "")
    if "BEGIN CERTIFICATE" not in cert or "PRIVATE KEY" not in key or len(cert) + len(key) > 100000:
        raise kigw.Fehler("Zertifikat und Schlüssel bitte als PEM-Dateien hochladen.")
    with tempfile.TemporaryDirectory() as tmp:
        c, k = os.path.join(tmp, "c.pem"), os.path.join(tmp, "k.pem")
        open(c, "w").write(cert)
        with open(os.open(k, os.O_WRONLY | os.O_CREAT, 0o600), "w") as f:
            f.write(key)
        pub_c = run(["openssl", "x509", "-in", c, "-noout", "-pubkey"])
        pub_k = run(["openssl", "pkey", "-in", k, "-pubout"])
        if pub_c != pub_k:
            raise kigw.Fehler("Schlüssel passt nicht zum Zertifikat.")
        ende = run(["openssl", "x509", "-in", c, "-noout", "-enddate"]).strip()
    os.makedirs(TLS_DIR, mode=0o750, exist_ok=True)
    os.chown(TLS_DIR, 0, grp.getgrnam("caddy").gr_gid)
    schreibe_wenn_anders(f"{TLS_DIR}/cert.pem", cert, 0o640, "root", "caddy")
    schreibe_wenn_anders(f"{TLS_DIR}/key.pem", key, 0o640, "root", "caddy")
    return f"Zertifikat gespeichert ({ende}). " + apply()


def modelle_laden(aid):
    S = kigw.lade_settings()
    a = kigw.anbieter(S, aid)
    if not a:
        raise kigw.Fehler("Unbekannter Anbieter.")
    ids = kigw.modelle_abrufen(a, lese_env().get(kigw.env_name(aid), ""))
    return {"meldung": f"{len(ids)} Modelle gefunden.", "modelle": ids}


# ---------------------------------------------------------------- Sicherung, Update, Wiederherstellung
def backup(anlass="von Hand"):
    os.makedirs(kigw.BACKUPS, mode=0o750, exist_ok=True)
    name = f"ki-gateway-sicherung-{time.strftime('%Y%m%d-%H%M%S')}-v{kigw.version()}.tar.gz"
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "litellm.sql"), "w") as f:
            r = subprocess.run(COMPOSE + ["exec", "-T", "db", "pg_dump", "-U", "litellm", "--clean", "--if-exists",
                                          "litellm"], stdout=f, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                               text=True, timeout=1800)
        if r.returncode != 0:
            raise kigw.Fehler(f"Datenbank-Sicherung fehlgeschlagen: {r.stderr.strip()[-300:]}")
        json.dump({"version": kigw.version(), "zeit": time.strftime("%Y-%m-%d %H:%M:%S"), "anlass": anlass},
                  open(os.path.join(tmp, "info.json"), "w"))
        ziel = os.path.join(kigw.BACKUPS, name + ".tmp")
        with tarfile.open(ziel, "w:gz") as t:
            for datei in ("litellm.sql", "info.json"):
                t.add(os.path.join(tmp, datei), datei)
            for pfad in (kigw.SETTINGS, kigw.WEBDATA, kigw.STATEDIR, kigw.ARCHIVDIR, kigw.SECRETS, TLS_DIR, ENV,
                         f"{LITELLM_DIR}/config.yaml", "/var/lib/kisyncpull/.ssh/authorized_keys"):
                if os.path.exists(pfad):
                    t.add(pfad, "dateien" + pfad)
    os.chmod(ziel, 0o640)
    os.chown(ziel, 0, grp.getgrnam("kiweb").gr_gid)
    os.replace(ziel, ziel[:-4])
    alte = sorted(glob.glob(os.path.join(kigw.BACKUPS, "ki-gateway-sicherung-*.tar.gz")))[:-MAX_SICHERUNGEN]
    for a in alte:
        os.remove(a)
    log(f"Sicherung erstellt: {name} ({os.path.getsize(ziel[:-4]) // 1024} KB)")
    return name


def web_version(sekunden=90):
    ende = time.time() + sekunden
    while time.time() < ende:
        try:
            with urllib.request.urlopen("http://127.0.0.1:8080/health", timeout=5) as r:
                return json.load(r).get("version")
        except (OSError, ValueError):
            time.sleep(2)
    return None


def update(paket, litellm=False, aelter=False):
    """Update aus einem Paket ki-gateway-<version>.tar.gz: Sicherung, entpacken, install.sh --update,
    Prüfung; schlägt die Prüfung fehl, wird die vorige Version wieder aktiviert."""
    alt_version = kigw.version()
    alt_release = os.path.realpath(f"{OPT}/current")
    with open(paket, "rb") as f:
        log(f"Paket SHA-256: {hashlib.sha256(f.read()).hexdigest()} (mit der Prüfsumme des Releases vergleichen)")
    backup(f"vor Update von {alt_version}")
    staging = tempfile.mkdtemp(prefix="update-", dir=OPT)
    try:
        with tarfile.open(paket, "r:gz") as t:
            t.extractall(staging, filter="data")
        quelle = os.path.join(staging, "ki-gateway")
        neu_version = kigw.version(quelle)
        if not os.path.exists(os.path.join(quelle, "install.sh")) or not re.fullmatch(r"[0-9][0-9A-Za-z.+-]{0,30}",
                                                                                         neu_version):
            raise kigw.Fehler("Das ist kein KI-Gateway-Paket (install.sh oder VERSION fehlt).")
        if kigw.versionsschluessel(neu_version) <= kigw.versionsschluessel(alt_version) and not aelter:
            raise kigw.Fehler(f"Das Paket hat Version {neu_version}, installiert ist {alt_version}. "
                              "Zum Zurückgehen „auch ältere Version installieren“ ankreuzen.")
        log(f"Update von {alt_version} auf {neu_version}")
        r = subprocess.run(["bash", os.path.join(quelle, "install.sh"), "--update"] + (["--litellm"] if litellm else []),
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=1800)
        for z in (r.stdout + r.stderr).splitlines()[-40:]:
            log("  " + z)
        laeuft = web_version()
        if r.returncode != 0 or laeuft != neu_version:
            log(f"Prüfung fehlgeschlagen (install.sh {r.returncode}, Web meldet {laeuft}) - zurück auf {alt_version}")
            neu_release = os.path.realpath(f"{OPT}/current")
            tmp = f"{OPT}/current.zurueck"
            os.symlink(alt_release, tmp)
            os.replace(tmp, f"{OPT}/current")
            if neu_release != alt_release:
                shutil.rmtree(neu_release, ignore_errors=True)
            # alte Version spielt ihre Dienste-Dateien und Rechte wieder ein
            subprocess.run(["bash", os.path.join(alt_release, "install.sh"), "--update"], capture_output=True,
                           stdin=subprocess.DEVNULL, timeout=1800)
            run(["systemctl", "restart", "ki-gateway-web.service"])
            raise kigw.Fehler(f"Update fehlgeschlagen, Version {alt_version} ist wieder aktiv. Sicherung liegt vor.")
        # alte Versionen bis auf die vorige aufräumen
        behalten = {os.path.realpath(f"{OPT}/current"), alt_release}
        for d in glob.glob(f"{OPT}/releases/*"):
            if os.path.realpath(d) not in behalten:
                shutil.rmtree(d, ignore_errors=True)
        return f"Update auf Version {neu_version} installiert."
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def psql(befehl):
    return run(COMPOSE + ["exec", "-T", "db", "psql", "-U", "litellm", "-d", "litellm", "-tAq", "-c", befehl], timeout=1800)


def aufraeumen(heute=None):
    """Löschfrist: Einzelbuchungen älter als die eingestellten Monate löschen, vorher Monatssummen archivieren."""
    monate = int(kigw.lade_settings()["datenschutz"]["einzelbuchungen_monate"] or 0)
    if monate <= 0:
        return "Keine Löschfrist eingestellt."
    grenze = kigw.loeschgrenze(monate, heute)
    grenze_utc = dt.datetime.combine(grenze, dt.time()).astimezone().astimezone(dt.timezone.utc).replace(tzinfo=None)
    aeltester = psql('select min("startTime") from "LiteLLM_SpendLogs"').strip()
    if not aeltester or dt.datetime.fromisoformat(aeltester[:19]) >= grenze_utc:
        return f"Nichts zu löschen (Einzelbuchungen ab {grenze:%m.%Y} bleiben)."
    archiv = kigw.lade_archiv()
    monat = dt.date.fromisoformat(aeltester[:7] + "-01")
    while monat < grenze:
        if f"{monat:%Y-%m}" not in archiv:
            archiv[f"{monat:%Y-%m}"] = kigw.monatsabrechnung("kiweb", monat)
        monat = (monat + dt.timedelta(days=32)).replace(day=1)
    os.makedirs(kigw.ARCHIVDIR, mode=0o750, exist_ok=True)
    schreibe_wenn_anders(kigw.ARCHIV, json.dumps(archiv, indent=1, sort_keys=True, ensure_ascii=False), 0o640,
                         "root", "kigw")
    zeit = grenze_utc.isoformat(sep=" ")
    if not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", zeit):      # berechnet, nie aus Eingaben
        raise kigw.Fehler(f"Unerwartete Zeitangabe {zeit!r}")
    bedingung = f'"startTime" < \'{zeit}\''
    n = int(psql(f'select count(*) from "LiteLLM_SpendLogs" where {bedingung}').strip() or 0)  # noqa: S608
    psql(f'delete from "LiteLLM_SpendLogs" where {bedingung}')  # noqa: S608
    log(f"Löschfrist {monate} Monate: {n} Einzelbuchungen vor {grenze:%d.%m.%Y} gelöscht, Monatssummen archiviert")
    return f"{n} Einzelbuchungen vor {grenze:%d.%m.%Y} gelöscht."


def restore(datei):
    """Sicherung zurückspielen (von Hand: ki-gateway restore DATEI)."""
    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(datei, "r:gz") as t:
            t.extractall(tmp, filter="data")
        log("Dienste anhalten")
        subprocess.run(["systemctl", "stop", "kisync.timer", "kisync.path", "ki-gateway-web.service"])
        for pfad in (kigw.SETTINGS, kigw.WEBDATA, ENV, f"{LITELLM_DIR}/config.yaml",
                     "/var/lib/kisyncpull/.ssh/authorized_keys"):
            q = tmp + "/dateien" + pfad
            if os.path.exists(q):
                if os.path.lexists(pfad):
                    os.unlink(pfad)
                shutil.copy2(q, pfad)
        for ordner in (kigw.STATEDIR, kigw.ARCHIVDIR, kigw.SECRETS, TLS_DIR):
            q = tmp + "/dateien" + ordner
            if os.path.isdir(q):
                shutil.copytree(q, ordner, dirs_exist_ok=True)
        run(COMPOSE + ["up", "-d", "db"], timeout=600)
        time.sleep(5)
        with open(os.path.join(tmp, "litellm.sql")) as f:
            r = subprocess.run(COMPOSE + ["exec", "-T", "db", "psql", "-U", "litellm", "-d", "litellm", "-q"],
                               stdin=f, capture_output=True, text=True, timeout=1800)
        if r.returncode != 0:
            raise kigw.Fehler(f"Datenbank nicht wiederhergestellt: {r.stderr[-300:]}")
    run(["bash", f"{OPT}/current/install.sh", "--update"], timeout=1800)   # Rechte und Dienste wie gewohnt
    apply(neustart_litellm=True)
    return "Sicherung zurückgespielt."


def neuer_code():
    """Einmaliger Einrichtungscode (auch Notfallzugang, falls sich kein Admin mehr anmelden kann)."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    code = "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(3))
    neu = kigw.SETUPCODE + ".neu"
    if os.path.lexists(neu):                     # Ordner gehört kiweb: keinen Links folgen
        os.unlink(neu)
    with open(os.open(neu, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w") as f:
        f.write(hashlib.sha256(code.encode()).hexdigest() + "\n")
    pw = pwd.getpwnam("kiweb")
    os.chown(kigw.SETUPCODE + ".neu", pw.pw_uid, pw.pw_gid)
    os.replace(kigw.SETUPCODE + ".neu", kigw.SETUPCODE)
    return code


# ---------------------------------------------------------------- Aufträge der Web-Oberfläche
def ergebnis_schreiben(jid, daten):
    daten["id"] = jid
    daten["protokoll"] = PROTOKOLL[-80:]
    pfad = os.path.join(kigw.RESULTS, jid + ".json")
    kigw.json_schreiben(pfad, daten, 0o640)
    os.chown(pfad, 0, grp.getgrnam("kigw").gr_gid)


def ein_auftrag(job):
    a, d = job.get("aktion"), job.get("daten") or {}
    if a == "apply":
        return {"meldung": apply()}
    if a == "geheimnis":
        name, wert = d.get("name"), pruefe_geheimnis(d.get("wert"))
        if name == "ldap":
            setze_geheimnis("ldap", wert)
            return {"meldung": "Passwort für den Lese-Benutzer gespeichert."}
        if name.startswith("anbieter:") and kigw.ID_RE.match(name[9:]):
            env = lese_env()
            env[kigw.env_name(name[9:])] = wert
            schreibe_env(env)
            return {"meldung": "Key gespeichert. " + apply(neustart_litellm=True)}
        raise kigw.Fehler("Unbekanntes Geheimnis.")
    if a == "tls":
        return {"meldung": tls_hochladen(d)}
    if a == "modelle":
        return modelle_laden(str(d.get("anbieter", "")))
    if a == "backup":
        return {"meldung": f"Sicherung {backup()} erstellt."}
    if a == "update":
        uid = str(d.get("upload", ""))
        if not re.fullmatch(r"[0-9a-f]{16}", uid):
            raise kigw.Fehler("Kein Update-Paket.")
        paket = os.path.join(kigw.UPLOADS, uid + ".tar.gz")
        try:
            return {"meldung": update(paket, bool(d.get("litellm")), bool(d.get("aelter")))}
        finally:
            if os.path.exists(paket):
                os.remove(paket)
    raise kigw.Fehler("Unbekannter Auftrag.")


def jobs():
    for pfad in sorted(glob.glob(os.path.join(kigw.JOBS, "*"))):
        name = os.path.basename(pfad)
        try:
            if os.path.islink(pfad) or not re.fullmatch(r"\d+-[0-9a-f]{12}\.json", name) \
                    or os.path.getsize(pfad) > 200000:
                continue
            job = json.load(open(pfad))
        except (OSError, ValueError):
            job = None
        finally:
            if os.path.isdir(pfad) and not os.path.islink(pfad):
                shutil.rmtree(pfad, ignore_errors=True)
            elif os.path.lexists(pfad):
                os.remove(pfad)
        if not job:
            continue
        jid = name[:-5]
        PROTOKOLL.clear()
        ergebnis_schreiben(jid, {"status": "laeuft", "aktion": job.get("aktion")})
        try:
            erg = ein_auftrag(job)
            erg["status"] = "ok"
        except Exception as e:  # noqa: BLE001
            erg = {"status": "fehler", "meldung": str(e)}
        erg["aktion"] = job.get("aktion")
        ergebnis_schreiben(jid, erg)
        print(f"Auftrag {jid} {job.get('aktion')}: {erg['status']} {erg.get('meldung', '')}", flush=True)
    # alte Ergebnisse und liegengebliebene Uploads aufräumen
    for pfad in glob.glob(os.path.join(kigw.RESULTS, "*.json")) + glob.glob(os.path.join(kigw.UPLOADS, "*")):
        if time.time() - os.path.getmtime(pfad) > 7 * 86400:
            os.remove(pfad)


def status():
    S = kigw.lade_settings()
    print(f"Version {kigw.version()}, Einrichtung {'fertig' if S['einrichtung_fertig'] else 'offen'}")
    for d in ("ki-gateway-web", "kisync.timer", "kisync.path", "ki-gateway-jobs.path", "caddy", "docker"):
        print(f"  {d}: {subprocess.run(['systemctl', 'is-active', d], capture_output=True, text=True).stdout.strip()}")
    print(subprocess.run(COMPOSE + ["ps", "--format", "table {{.Service}}\t{{.Status}}"],
                         capture_output=True, text=True).stdout)


def main():
    if os.geteuid() != 0:
        sys.exit("Bitte als root aufrufen.")
    args = sys.argv[1:] or ["jobs"]
    try:
        if args[0] == "jobs":
            jobs()
        elif args[0] == "apply":
            print(apply("--litellm" in args, warten=600 if "--warten" in args else 60))
        elif args[0] == "backup":
            print(backup())
        elif args[0] == "restore" and len(args) == 2:
            print(restore(args[1]))
        elif args[0] == "update" and len(args) >= 2:
            print(update(args[1], "--litellm" in args, "--aelter" in args))
        elif args[0] == "aufraeumen":
            print(aufraeumen())
        elif args[0] == "neuer-code":
            print(neuer_code())
        elif args[0] == "status":
            status()
        else:
            sys.exit(__doc__)
    except kigw.Fehler as e:
        sys.exit(f"FEHLER: {e}")


if __name__ == "__main__":
    main()
