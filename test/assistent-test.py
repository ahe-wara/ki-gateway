#!/usr/bin/env python3
"""Test: Einrichtungsassistent per HTTPS durchspielen, so wie ein Browser die Formulare abschickt.
Nur für die Test-VM. Der Schritt „Anbieter und Modelle“ bleibt offen (Key trägt der Mensch im Browser ein).

  python3 assistent-test.py CODE PASSWORTDATEI [GATEWAY-URL]  (Teststand: KIGW_URL, LMN_SERVER, KIGW_ADMIN)
"""
import os
import re
import sys

import requests
import urllib3

urllib3.disable_warnings()
code, pwdatei = sys.argv[1], sys.argv[2]
basis = sys.argv[3] if len(sys.argv) > 3 else os.environ.get("KIGW_URL", "https://10.0.0.6")
s = requests.Session()
s.verify = False


def csrf(html):
    return re.search(r'name="csrf" value="([0-9a-f]+)"', html).group(1)


def meldungen(html):
    return [re.sub(r"<[^>]+>", "", m) for m in re.findall(r'<div class="meldung[^"]*">(.*?)</div>', html, re.S)]


def post(pfad, daten, files=None):
    html = s.get(basis + pfad).text
    r = s.post(basis + pfad, data={"csrf": csrf(html), **daten}, files=files)
    print(f"POST {pfad} {daten.get('aktion', '')} -> {r.status_code} {r.url.replace(basis, '')}")
    for m in meldungen(r.text):
        print("   ", m.strip())
    return r


r = s.get(basis + "/setup")
print("Startseite:", r.url)
post("/setup", {"code": code})
r = post("/einstellungen/linuxmuster", {"server": os.environ.get("LMN_SERVER", "10.0.0.1"), "port": "636", "aktion": "zertifikat"})
fp = re.search(r'name="fingerprint" value="([0-9a-f]{64})"', r.text).group(1)
anzeige = re.search(r'class="fp">([0-9A-F:]+)<', r.text).group(1)
binddn = re.search(r'name="binddn" value="([^"]*)"', r.text).group(1)
basedn = re.search(r'name="basedn" value="([^"]*)"', r.text).group(1)
print("   Fingerabdruck:", anzeige, "| basedn:", basedn, "| binddn:", binddn)
pw = open(pwdatei).read().strip()
post("/einstellungen/linuxmuster", {"server": os.environ.get("LMN_SERVER", "10.0.0.1"), "port": "636", "fingerprint": fp, "bestaetigt": "1",
                                    "basedn": basedn, "binddn": binddn, "passwort": pw, "aktion": "speichern"})
post("/einstellungen/https", {"hostname": re.sub(r"^https?://", "", os.environ.get("KIGW_URL", "https://10.0.0.6")), "modus": "intern", "email": ""})
post("/einstellungen/budgets", {"praefix": "p_kineu_", "standard_tage": "1", "max_tage": "10", "tagesbudget": "0,50",
                                "rpm": "10", "schritt": "0,50", "max_tagesbudget": "4,00", "deckel_tag": "15,00",
                                "deckel_woche": "75,00", "lk_aktiv": "1", "lk_budget": "10,00", "lk_rpm": "20",
                                "lk_deckel": "100,00", "nur_gruppe": ""})
post("/einstellungen/rollen", {"admin_gruppe": "", "admin_benutzer": os.environ.get("KIGW_ADMIN", "tlehrer"), "abrechnung_gruppe": "",
                               "abrechnung_benutzer": "", "schulname": "Testschule", "logo": ""})
post("/einstellungen/verteilung", {"adresse": re.sub(r"^https?://", "", os.environ.get("KIGW_URL", "https://10.0.0.6")),
                                   "termine_csv": "/srv/samba/schools/default-school/share/teachers/KI-Termine.csv"})
r = s.get(basis + "/einstellungen/verteilung/skript")
open("/root/ki-gateway-server.sh", "w").write(r.text)
print("Server-Skript:", r.status_code, len(r.text), "Bytes -> /root/ki-gateway-server.sh")
