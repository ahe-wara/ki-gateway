#!/usr/bin/env python3
"""Test: Update über die Seite „System“ hochladen (wie der Browser) und auf das Ergebnis warten.
  python3 update-test.py CODE PAKET.tar.gz"""
import os, re, sys, time
import requests, urllib3
urllib3.disable_warnings()
B = os.environ.get("KIGW_URL", "https://10.0.0.6")
s = requests.Session(); s.verify = False
c = lambda h: re.search(r'name="csrf" value="([0-9a-f]+)"', h).group(1)
s.post(B + "/setup", data={"csrf": c(s.get(B + "/setup").text), "code": sys.argv[1]})
h = s.get(B + "/system").text
print("Version vorher:", re.search(r"<b>Version ([^<]+)</b>", h).group(1))
r = s.post(B + "/system/update", data={"csrf": c(h)}, files={"paket": open(sys.argv[2], "rb")})
print("Auftrag:", r.url)
for _ in range(120):
    time.sleep(5)
    try:
        h = s.get(r.url, timeout=10).text
    except requests.RequestException:
        continue
    if 'class="status aus">Fehler' in h or 'class="status an">fertig' in h:
        break
print(re.sub(r"<[^>]+>", "", re.search(r"<p><b>(.*?)</b></p>", h, re.S).group(1)))
print(re.sub(r"<[^>]+>", "", re.search(r'<pre class="log">(.*?)</pre>', h, re.S).group(1)))
h = s.get(B + "/system").text
print("Version nachher:", re.search(r"<b>Version ([^<]+)</b>", h).group(1))
print("Sicherungen:", re.findall(r"(ki-gateway-sicherung-[^<\"]+\.tar\.gz)</span>", h))
