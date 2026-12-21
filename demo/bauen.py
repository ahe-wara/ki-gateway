#!/usr/bin/env python3
"""Klick-Demo: die echte Web-Oberfläche mit erfundenen Beispieldaten als statische HTML-Seiten.

Die Seiten kommen aus der App selbst (Flask-Testclient, echte Vorlagen); linuxmuster und LiteLLM sind
nachgebildet wie in den Unit-Tests (tests/conftest.py), die Keys und das Tagebuch der Abrechnung legt der
echte Abgleich (kisync) an. Formulare und Downloads haben in der Demo keine Wirkung.

Aufruf (Linux, im Test-Image, siehe .github/workflows/demo.yml):
  python3 demo/bauen.py <zielordner>
"""
import datetime as dt
import hashlib
import json
import os
import pathlib
import random
import re
import shutil
import sys
import tempfile
import time
import urllib.parse

HIER = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HIER), "tests"))   # im Image: /app-tests/tests

import conftest  # noqa: E402  (setzt auch den Pfad zur App)
import kigw  # noqa: E402
import kisync  # noqa: E402
import verzeichnis  # noqa: E402

HOST = "ki.schule.example"
SCHULE = "Berufsschule Musterstadt"
ROLLEN = [("lehrkraft", "Als Lehrkraft", "pbeispiel", "Freigaben für Klassen anlegen, Verbrauch sehen, Budget erhöhen"),
          ("azubi", "Als Azubi", "abecker", "„Mein KI-Zugang“: Key abholen, Tage und Verbrauch sehen"),
          ("admin", "Als Admin", "iadmin", "Abrechnung, Einstellungen und System")]
KLASSEN = {
    "fi23a": ["Anna Becker", "Ben Schulz", "Cem Çelik", "Dana Wolf", "Emil Braun", "Fatma Yılmaz", "Greta Klein",
              "Hannes Vogel"],
    "fi23b": ["Ida Krause", "Jan Richter", "Kira Neumann", "Luca Schmitt", "Mia Hoffmann", "Noah Wagner"],
    "it24a": ["Ole Fischer", "Paula Weber", "Quirin Lange", "Rana Haddad", "Sophie Koch"],
}
DOWNLOADS = ("/logout", "/zertifikat", "/abrechnung.csv", "/system/sicherung/", "/einstellungen/verteilung/skript",
             "/setup", "/login", "/health")
MAX_SEITEN = 60                                  # je Rolle; Monate der Abrechnung nicht endlos verfolgen

BAND = """<div class="demo-band">Demo mit Beispieldaten · Eingaben und Knöpfe ohne Wirkung · \
<a href="{zurueck}">Rolle wechseln</a></div>
<div class="demo-hinweis" id="demo-hinweis" role="status" hidden>In der Demo ohne Wirkung</div>
<style>.demo-band{{background:#0A7584;color:#fff;text-align:center;padding:.45rem 1rem;font-size:.92rem}}
.demo-band a{{color:#fff}} .demo-hinweis{{position:fixed;left:50%;bottom:1.5rem;transform:translateX(-50%);
background:#1E1E24;color:#fff;padding:.7rem 1.2rem;border-radius:8px;box-shadow:0 4px 14px #0004;z-index:9}}</style>
<script>
function demoHinweis(){{var h=document.getElementById('demo-hinweis');h.hidden=false;
 clearTimeout(window.demoZeit);window.demoZeit=setTimeout(function(){{h.hidden=true}},2200)}}
document.addEventListener('submit',function(e){{e.preventDefault();e.stopPropagation();demoHinweis()}},true);
document.addEventListener('click',function(e){{var a=e.target.closest('a[href="#demo"]');
 if(a){{e.preventDefault();e.stopPropagation();demoHinweis()}}}},true);
</script>"""


# ---------------------------------------------------------------- Beispieldaten
def werktage(heute, ab, n):
    """n Werktage ab heute+ab (rückwärts bei negativem ab), sortiert."""
    erg, t, schritt = [], heute + dt.timedelta(days=ab), -1 if ab < 0 else 1
    while len(erg) < n:
        if t.weekday() < 5:
            erg.append(t)
        t += dt.timedelta(days=schritt)
    return sorted(erg)


