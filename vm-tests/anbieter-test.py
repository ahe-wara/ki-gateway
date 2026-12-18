#!/usr/bin/env python3
"""Test 1.1.0: lokalen Ollama-Server als zweiten Anbieter eintragen, Modell mit 0-Euro-Preis freigeben,
als Ausweichmodell setzen, Testanfrage.  python3 anbieter-test.py CODE OLLAMA-URL MODELL"""
import os, re, sys
import requests, urllib3
urllib3.disable_warnings()
B = os.environ.get("KIGW_URL", "https://10.0.0.6"); U = B + "/einstellungen/modelle"
s = requests.Session(); s.verify = False
c = lambda h: re.search(r'name="csrf" value="([0-9a-f]+)"', h).group(1)
meld = lambda h: [re.sub(r"<[^>]+>", "", m) for m in re.findall(r'class="meldung[^"]*">(.*?)</', h, re.S)]
s.post(B + "/setup", data={"csrf": c(s.get(B + "/setup").text), "code": sys.argv[1]})
h = s.get(U).text
print("Seite:", "Anbieter und Modelle" in h, "| DeutschlandGPT migriert:", "DeutschlandGPT" in h and "meldet Euro" in h)
alt = {k: "1" for k in re.findall(r'<input type="checkbox" name="((?:az|lk)\|[^"]+)" value="1" checked', h)}
std = re.search(r'name="standard" value="([^"]+)" checked', h).group(1)
print("bisher freigegeben:", list(alt), "Standard:", std)
r = s.post(U, data={"csrf": c(h), "vorlage": "lokal", "aktion": "hinzufuegen"})
aid = re.search(r'name="anbieter" value="([a-z0-9]+)"', r.text).group(1); print(meld(r.text), "id", aid)
# Fehlerfall: Freigabe ohne Datenschutz-Haken
r = s.post(U, data={"csrf": c(r.text), "anbieter": aid, "name": "KI-Server Schule", "api_base": sys.argv[2],
                    "key": "", "von_hand": "", "aktion": "anbieter_speichern"})
print(meld(r.text))
d = {"csrf": c(r.text), "standard": std, "ausweich": f"{aid}/{sys.argv[3]}", f"lk|{aid}|{sys.argv[3]}": "1", **alt}
print("ohne Datenschutz:", meld(s.post(U, data=d).text))
r = s.post(U, data={"csrf": c(r.text), "anbieter": aid, "name": "KI-Server Schule", "api_base": sys.argv[2],
                    "key": "", "von_hand": "", "avv": "1", "aktion": "anbieter_speichern"})
print("ohne Preis:", meld(s.post(U, data=d).text))
d.update({f"pe|{aid}|{sys.argv[3]}": "0", f"pa|{aid}|{sys.argv[3]}": "0"})
print("speichern:", meld(s.post(U, data=d).text))
print("test:", meld(s.post(U, data={"csrf": c(s.get(U).text), "aktion": "test"}).text))
