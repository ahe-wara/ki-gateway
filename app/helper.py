#!/usr/bin/env python3
"""helper - Steuerung des KI-Gateways (Container „steuerung“, root, als Einziger mit Zugriff auf Docker).

Die Web-Oberfläche (kiweb, ohne Docker-Rechte) legt Aufträge als JSON in /var/lib/ki-gateway/auftraege/jobs ab;
die Steuerung („helper.py dienst“) sieht alle 2 Sekunden nach. Aufträge sind nicht vertrauenswürdig:
jede Angabe wird hier geprüft, und es gibt nur die festen Aufträge unten (ein_auftrag).

Von Hand (auf dem Rechner: sudo ki-gateway ...):
  helper.py vorbereiten | apply | backup | restore DATEI | update PAKET|--version V [--aelter] | neuer-code
            | aufraeumen | status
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

OPT = "/opt/ki-gateway"                          # docker-compose.yml und .env (auf dem Rechner und hier gleich)
COMPOSEFILE = f"{OPT}/docker-compose.yml"
LITELLM_DIR = f"{OPT}/litellm"
ENV = f"{OPT}/.env"
TLS_DIR = "/etc/ki-gateway/tls"
CADDYDIR = f"{kigw.BASIS}/caddy"
CADDYFILE = f"{CADDYDIR}/conf/Caddyfile"         # im Container caddy: /etc/caddy/Caddyfile
CADDY_CA = f"{CADDYDIR}/data/caddy/pki/authorities/local/root.crt"
COMPOSE = ["docker", "compose", "--project-directory", OPT, "-p", "kigw"]
LAUFEND = ("db", "litellm", "caddy", "web", "kisync", "abholung")   # alles außer der Steuerung selbst
DIENSTE = ("kisync", "kiweb")
UID = {"root": 0, "kigw": 10000, "kiweb": 10001, "kisync": 10002, "abholen": 10003}   # fest im Image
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
    # Verwaltung von Caddy: nur im eigenen Container (localhost:2019), von anderen Containern nicht erreichbar
    glob_opt = ["\tskip_install_trust",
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
            "\trequest_body {\n\t\tmax_size 600MB\n\t}\n"
            "\t# OpenAI-kompatible API (LiteLLM), nur /v1 - die Verwaltung von LiteLLM bleibt intern\n"
            "\thandle /v1/* {\n\t\treverse_proxy litellm:4000 {\n\t\t\tflush_interval -1" + vertrauen + "\n\t\t}\n\t}\n"
            "\thandle {\n\t\treverse_proxy web:8080 {" + vertrauen + "\n\t\t}\n\t}\n"
            "}\n\n" + "\n\n".join(bloecke) + "\n")


def caddy_anwenden(S):
    """Caddyfile neu schreiben; erst prüfen (im Caddy-Container), dann übernehmen und neu laden."""
    os.makedirs(os.path.dirname(CADDYFILE), mode=0o755, exist_ok=True)
    text = caddyfile(S)
    if os.path.exists(CADDYFILE) and open(CADDYFILE).read() == text:
        return False
    laeuft = caddy_laeuft()
    if laeuft:
        schreibe_wenn_anders(CADDYFILE + ".neu", text, 0o644)
        try:
            run(COMPOSE + ["exec", "-T", "caddy", "caddy", "validate", "--adapter", "caddyfile",
                           "--config", "/etc/caddy/Caddyfile.neu"])
        finally:
            os.remove(CADDYFILE + ".neu")
    schreibe_wenn_anders(CADDYFILE, text, 0o644)
    if laeuft:
        run(COMPOSE + ["exec", "-T", "caddy", "caddy", "reload", "--adapter", "caddyfile", "--config", "/etc/caddy/Caddyfile"])
        log("HTTPS-Konfiguration (Caddy) neu geladen")
    return True


def caddy_laeuft():
    r = subprocess.run(COMPOSE + ["ps", "--status", "running", "-q", "caddy"], capture_output=True, text=True,
                       stdin=subprocess.DEVNULL)
    return r.returncode == 0 and bool(r.stdout.strip())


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
    caddy_anwenden(S)
    run(COMPOSE + ["up", "-d", *LAUFEND], timeout=900)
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
    os.makedirs(TLS_DIR, mode=0o700, exist_ok=True)      # Caddy-Container liest als root
    schreibe_wenn_anders(f"{TLS_DIR}/cert.pem", cert, 0o600)
    schreibe_wenn_anders(f"{TLS_DIR}/key.pem", key, 0o600)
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
                         f"{LITELLM_DIR}/config.yaml", kigw.SSHDIR, f"{CADDYDIR}/data"):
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


def env_setzen(**werte):
    env = lese_env()
    env.update({k: str(v) for k, v in werte.items()})
    schreibe_env(env)


def image_version(image):
    r = subprocess.run(["docker", "image", "inspect", image, "--format",
                        '{{ index .Config.Labels "org.opencontainers.image.version" }}'],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return r.stdout.strip() if r.returncode == 0 else None


def update(paket=None, version=None, aelter=False):
    """Update auf neue Images: aus einem Paket ki-gateway-<version>.tar.gz (mit Image) oder online von ghcr.io.
    Vorher Sicherung; klappt der Start der neuen Version nicht, laufen wieder die vorigen Images.
    Die Steuerung selbst wird zuletzt ersetzt (von einem kurzlebigen Hilfscontainer)."""
    alt_version = kigw.version()
    staging = tempfile.mkdtemp(prefix="update-", dir=kigw.BASIS)     # root, nicht im Ordner des Webs
    try:
        if paket:
            with open(paket, "rb") as f:
                log(f"Paket SHA-256: {hashlib.sha256(f.read()).hexdigest()} (mit der Prüfsumme des Releases vergleichen)")
            with tarfile.open(paket, "r:gz") as t:
                t.extractall(staging, filter="data")
            quelle = os.path.join(staging, "ki-gateway")
            neu_version = kigw.version(quelle)
            compose_neu = os.path.join(quelle, "docker-compose.yml")
            images = sorted(glob.glob(os.path.join(quelle, "images", "*.tar")))
            if not os.path.exists(compose_neu) or not images:
                raise kigw.Fehler("Das ist kein KI-Gateway-Paket ab 1.0 (docker-compose.yml oder Image fehlt).")
        else:
            neu_version = str(version or "").lstrip("v")
        if not re.fullmatch(r"[0-9][0-9A-Za-z.+-]{0,30}", neu_version or ""):
            raise kigw.Fehler("Keine gültige Version.")
        if kigw.versionsschluessel(neu_version) <= kigw.versionsschluessel(alt_version) and not aelter:
            raise kigw.Fehler(f"Version {neu_version}, installiert ist {alt_version}. "
                              "Zum Zurückgehen „auch zurückgehen“ ankreuzen.")
        image = f"{kigw.IMAGE}:{neu_version}"
        if paket:
            for datei in images:
                log(f"Image laden: {os.path.basename(datei)}")
                run(["docker", "load", "-q", "-i", datei], timeout=900)
        else:
            log(f"Image holen: {image}")
            run(["docker", "pull", "-q", image], timeout=1800)
        if image_version(image) != neu_version:
            raise kigw.Fehler(f"Das Image {image} trägt nicht die Version {neu_version}.")
        if not paket:
            compose_neu = os.path.join(staging, "docker-compose.yml")
            with open(compose_neu, "w") as f:
                f.write(run(["docker", "run", "--rm", "--entrypoint", "cat", image, "/app/docker-compose.yml"]))
        backup(f"vor Update von {alt_version}")
        log(f"Update von {alt_version} auf {neu_version}")
        compose_alt = open(COMPOSEFILE).read()
        neue_images_holen(compose_neu, neu_version)
        try:
            umstellen(open(compose_neu).read(), neu_version)
            laeuft = web_version()
            if laeuft != neu_version:
                raise kigw.Fehler(f"Die Web-Oberfläche meldet Version {laeuft}")
        except (kigw.Fehler, subprocess.SubprocessError) as e:
            log(f"Prüfung fehlgeschlagen ({e}) - zurück auf {alt_version}")
            umstellen(compose_alt, alt_version)
            raise kigw.Fehler(f"Update fehlgeschlagen, Version {alt_version} läuft wieder. Sicherung liegt vor.") from None
        alte_images_entfernen({alt_version, neu_version})
        # die Steuerung zuletzt ersetzen: ein Hilfscontainer startet sie mit dem neuen Image neu
        run(["docker", "run", "-d", "--rm", "--name", f"kigw-umschalten-{secrets.token_hex(3)}",
             "-v", "/var/run/docker.sock:/var/run/docker.sock", "-v", f"{OPT}:{OPT}", "--entrypoint", "sh", image,
             "-c", "sleep 5; exec " + " ".join(COMPOSE + ["up", "-d", "--no-deps", "steuerung"])])
        return f"Update auf Version {neu_version} installiert."
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def neue_images_holen(compose, version):
    """Fremde Images (Datenbank, LiteLLM, Caddy) vor dem Umschalten holen: ohne Netz bleibt alles, wie es ist."""
    env = dict(os.environ, KIGW_VERSION=version)
    for k, v in lese_env().items():
        env.setdefault(k, v)
    run(["docker", "compose", "-f", compose, "--project-directory", OPT, "-p", "kigw", "pull", "-q",
         "db", "litellm", "caddy"], timeout=1800, env=env)


def umstellen(compose_text, version):
    """docker-compose.yml und KIGW_VERSION setzen, vorbereiten (Ordner, Rechte) und alles außer der Steuerung
    mit den Images dieser Version starten."""
    schreibe_wenn_anders(COMPOSEFILE, compose_text, 0o644)
    env_setzen(KIGW_VERSION=version)
    run(COMPOSE + ["run", "--rm", "--no-deps", "steuerung", "python3", "/app/helper.py", "vorbereiten"], timeout=600)
    run(COMPOSE + ["up", "-d", "--remove-orphans", *LAUFEND], timeout=1800)
    run(COMPOSE + ["run", "--rm", "--no-deps", "steuerung", "python3", "/app/helper.py", "apply"], timeout=900)


def alte_images_entfernen(behalten):
    r = subprocess.run(["docker", "image", "ls", kigw.IMAGE, "--format", "{{.Tag}}"], capture_output=True, text=True)
    for tag in r.stdout.split():
        if tag not in behalten and tag != "<none>":
            subprocess.run(["docker", "image", "rm", f"{kigw.IMAGE}:{tag}"], capture_output=True)


def psql(befehl):
    return run(COMPOSE + ["exec", "-T", "db", "psql", "-U", "litellm", "-d", "litellm", "-tAq", "-c", befehl], timeout=1800)


def tagebuecher_loeschen(grenze):
    """Tagebücher der Abrechnung (Pseudonyme je Tag) vor der Löschfrist entfernen: Ihr Inhalt steckt summiert im Archiv."""
    for name in os.listdir(kigw.STATEDIR):
        m = re.fullmatch(r"tagebuch-(\d{4}-\d\d)\.json", name)
        if m and m.group(1) < f"{grenze:%Y-%m}":
            os.remove(os.path.join(kigw.STATEDIR, name))


def aufraeumen(heute=None):
    """Löschfrist: Einzelbuchungen älter als die eingestellten Monate löschen, vorher Monatssummen archivieren."""
    monate = int(kigw.lade_settings()["datenschutz"]["einzelbuchungen_monate"] or 0)
    if monate <= 0:
        return "Keine Löschfrist eingestellt."
    grenze = kigw.loeschgrenze(monate, heute)
    grenze_utc = dt.datetime.combine(grenze, dt.time()).astimezone().astimezone(dt.timezone.utc).replace(tzinfo=None)
    aeltester = psql('select min("startTime") from "LiteLLM_SpendLogs"').strip()
    if not aeltester or dt.datetime.fromisoformat(aeltester[:19]) >= grenze_utc:
        tagebuecher_loeschen(grenze)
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
    tagebuecher_loeschen(grenze)
    log(f"Löschfrist {monate} Monate: {n} Einzelbuchungen vor {grenze:%d.%m.%Y} gelöscht, Monatssummen archiviert")
    return f"{n} Einzelbuchungen vor {grenze:%d.%m.%Y} gelöscht."


def restore(datei):
    """Sicherung zurückspielen (auf dem Rechner: sudo ki-gateway restore DATEI)."""
    with tempfile.TemporaryDirectory(dir=kigw.BASIS) as tmp:
        with tarfile.open(datei, "r:gz") as t:
            t.extractall(tmp, filter="data")
        log("Web und kisync anhalten")
        run(COMPOSE + ["stop", "web", "kisync", "abholung"], timeout=300)
        if os.path.exists(kigw.ANMELDUNGEN):      # alle neu anmelden: der alte Stand kennt beendete Anmeldungen nicht
            os.unlink(kigw.ANMELDUNGEN)
        for pfad in (kigw.SETTINGS, kigw.WEBDATA, f"{LITELLM_DIR}/config.yaml"):
            q = tmp + "/dateien" + pfad
            if os.path.exists(q):
                if os.path.lexists(pfad):
                    os.unlink(pfad)
                shutil.copy2(q, pfad)
        q = tmp + "/dateien" + ENV
        if os.path.exists(q):                     # Geheimnisse der Sicherung, Version der laufenden Installation
            env = {k: v for k, v in (z.rstrip("\n").split("=", 1) for z in open(q) if "=" in z and not z.startswith("#"))}
            env.pop("DGPT_API_KEY", None)
            jetzt = lese_env()
            for k in ("KIGW_VERSION", "KIGW_IMAGE", "KIGW_SSH_PORT", "TZ"):
                if k in jetzt:
                    env[k] = jetzt[k]
            schreibe_env(env)
        for ordner in (kigw.STATEDIR, kigw.ARCHIVDIR, kigw.SECRETS, TLS_DIR, kigw.SSHDIR, f"{CADDYDIR}/data"):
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
    vorbereiten()
    apply(neustart_litellm=True)
    return "Sicherung zurückgespielt."


def vorbereiten():
    """Ordner, Rechte und Geheimnisse anlegen bzw. richten (Installation, Update, Übernahme von 0.9).
    Beliebig oft ausführbar: Vorhandenes bleibt, nur Besitzer und Rechte werden gerichtet."""
    U = UID

    def ordner(pfad, modus, besitzer="root", gruppe="root", inhalt=None):
        os.makedirs(pfad, exist_ok=True)
        os.chown(pfad, U[besitzer], U[gruppe])
        os.chmod(pfad, modus)
        if inhalt is not None:                      # Dateien darin: gleicher Besitzer, Rechte wie angegeben
            for wurzel, dirs, dateien in os.walk(pfad):
                for d in dirs:
                    p = os.path.join(wurzel, d)
                    if not os.path.islink(p):
                        os.chown(p, U[besitzer], U[gruppe])
                        os.chmod(p, modus)
                for n in dateien:
                    p = os.path.join(wurzel, n)
                    if not os.path.islink(p):
                        os.chown(p, U[besitzer], U[gruppe])
                        os.chmod(p, inhalt)

    B = kigw.BASIS
    ordner(B, 0o750, "root", "kigw")
    ordner(kigw.WEBDIR, 0o2750, "kiweb", "kigw", 0o640)
    ordner(kigw.STATEDIR, 0o2750, "kisync", "kigw", 0o640)
    for geheim in (kigw.SALTFILE, kigw.SETUPCODE):
        if os.path.exists(geheim):
            os.chmod(geheim, 0o600)
    ordner(kigw.AUFTRAEGE, 0o700, "kiweb", "kiweb", 0o600)
    for d in ("jobs", "neu", "uploads"):
        ordner(os.path.join(kigw.AUFTRAEGE, d), 0o700, "kiweb", "kiweb", 0o600)
    ordner(kigw.RESULTS, 0o750, "root", "kigw", 0o640)
    ordner(kigw.ARCHIVDIR, 0o750, "root", "kigw", 0o640)
    ordner(kigw.BACKUPS, 0o750, "root", "kiweb", 0o640)
    ordner(kigw.PUBLIC, 0o755, "root", "root", 0o644)
    ordner(CADDYDIR, 0o755)
    ordner(f"{CADDYDIR}/conf", 0o755)
    ordner(f"{CADDYDIR}/data", 0o700)
    ordner(os.path.dirname(kigw.KEYDIR), 0o755)
    ordner(kigw.KEYDIR, 0o2750, "kisync", "abholen", 0o640)
    ordner(kigw.TERMINEDIR, 0o2750, "abholen", "kigw", 0o640)
    ordner(kigw.LOGDIR, 0o750, "kiweb", "kiweb", 0o640)
    ordner(os.path.dirname(kigw.SECRETS), 0o755)
    ordner(kigw.SECRETS, 0o755)
    for d in DIENSTE:
        ordner(os.path.join(kigw.SECRETS, d), 0o700, d, d, 0o600)
    ordner(TLS_DIR, 0o700, "root", "root", 0o600)
    ordner(LITELLM_DIR, 0o755)

    # Geheimnisse: einmal erzeugt, danach nur an alle Dienste verteilt
    env = lese_env()
    if not env.get("LITELLM_MASTER_KEY"):
        raise kigw.Fehler(f"{ENV} fehlt oder ist unvollständig (install.sh ausführen).")
    os.chmod(ENV, 0o600)
    db_read = kigw.geheimnis("db-read", "kisync") or secrets.token_hex(16)
    for d in DIENSTE:
        setze_geheimnis("master-key", env["LITELLM_MASTER_KEY"], (d,))
        setze_geheimnis("db-read", db_read, (d,))
    if not kigw.geheimnis("web-secret", "kiweb"):
        setze_geheimnis("web-secret", secrets.token_hex(32), ("kiweb",))
    pub = {}
    for s in ("keys", "termine"):
        k = os.path.join(kigw.SECRETS, "kiweb", f"verteilung_{s}")
        if not os.path.exists(k):
            run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"ki-gateway-{s}", "-f", k])
        os.chown(k, U["kiweb"], U["kiweb"])
        os.chmod(k, 0o600)
        os.chown(k + ".pub", U["kiweb"], U["kiweb"])
        os.chmod(k + ".pub", 0o644)
        pub[s] = " ".join(open(k + ".pub").read().split()[:2])
    # Abholung: fester Host-Schlüssel, Zugang nur per rrsync in je einen Ordner
    ordner(kigw.SSHDIR, 0o755)
    hk = os.path.join(kigw.SSHDIR, "ssh_host_ed25519_key")
    if not os.path.exists(hk):
        run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "ki-gateway", "-f", hk])
    os.chmod(hk, 0o600)
    os.chmod(hk + ".pub", 0o644)
    schreibe_wenn_anders(os.path.join(kigw.SSHDIR, "authorized_keys"),
                         f'command="/usr/bin/rrsync -ro {kigw.KEYDIR}",restrict {pub["keys"]}\n'
                         f'command="/usr/bin/rrsync -wo {kigw.TERMINEDIR}",restrict {pub["termine"]}\n', 0o644)
    if not os.path.exists(f"{LITELLM_DIR}/config.yaml"):
        schreibe_wenn_anders(f"{LITELLM_DIR}/config.yaml", '{"model_list": []}\n', 0o644)
    S = kigw.lade_settings()
    if not os.path.exists(kigw.SETTINGS):
        kigw.aendere_settings(lambda s: None)
    os.chown(kigw.SETTINGS, U["kiweb"], U["kigw"])
    if not os.path.exists(CADDYFILE):
        schreibe_wenn_anders(CADDYFILE, caddyfile(S), 0o644)
    return "Ordner, Rechte und Geheimnisse in Ordnung."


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
        if d.get("version"):
            return {"meldung": update(version=str(d["version"]), aelter=bool(d.get("aelter")))}
        uid = str(d.get("upload", ""))
        if not re.fullmatch(r"[0-9a-f]{16}", uid):
            raise kigw.Fehler("Kein Update-Paket.")
        paket = os.path.join(kigw.UPLOADS, uid + ".tar.gz")
        try:
            return {"meldung": update(paket, aelter=bool(d.get("aelter")))}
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


def zustand():
    """Zustand der Container und Adressen des Rechners für die Seite „System“ (das Web hat keinen Docker-Zugriff)."""
    dienste = {}
    r = subprocess.run(COMPOSE + ["ps", "-a", "--format", "{{.Service}}\t{{.State}}\t{{.Status}}"],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
    for z in r.stdout.splitlines():
        t = z.split("\t")
        if len(t) == 3:
            dienste[t[0]] = f"{t[1]} ({t[2]})"
    try:
        ips = eigene_ips()
    except kigw.Fehler:
        ips = []
    for n in os.listdir(kigw.RESULTS):            # Ergebnisse anderer Schreiber (Übernahme von 0.9) lesbar machen
        p = os.path.join(kigw.RESULTS, n)
        if n.endswith(".json") and not os.path.islink(p) and os.stat(p).st_gid != UID["kigw"]:
            os.chown(p, 0, UID["kigw"])
            os.chmod(p, 0o640)
    daten = {"zeit": time.strftime("%d.%m.%Y %H:%M:%S"), "dienste": dict(sorted(dienste.items())), "ips": ips}
    kigw.json_schreiben(kigw.STATUS, daten, 0o640)
    os.chown(kigw.STATUS, 0, UID["kigw"])
    return daten


def status():
    S = kigw.lade_settings()
    print(f"Version {kigw.version()}, Einrichtung {'fertig' if S['einrichtung_fertig'] else 'offen'}")
    for d, z in zustand()["dienste"].items():
        print(f"  {d:10} {z}")


def dienst():
    """Dauerbetrieb im Container steuerung: Aufträge abarbeiten, Zustand melden, nachts die Löschfrist."""
    log(f"Steuerung {kigw.version()} gestartet")
    letzter_zustand, aufgeraeumt = 0, ""
    marke = os.path.join(kigw.RESULTS, "aufgeraeumt")
    if os.path.exists(marke):
        aufgeraeumt = open(marke).read().strip()
    while True:
        try:
            jobs()
            if time.time() - letzter_zustand > 30:
                zustand()
                letzter_zustand = time.time()
            heute = time.strftime("%Y-%m-%d")
            if time.strftime("%H:%M") >= "03:30" and aufgeraeumt != heute:
                aufgeraeumt = heute
                open(marke, "w").write(heute)
                log(aufraeumen())
        except Exception as e:  # noqa: BLE001 - die Steuerung läuft weiter
            log(f"FEHLER: {e}")
        time.sleep(2)


def main():
    if os.geteuid() != 0:
        sys.exit("Bitte als root aufrufen.")
    args = sys.argv[1:] or ["jobs"]
    try:
        if args[0] == "dienst":
            dienst()
        elif args[0] == "jobs":
            jobs()
        elif args[0] == "vorbereiten":
            print(vorbereiten())
        elif args[0] == "apply":
            print(apply("--litellm" in args, warten=600 if "--warten" in args else 60))
        elif args[0] == "backup":
            print(backup())
        elif args[0] == "restore" and len(args) == 2:
            print(restore(args[1]))
        elif args[0] == "update" and len(args) >= 3 and args[1] == "--version":
            print(update(version=args[2], aelter="--aelter" in args))
        elif args[0] == "update" and len(args) >= 2:
            print(update(args[1], aelter="--aelter" in args))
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