def sam(name):
    vor, nach = name.split(" ", 1)
    return (vor[0] + nach).lower().replace("ç", "c").replace("ı", "i")


def beispieldaten(ldap, heute):
    """linuxmuster, Einstellungen und Freigaben; die Keys legt danach kisync an."""
    for k, namen in KLASSEN.items():
        for n in namen:
            ldap.person(sam(n), klasse=k, vorname=n.split()[0], nachname=n.split(" ", 1)[1])
    ldap.person("pbeispiel", rolle="teacher", vorname="Petra", nachname="Beispiel")
    ldap.person("jmuster", rolle="teacher", vorname="Jonas", nachname="Muster")
    ldap.person("iadmin", rolle="staff", vorname="Ina", nachname="Admin")
    ldap.klassen.update({"fi23a": ["pbeispiel"], "fi23b": ["jmuster"], "it24a": ["pbeispiel", "jmuster"]})

    def einstellen(s):
        s["schule"].update(name=SCHULE)
        s["https"].update(hostname=HOST)
        s["ldap"].update(server="192.0.2.1", fingerprint="00" * 32)          # Adressen aus dem Doku-Bereich
        s["rollen"].update(admin_benutzer=["iadmin"])
        s["lehrkraefte"].update(aktiv=True)
        s["verteilung"].update(adresse=HOST)
        s["anbieter"][0].update(name="Beispielanbieter", api_base="https://api.anbieter.example/v1")
        s["anbieter"][0]["verfuegbar"] = ["kleines-modell", "grosses-modell"]
        s["modelle"][0]["modell"], s["modelle"][1]["modell"] = "kleines-modell", "grosses-modell"
        s["standardmodell"] = "dgpt/kleines-modell"
    conftest.einstellungen(einstellen)

    vorher, nachher = werktage(heute, -1, 3), werktage(heute, 1, 4)
    f = lambda titel, lk, name, klassen, budget: {  # noqa: E731
        "titel": titel, "lehrkraefte": [lk], "lehrkraft": name, "klassen": klassen, "dazu": [], "ohne": [],
        "budget": budget, "angelegt": (heute - dt.timedelta(days=14)).isoformat()}
    iso = lambda tage: [t.isoformat() for t in tage]  # noqa: E731
    web = {"freigaben": {
        "f-demo-web1": f("Webprojekt Lernfeld 10", "pbeispiel", "Petra Beispiel", ["fi23a"], 0.5),
        "f-demo-db01": f("Datenbanken mit KI", "jmuster", "Jonas Muster", ["fi23b"], 1.0),
        "f-demo-pr01": f("Prüfungsvorbereitung", "pbeispiel", "Petra Beispiel", ["it24a"], 0.5),
        "f-demo-bw01": f("Bewerbungstraining", "pbeispiel", "Petra Beispiel", ["it24a"], 0.5)},
        "termine": {"f-demo-web1": iso(vorher + [heute] + nachher), "f-demo-db01": iso([heute] + nachher[:2]),
                    "f-demo-pr01": iso(werktage(heute, 7, 3)), "f-demo-bw01": iso(werktage(heute, -8, 2))},
        "erhoeht": {heute.isoformat(): {"fyilmaz": [{"von": "pbeispiel", "name": "Petra Beispiel", "um": 0.5}]}}}
    kigw.json_schreiben(kigw.WEBDATA, web)
    return sorted({t for tage in web["termine"].values() for t in tage if t <= heute.isoformat()})


def abgleich(ldap, mp, tage):
    """echter kisync-Lauf je vergangenem Tag: Keys der Azubis und Lehrkräfte, Tagebuch der Abrechnung"""
    class LiteLLM(conftest.FakeLiteLLM):
        def post(self, pfad, daten):
            if pfad == "/key/generate":
                self.aufrufe.append((pfad, daten))
                return {"key": "sk-demo-" + hashlib.sha256(daten["key_alias"].encode()).hexdigest()[:24]}
            return super().post(pfad, daten)
    api = LiteLLM()
    mp.setattr(kisync, "LiteLLM", lambda master, probe: api)
    mp.setattr(kigw, "ldap_dienst", lambda S, name: ldap)
    mp.setattr(kigw, "ausgaben_seit", lambda *a, **k: 0.0)
    mp.setattr(kisync, "log", lambda *a, **k: None)
    for t in tage:
        mp.setattr(verzeichnis, "jetzt", lambda t=t: dt.datetime.fromisoformat(t + "T07:30"))
        kisync.main(["--heute", t])


def buchungen_erfinden(heute):
    """LiteLLM-Buchungen passend zum Tagebuch: [(team_id, gruppe, pseudonym, datum, anfragen, tokens, kosten)]"""
    zufall, zeilen = random.Random(10), []          # noqa: S311  (feste Beispielzahlen, nichts Geheimes)
    keys = json.load(open(kigw.AZUBIS)).get("keys", {})
    immer = {keys[s]["alias"] for s in ("abecker",) if s in keys}     # die Azubi-Rolle der Demo nutzt ihren Key
    monate = {heute.replace(day=1), (heute.replace(day=1) - dt.timedelta(days=1)).replace(day=1)}
    for monat in sorted(monate):
        for tag, b in sorted(kigw.lade_tagebuch(monat).items()):
            for alias, (_klasse, _kennung, budget) in sorted(b.get("a", {}).items()):
                if zufall.random() < 0.15 and alias not in immer:
                    continue                      # nicht jeder nutzt seinen Key
                kosten = round(min(budget, zufall.uniform(0.04, 0.55)), 4)
                anfragen = zufall.randint(4, 40)
                zeilen.append(("", "", alias, dt.date.fromisoformat(tag), anfragen, anfragen * zufall.randint(700, 2200),
                               kosten))
    lk = json.load(open(kigw.LEHRKRAEFTE)) if os.path.exists(kigw.LEHRKRAEFTE) else {}
    for a in lk.get("keys", {}).values():
        zeilen.append((lk.get("team_id") or "", kisync.ROLLE_PROJEKT_TEAM, a["alias"], heute.replace(day=1), 31, 52000, 1.84))
    return zeilen


def umgebung(arbeit, mp, heute):
    ldap = conftest.FakeLDAP()
    conftest.umgebung_anlegen(arbeit, mp)
    tage = beispieldaten(ldap, heute)
    abgleich(ldap, mp, tage)

    import web
    zeilen = buchungen_erfinden(heute)
    mp.setattr(kigw, "buchungen", lambda dienst, von, bis: [z for z in zeilen if von <= z[3] < bis])
    web.app.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)
    mp.setattr(web, "LOGFILE", os.path.join(arbeit, "web.log"))
    mp.setattr(web, "ldap", lambda: ldap)
    mp.setattr(kigw, "ldap_verbindung", lambda L, user, pw, fingerprint=None: ldap)
    mp.setattr(web, "gateway_ips", lambda: ["192.0.2.10"])
    mp.setattr(web, "litellm_version", lambda: "bereit")
    mp.setattr(web, "neueste_version", lambda: None)
    verbrauch = {z[2]: z[6] for z in zeilen if z[3] == heute}
    montag = heute - dt.timedelta(days=heute.weekday())
    d = web.lade_json(kigw.DECKEL)                # Schul-Deckel passend zu den erfundenen Buchungen
    d.update(tag=round(sum(verbrauch.values()), 2),
             woche=round(sum(z[6] for z in zeilen if montag <= z[3] <= heute and z[1] != kisync.ROLLE_PROJEKT_TEAM), 2))
    kigw.json_schreiben(kigw.DECKEL, d)

    class Antwort:
        def __init__(self, daten):
            self.daten = daten

        def json(self):
            return self.daten

    def litellm(methode, pfad, **kw):
        if pfad == "/key/info":
            token = kigw.key_token((kw.get("params") or {}).get("key", ""))
            for datei in (kigw.AZUBIS, kigw.LEHRKRAEFTE):
                for a in (web.lade_json(datei).get("keys") or {}).values():
                    if a.get("token") in (token, (kw.get("params") or {}).get("key")):
                        spend = verbrauch.get(a["alias"], 1.84 if datei == kigw.LEHRKRAEFTE else 0.0)
                        return Antwort({"info": {"spend": spend, "max_budget": a.get("max_budget")}})
        return Antwort({})
    mp.setattr(web, "litellm", litellm)

    os.makedirs(kigw.SSHDIR, exist_ok=True)
    with open(os.path.join(kigw.SSHDIR, "ssh_host_ed25519_key.pub"), "w") as f:
        f.write("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBeispielSchluesselNurFuerDieDemo0000000 root@gateway\n")
    jetzt = dt.datetime.now()
    kigw.json_schreiben(kigw.STATUS, {"zeit": f"{jetzt:%d.%m.%Y %H:%M:%S}", "ips": ["192.0.2.10"], "dienste": {
        n: "running (Up 3 days)" for n in ("web", "kisync", "steuerung", "abholung", "litellm", "postgres", "caddy")}})
    kigw.json_schreiben(kigw.LETZTER_LAUF, {"zeit": f"{jetzt:%d.%m.%Y %H:%M:%S}", "ergebnis": "ok"})
    for n, alter in ((f"ki-gateway-sicherung-{heute - dt.timedelta(days=d):%Y-%m-%d}-0300-v{kigw.version()}.tar.gz", d)
                     for d in (0, 1, 2)):
        p = os.path.join(kigw.BACKUPS, n)
        with open(p, "wb") as f:
            f.write(b"\0" * 2_400_000)
        stempel = (jetzt - dt.timedelta(days=alter)).replace(hour=3, minute=0).timestamp()
        os.utime(p, (stempel, stempel))
    return web


# ---------------------------------------------------------------- Seiten abrufen und verlinken
def datei(pfad):
    """/freigabe/f-1?monat=2026-12 -> freigabe-f-1_monat-2026-12.html"""
    teil = urllib.parse.urlsplit(pfad)
    name = teil.path.strip("/").replace("/", "-") or "start"
    if teil.query:
        name += "_" + re.sub(r"[^0-9A-Za-z-]+", "-", urllib.parse.unquote(teil.query)).strip("-")
    return name + ".html"


def download(pfad):
    return pfad.startswith(DOWNLOADS) or pfad.endswith(".csv")


def rolle_abrufen(web, user, start):
    """Alle Seiten, die eine Rolle von ihrer Startseite aus erreicht: {pfad: html}, {pfad: ziel nach Weiterleitung}"""
    client = web.app.test_client()
    client.get("/health")
    with client.session_transaction() as s:
        csrf = s["csrf"]
    r = client.post("/login", data={"csrf": csrf, "user": user, "pw": "demo"})
    if r.status_code != 302:
        raise RuntimeError(f"Anmeldung {user}: {r.status_code}")
    seiten, weiter, offen, tiefe = {}, {}, [start], {start: 0}
    while offen and len(seiten) < MAX_SEITEN:
        pfad = offen.pop(0)
        r = client.get(pfad)
        if r.status_code in (301, 302, 303):
            ziel = urllib.parse.urlsplit(r.location)
            ziel = ziel.path + (f"?{ziel.query}" if ziel.query else "")
            weiter[pfad] = ziel
            if ziel not in tiefe and not download(ziel):
                tiefe[ziel] = tiefe[pfad]
                offen.append(ziel)
            continue
        if r.status_code != 200:
            raise RuntimeError(f"{user} {pfad}: {r.status_code}")
        seiten[pfad] = r.text
        for link in re.findall(r'href="(/[^"#]*)', r.text):
            link = link.replace("&amp;", "&")
            if link not in tiefe and not download(link) and tiefe[pfad] < (1 if "?" in link else 3):
                tiefe[link] = tiefe[pfad] + 1
                offen.append(link)
    return seiten, weiter


def verlinken(text, seiten, weiter, zurueck="../index.html"):
    def ersetzen(m):
        attr, pfad, anker = m.group(1), m.group(2).replace("&amp;", "&"), m.group(3) or ""
        while pfad in weiter:
            pfad = weiter[pfad]
        if pfad == "/logout":
            return f'{attr}="{zurueck}"'
        if pfad in seiten:
            return f'{attr}="{datei(pfad)}{anker}"'
        return f'{attr}="#demo"' if attr == "href" else f'{attr}="{datei(pfad)}"'
    text = re.sub(r'(href|action|formaction)="(/[^"#]*)(#[^"]*)?"', ersetzen, text)
    text = re.sub(r"<head>", '<head><meta name="robots" content="noindex">', text, count=1)
    return re.sub(r"<body>", "<body>" + BAND.format(zurueck=zurueck), text, count=1)


def einstieg(web):
    """Startseite der Demo im Aussehen der Anmeldeseite: drei Knöpfe statt Benutzer und Passwort"""
    text = web.app.test_client().get("/login").text
    knoepfe = "\n".join(
        f'<p><a class="knopf" href="{rolle}/{datei(start)}">{titel}</a> <span class="hinweis">{text}</span></p>'
        for (rolle, titel, _user, text), start in zip(ROLLEN, STARTSEITEN.values(), strict=True))
    inhalt = (f'<div class="karte"><h1>KI-Gateway ausprobieren</h1>\n<p>Diese Demo zeigt die Oberfläche des KI-Gateways '
              f'mit erfundenen Beispieldaten. Wählen Sie eine Rolle:</p>\n{knoepfe}\n<p class="hinweis">Im Betrieb meldet man '
              f'sich mit dem Konto aus linuxmuster an; die Rolle ergibt sich daraus. Mehr dazu auf '
              f'<a href="https://github.com/ahe-wara/ki-gateway">GitHub</a>.</p></div>')
    text = re.sub(r"<main>.*</main>", lambda m: f"<main>{inhalt}</main>", text, count=1, flags=re.S)
    text = re.sub(r"<head>", '<head><meta name="robots" content="noindex">', text, count=1)
    return re.sub(r"<body>", '<body><div class="demo-band" style="background:#0A7584;color:#fff;text-align:center;'
                  'padding:.45rem 1rem;font-size:.92rem">Demo mit Beispieldaten</div>', text, count=1)


STARTSEITEN = {"lehrkraft": "/", "azubi": "/zugang", "admin": "/abrechnung"}


def bauen(ziel, arbeit, mp, heute=None):
    """Demo nach ziel schreiben; gibt {rolle: [pfade]} zurück."""
    heute = heute or dt.date.today()
    web = umgebung(pathlib.Path(arbeit), mp, heute)
    os.makedirs(ziel, exist_ok=True)
    erg = {}
    for rolle, _titel, user, _text in ROLLEN:
        seiten, weiter = rolle_abrufen(web, user, STARTSEITEN[rolle])
        os.makedirs(os.path.join(ziel, rolle), exist_ok=True)
        for pfad, text in seiten.items():
            with open(os.path.join(ziel, rolle, datei(pfad)), "w", encoding="utf-8") as f:
                f.write(verlinken(text, seiten, weiter))
        erg[rolle] = sorted(seiten)
    with open(os.path.join(ziel, "index.html"), "w", encoding="utf-8") as f:
        f.write(einstieg(web))
    return erg


def main(argv):
    if len(argv) != 1:
        sys.exit("Aufruf: bauen.py <zielordner>")
    os.environ["TZ"] = "Europe/Berlin"            # wie auf dem Gateway
    time.tzset()
    import pytest
    mp, arbeit = pytest.MonkeyPatch(), tempfile.mkdtemp(prefix="kigw-demo-")
    try:
        erg = bauen(argv[0], arbeit, mp)
    finally:
        mp.undo()
        shutil.rmtree(arbeit, ignore_errors=True)
    for rolle, pfade in erg.items():
        print(f"{rolle}: {len(pfade)} Seiten")
    print("fertig:", os.path.join(argv[0], "index.html"))


if __name__ == "__main__":
    main(sys.argv[1:])
