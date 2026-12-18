#!/usr/bin/env python3
"""kisync - linuxmuster-Projekte mit LiteLLM-Keys abgleichen. Läuft als Benutzer kisync.

Läuft als eigener Container (--schleife): jede Minute und sofort nach Änderungen an web.json/settings.json.
Alle Einstellungen kommen aus /var/lib/ki-gateway/settings.json (Web-Oberfläche „Einstellungen“).

Je Projekt (Präfix p_ki_ aus den Einstellungen, Terminliste oder Kalender der Seite „KI-Zugang“):
  - Mitglieder (Azubis direkt oder über Klassen) per LDAPS lesen,
  - neue Mitglieder: Key mit Tagesbudget (Alias = Pseudonym), ausgetretene: Key sperren,
  - Gruppe nur an Freigabetagen freigeben, Schul-Deckel prüfen,
  - Zugangsdateien zum Abholen durch den Schulserver bereitlegen.
Dazu je aktiver Lehrkraft ein Key mit Monatsbudget und Monatsdeckel.

Aufruf von Hand (als root):  ki-gateway kisync [--heute JJJJ-MM-TT] [--probelauf]
"""
import argparse
import csv
import datetime as dt
import fcntl
import hashlib
import io
import json
import os
import re
import secrets
import sys

import requests
from ldap3.utils.conv import escape_filter_chars

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kigw  # noqa: E402

DIENST = "kisync"
ROLLE_PROJEKT_TEAM = "Lehrkräfte"


def eur(x):
    return f"{x:.2f}".replace(".", ",")


def log(msg):
    print(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


def laufzeit_tage(projekt, standard_tage, max_tage):
    """Laufzeit aus dem Projektnamen: p_ki_hausmesse-3 = 3 Tage (höchstens max_tage), sonst standard_tage."""
    m = re.search(r"-(\d{1,3})$", projekt)
    return max(1, min(int(m.group(1)), max_tage)) if m else standard_tage


def datum(text):
    text = text.strip()
    if "." in text:                      # 12.01.2027
        d, m, y = text.split(".")
        return dt.date(int(y), int(m), int(d))
    return dt.date.fromisoformat(text)   # 2027-01-12


def tage_zwischen(von, bis):
    while von <= bis:
        yield von
        von += dt.timedelta(days=1)


def termine_aus_csv(pfad):
    """KI-Termine.csv: Projekt;Von;Bis;Lehrkraft;Bemerkung (Bis leer = nur ein Tag)."""
    if not os.path.exists(pfad):
        return {}
    raw = open(pfad, "rb").read()
    text = ""
    for enc in ("utf-8-sig", "cp1252"):  # Excel speichert je nach Version unterschiedlich
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    erg = {}
    for nr, zeile in enumerate(csv.reader(io.StringIO(text), delimiter=";"), start=1):
        if not zeile or not zeile[0].strip() or zeile[0].strip().lower() == "projekt":
            continue
        try:
            von = datum(zeile[1])
            bis = datum(zeile[2]) if len(zeile) > 2 and zeile[2].strip() else von
        except (ValueError, IndexError):
            log(f"  KI-Termine.csv Zeile {nr}: Datum nicht lesbar - übersprungen")
            continue
        if (bis - von).days > 366:
            continue
        erg.setdefault(zeile[0].strip(), set()).update(tage_zwischen(von, bis))
    return erg


class LiteLLM:
    def __init__(self, master_key, probelauf):
        self.h = {"Authorization": f"Bearer {master_key}"}
        self.probelauf = probelauf

    def post(self, path, data):
        if self.probelauf:
            log(f"  [Probelauf] POST {path}")
            return {}
        r = requests.post(kigw.LITELLM_URL + path, json=data, headers=self.h, timeout=30)
        r.raise_for_status()
        return r.json()


def pseudonym(salt, projekt, sam):
    return f"{projekt}-{hashlib.sha256((salt + sam).encode()).hexdigest()[:8]}"


def schreibe(pfad, inhalt):
    """Datei nur schreiben, wenn sich der Inhalt ändert. Der Ordner hat setgid abholen,
    die Datei ist damit für die Abholung lesbar (640)."""
    if os.path.exists(pfad) and open(pfad).read() == inhalt:
        return
    tmp = pfad + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640), "w") as f:
        f.write(inhalt)
    os.chmod(tmp, 0o640)
    os.replace(tmp, pfad)


def ordner(pfad):
    os.makedirs(pfad, mode=0o2750, exist_ok=True)
    return pfad


def key_abgleichen(api, a, soll, rolle):
    """Budget, Modelle und Anfragen/Minute eines bestehenden Keys an die Einstellungen anpassen."""
    diff = {k: v for k, v in soll.items() if a.get(k) != v}
    if diff:
        api.post("/key/update", {"key": a["token"], **diff})
        a.update(diff)
        log(f"  {a['alias']}: {', '.join(diff)} angepasst ({rolle})")


def neuer_eintrag(alias, key, soll, home):
    a = {"alias": alias, "token": kigw.key_token(key), "maske": kigw.key_maske(key), "gesperrt": False, **soll}
    if home:
        a["key"] = key                            # nur für die Datei im Home-Laufwerk
    return a


def web_key_uebernehmen(api, a, neu, wer):
    """Im Web neu erzeugten Key übernehmen (die Web-Oberfläche hat den alten schon gesperrt)."""
    if neu and neu.get("token") and neu["token"] != a.get("token"):
        a.update(token=neu["token"], maske=neu.get("maske", ""))
        a.pop("key", None)
        log(f"  {a['alias']}: Key im Web neu erzeugt ({wer})")
        if a["gesperrt"]:
            api.post("/key/block", {"key": a["token"]})


def ohne_klartext(api_url):
    return f"(im Gateway abholen: {api_url[:-3]} → „Mein KI-Zugang“)"


def zugangstext(projekt, S, api_url, key, termine, heute):
    A = S["azubis"]
    kommend = sorted(t for t in termine if t >= heute)[:10]
    wann = ", ".join(t.strftime("%d.%m.%Y") for t in kommend) or "keine weiteren Termine"
    modelle = modelle_fuer(S, "azubis")
    return (
        f"Dein KI-Zugang für das Projekt {projekt}\n"
        f"=====================================\n\n"
        f"API-Adresse (OpenAI-kompatibel): {api_url}\n"
        f"Modell:                          {modelle[0] if modelle else '-'}\n"
        f"Weitere Modelle:                 {', '.join(modelle[1:]) or '-'}\n"
        f"Key:                             {key}\n\n"
        f"Der Key funktioniert nur an Projekttagen: {wann}\n"
        f"Tagesbudget: {eur(A['tagesbudget'])} Euro, höchstens {A['rpm']} Anfragen pro Minute.\n\n"
        f"Den Key nicht weitergeben und nicht in Code-Repositories hochladen.\n"
    )


def modelle_fuer(S, gruppe):
    """Modelle für Keys: zuerst der Alias schul-modell (zeigt auf das Standardmodell), dann die Auswahl."""
    return kigw.modellnamen(S, gruppe)


def lehrkraefte_abgleichen(S, conn, api, salt, api_url, probelauf, jetzt):
    """Jede aktive Lehrkraft bekommt einen eigenen Key (alle Tage, Monatsbudget). Alle Lehrkräfte-Keys
    liegen in der LiteLLM-Gruppe „Lehrkräfte“; erreicht sie den Monatsdeckel, wird sie bis zum Monatsersten
    gesperrt. Die Schul-Deckel für Azubis zählen sie nicht mit."""
    lk = S["lehrkraefte"]
    basedn = S["ldap"]["basedn"]
    st = json.load(open(kigw.LEHRKRAEFTE)) if os.path.exists(kigw.LEHRKRAEFTE) else {}
    st.setdefault("team_id", None)
    st.setdefault("gesperrt", None)
    st.setdefault("keys", {})
    modelle = modelle_fuer(S, "lehrkraefte")
    budget = float(lk["monatsbudget"])
    rpm = int(lk["rpm"])

    aktiv = set()
    if lk.get("aktiv"):
        filt = "(&(objectClass=user)(sophomorixRole=teacher)"
        gruppe = (lk.get("nur_gruppe") or "").strip()
        if gruppe:
            conn.search(basedn, f"(&(objectClass=group)(cn={escape_filter_chars(gruppe)}))", attributes=["cn"])
            filt += (f"(memberOf:1.2.840.113556.1.4.1941:={escape_filter_chars(conn.entries[0].entry_dn)})"
                     if conn.entries else "(cn=gibt-es-nicht)")
        conn.search(basedn, filt + ")", attributes=["sAMAccountName", "sophomorixStatus"])
        # sophomorixStatus: D/L/F/R/K = deaktiviert, gesperrt, eingefroren, zum Löschen vorgemerkt
        aktiv = {str(e.sAMAccountName) for e in conn.entries
                 if str(e.sophomorixStatus) not in ("D", "L", "F", "R", "K")}
    log(f"Lehrkräfte: {len(aktiv)} mit KI-Zugang")

    if not st["team_id"] and aktiv:
        res = api.post("/team/new", {"team_alias": ROLLE_PROJEKT_TEAM, "models": modelle})
        st["team_id"] = res.get("team_id")
        st["modelle"] = modelle
        log(f"  Gruppe Lehrkräfte angelegt: {st['team_id']}")
    if st["team_id"] and st.get("modelle") != modelle:
        api.post("/team/update", {"team_id": st["team_id"], "models": modelle})
        st["modelle"] = modelle

    soll = {"max_budget": budget, "models": modelle, "rpm_limit": rpm}
    home = S["verteilung"]["home"]
    neue = (json.load(open(kigw.WEBDATA)) if os.path.exists(kigw.WEBDATA) else {}).get("neue_keys", {})
    for sam, a in st["keys"].items():
        kigw.key_eintrag(a, home)
        web_key_uebernehmen(api, a, neue.get("lehrkraefte", {}).get(sam), "Lehrkraft")
    for sam in sorted(aktiv):
        a = st["keys"].get(sam)
        if a is None:
            alias = pseudonym(salt, "lehrkraefte", sam)
            res = api.post("/key/generate", {"key_alias": alias, "team_id": st["team_id"], "budget_duration": "1mo",
                                             "metadata": {"rolle": "lehrkraft"}, **soll})
            if res.get("key"):
                st["keys"][sam] = neuer_eintrag(alias, res["key"], soll, home)
            log(f"  neuer Lehrkräfte-Key {alias}")
            continue
        if a["gesperrt"]:
            api.post("/key/unblock", {"key": a["token"]})
            a["gesperrt"] = False
            log(f"  {a['alias']} wieder aktiv - Key freigegeben")
        key_abgleichen(api, a, soll, "Lehrkraft")
    for sam, a in st["keys"].items():
        if sam not in aktiv and not a["gesperrt"]:
            api.post("/key/block", {"key": a["token"]})
            a["gesperrt"] = True
            log(f"  {a['alias']} keine aktive Lehrkraft mehr - Key gesperrt")

    monat_beginn = jetzt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    deckel = {"monat_max": float(lk.get("deckel_monat") or 0), "monat": 0.0, "gesperrt": ""}
    if st["team_id"]:
        try:
            deckel["monat"] = kigw.ausgaben_seit(DIENST, monat_beginn, nur_team=st["team_id"])
        except Exception as e:  # noqa: BLE001
            log(f"Lehrkräfte-Deckel: Kosten nicht lesbar ({e})")
    if deckel["monat_max"] and deckel["monat"] >= deckel["monat_max"]:
        deckel["gesperrt"] = (f"Monatsdeckel Lehrkräfte erreicht ({eur(deckel['monat'])} von "
                              f"{eur(deckel['monat_max'])} €) - bis zum Monatsersten gesperrt")
    log(f"Lehrkräfte-Deckel: Monat {deckel['monat']:.2f}/{deckel['monat_max']:.2f} €"
        + (f" - {deckel['gesperrt']}" if deckel["gesperrt"] else ""))
    soll_gesperrt = bool(deckel["gesperrt"])
    if st["team_id"] and st["gesperrt"] != soll_gesperrt:
        api.post("/team/block" if soll_gesperrt else "/team/unblock", {"team_id": st["team_id"]})
        st["gesperrt"] = soll_gesperrt
        log(f"  Gruppe Lehrkräfte {'GESPERRT' if soll_gesperrt else 'FREIGEGEBEN'}")
    st["deckel"] = deckel

    if probelauf:
        return
    pdir = ordner(os.path.join(kigw.KEYDIR, "lehrkraefte"))
    soll_dateien = set()
    for sam, a in st["keys"].items():
        if not a["gesperrt"] and home:
            schreibe(os.path.join(pdir, f"{sam}.txt"), (
                f"Ihr persönlicher KI-Zugang (Lehrkräfte)\n"
                f"========================================\n\n"
                f"API-Adresse (OpenAI-kompatibel): {api_url}\n"
                f"Modelle:                         {', '.join(modelle) or '-'}\n"
                f"Key:                             {a.get('key') or ohne_klartext(api_url)}\n\n"
                f"Gilt an allen Tagen. Monatsbudget: {eur(budget)} Euro, höchstens {rpm} Anfragen pro Minute.\n"
                f"Abgerechnet wird über das Schulkonto; der Anbieter sieht keinen Namen.\n\n"
                f"Den Key nicht weitergeben und nicht in Code-Repositories hochladen.\n"))
            soll_dateien.add(f"{sam}.txt")
    for f in os.listdir(pdir):
        if f.endswith(".txt") and f not in soll_dateien:
            os.remove(os.path.join(pdir, f))
    kigw.json_schreiben(kigw.LEHRKRAEFTE, st, 0o640)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--heute", help="Datum für Tests, JJJJ-MM-TT")
    ap.add_argument("--probelauf", action="store_true", help="nichts ändern, nur anzeigen")
    args = ap.parse_args(argv)
    heute = datum(args.heute) if args.heute else dt.date.today()

    # nie zwei Läufe gleichzeitig (Timer, Path-Unit, Handaufruf)
    lock = open(os.path.join(os.environ.get("RUNTIME_DIRECTORY", "/run/kisync"), "lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("kisync läuft bereits - dieser Aufruf wird übersprungen")
        return

    S = kigw.lade_settings()
    if not S["einrichtung_fertig"]:
        log("Einrichtung im Web noch nicht abgeschlossen - nichts zu tun")
        return
    master = kigw.geheimnis("master-key", DIENST)
    api = LiteLLM(master, args.probelauf)
    host = S["https"]["hostname"] or S["verteilung"]["adresse"]
    api_url = f"https://{host}/v1"
    A = S["azubis"]
    praefix, max_tage, standard_tage = A["praefix"].strip(), int(A["max_tage"]), int(A["standard_tage"])
    modelle = modelle_fuer(S, "azubis")

    if not os.path.exists(kigw.SALTFILE):
        with open(os.open(kigw.SALTFILE, os.O_WRONLY | os.O_CREAT, 0o600), "w") as f:
            f.write(secrets.token_hex(16))
    salt = open(kigw.SALTFILE).read().strip()
    state = json.load(open(kigw.STATE)) if os.path.exists(kigw.STATE) else {}

    conn = kigw.ldap_dienst(S, DIENST)
    basedn = S["ldap"]["basedn"]
    conn.search(basedn, "(&(objectClass=group)(sophomorixType=project))",
                attributes=["cn", "sophomorixCreationDate", "sophomorixAdmins"])
    ldap_projekte = {}
    for e in conn.entries:
        wert = e.sophomorixCreationDate.value      # ldap3 liefert datetime oder Text "20261217195302.0Z"
        if isinstance(wert, dt.datetime):
            angelegt = wert.astimezone().date()
        else:
            t = str(wert or "")[:8]
            angelegt = dt.date(int(t[:4]), int(t[4:6]), int(t[6:8])) if t.isdigit() else None
        ldap_projekte[str(e.cn)] = {"dn": e.entry_dn, "angelegt": angelegt,
                                    "admins": [str(a) for a in e.sophomorixAdmins.values]}
    namen = {}

    def klarname(sam):
        if sam not in namen:
            conn.search(basedn, f"(&(objectClass=user)(sAMAccountName={escape_filter_chars(sam)}))",
                        attributes=["givenName", "sn"])
            namen[sam] = f"{conn.entries[0].givenName} {conn.entries[0].sn}" if conn.entries else sam
        return namen[sam]

    # Schul-Deckel: Kosten aller Azubi-Keys heute und in dieser Woche (ab Montag 0 Uhr)
    D = S["deckel"]
    jetzt = dt.datetime.now().astimezone()
    tag_beginn = jetzt.replace(hour=0, minute=0, second=0, microsecond=0)
    woche_beginn = tag_beginn - dt.timedelta(days=tag_beginn.weekday())
    deckel = {"zeit": jetzt.isoformat(timespec="seconds"), "tag_max": float(D["tag"] or 0),
              "woche_max": float(D["woche"] or 0), "tag": 0.0, "woche": 0.0, "gesperrt": ""}
    lk_team = json.load(open(kigw.LEHRKRAEFTE)).get("team_id") if os.path.exists(kigw.LEHRKRAEFTE) else None
    try:
        deckel["woche"] = kigw.ausgaben_seit(DIENST, woche_beginn, ohne_team=lk_team)
        deckel["tag"] = kigw.ausgaben_seit(DIENST, tag_beginn, ohne_team=lk_team)
    except Exception as e:  # noqa: BLE001
        log(f"Deckel: Kosten nicht lesbar ({e}) - Deckel wird in diesem Lauf nicht geprüft")
    if deckel["woche_max"] and deckel["woche"] >= deckel["woche_max"]:
        deckel["gesperrt"] = (f"Wochendeckel der Schule erreicht ({eur(deckel['woche'])} von "
                              f"{eur(deckel['woche_max'])} €) - bis Montag gesperrt")
    elif deckel["tag_max"] and deckel["tag"] >= deckel["tag_max"]:
        deckel["gesperrt"] = (f"Tagesdeckel der Schule erreicht ({eur(deckel['tag'])} von "
                              f"{eur(deckel['tag_max'])} €) - bis morgen gesperrt")
    log(f"Schul-Deckel: heute {deckel['tag']:.2f}/{deckel['tag_max']:.2f} €, "
        f"Woche {deckel['woche']:.2f}/{deckel['woche_max']:.2f} €"
        + (f" - {deckel['gesperrt']}" if deckel["gesperrt"] else ""))

    csv_termine = termine_aus_csv(os.path.join(kigw.TERMINEDIR, "KI-Termine.csv"))
    web = json.load(open(kigw.WEBDATA)) if os.path.exists(kigw.WEBDATA) else {}
    web_termine = {n: {dt.date.fromisoformat(t) for t in ts} for n, ts in web.get("termine", {}).items()}
    erhoehungen = web.get("erhoehungen", {})
    projekte = set(csv_termine) | set(web_termine) | set(state)
    projekte |= {n for n in ldap_projekte if praefix and n.startswith(praefix)}
    projekte = {n for n in projekte if kigw.NAME_RE.match(n)}     # Name wird Ordnername
    tagesbudget, rpm = float(A["tagesbudget"]), int(A["rpm"])

    home = S["verteilung"]["home"]
    neue = web.get("neue_keys", {})
    for projekt in sorted(projekte):
        st = state.setdefault(projekt, {"team_id": None, "team_gesperrt": None, "azubis": {}})
        for sam, a in st["azubis"].items():
            kigw.key_eintrag(a, home)
            web_key_uebernehmen(api, a, neue.get(projekt, {}).get(sam), projekt)
        lp = ldap_projekte.get(projekt)

        # Freigabe: Terminliste (CSV) und Kalender der Seite „KI-Zugang“.
        # Hat ein p_ki_-Projekt nirgends Tage: Laufzeit ab Anlage (Name, sonst standard_tage).
        termine = csv_termine.get(projekt, set()) | web_termine.get(projekt, set())
        explizit = projekt in csv_termine or projekt in web_termine
        grund = "Termin"
        if lp and lp["angelegt"] and not explizit and praefix and projekt.startswith(praefix):
            n = laufzeit_tage(projekt, standard_tage, max_tage)
            ende = lp["angelegt"] + dt.timedelta(days=n - 1)
            termine = set(tage_zwischen(lp["angelegt"], ende))
            grund = f"automatisch {n} Tag(e), bis {ende:%d.%m.%Y}"
        aktiv = heute in termine
        if lp is None:
            aktiv, grund = False, "Projekt in linuxmuster gelöscht oder nicht vorhanden"
        elif not aktiv:
            grund = "heute kein Termin"
        elif deckel["gesperrt"]:
            aktiv, grund = False, deckel["gesperrt"]
        log(f"Projekt {projekt}: {'AKTIV' if aktiv else 'inaktiv'} am {heute} ({grund})")
        st["heute"] = {"datum": heute.isoformat(), "aktiv": aktiv, "grund": grund}     # für „Mein KI-Zugang“
        st["tage"] = [t.isoformat() for t in sorted(t for t in termine if t >= heute)[:10]]

        mitglieder = {}
        if lp:
            conn.search(basedn, "(&(objectClass=user)(sophomorixRole=student)"
                        f"(memberOf:1.2.840.113556.1.4.1941:={escape_filter_chars(lp['dn'])}))",
                        attributes=["sAMAccountName", "sophomorixAdminClass"])
            for e in conn.entries:
                mitglieder[str(e.sAMAccountName)] = str(e.sophomorixAdminClass)
            log(f"  {len(mitglieder)} Azubis im Projekt (direkt oder über Klassen)")
            info = st.setdefault("info", {})       # für die Abrechnung, bleibt nach dem Löschen erhalten
            info["lehrkraefte"] = [klarname(a) for a in lp["admins"]]
            info["klassen"] = sorted(set(info.get("klassen", [])) | {k for k in mitglieder.values() if k})
            if lp["angelegt"]:
                info["angelegt"] = lp["angelegt"].isoformat()

        if not st["team_id"] and not mitglieder:
            continue
        if not st["team_id"]:
            res = api.post("/team/new", {"team_alias": projekt, "models": modelle})
            st["team_id"] = res.get("team_id")
            st["modelle"] = modelle
            log(f"  Team angelegt: {st['team_id']}")
        if st["team_id"] and st.get("modelle") != modelle:
            api.post("/team/update", {"team_id": st["team_id"], "models": modelle})
            st["modelle"] = modelle

        for sam, klasse in sorted(mitglieder.items()):
            a = st["azubis"].get(sam)
            if a is None:
                alias = pseudonym(salt, projekt, sam)
                soll = {"max_budget": tagesbudget, "models": modelle, "rpm_limit": rpm}
                res = api.post("/key/generate", {"key_alias": alias, "team_id": st["team_id"],
                                                 "budget_duration": "1d",
                                                 "metadata": {"projekt": projekt, "klasse": klasse}, **soll})
                if res.get("key"):
                    st["azubis"][sam] = neuer_eintrag(alias, res["key"], soll, home)
                log(f"  neuer Key {alias} (Klasse {klasse})")
            elif a["gesperrt"]:
                api.post("/key/unblock", {"key": a["token"]})
                a["gesperrt"] = False
                log(f"  {a['alias']} wieder in der Gruppe - Key freigegeben")

        for sam, a in st["azubis"].items():
            if sam not in mitglieder and not a["gesperrt"]:
                api.post("/key/block", {"key": a["token"]})
                a["gesperrt"] = True
                log(f"  {a['alias']} nicht mehr in der Gruppe - Key gesperrt")

        # Tagesbudget: Erhöhung durch die Lehrkraft gilt nur am Tag, an dem sie gemacht wurde
        for sam, a in st["azubis"].items():
            if a["gesperrt"]:
                continue
            e = erhoehungen.get(projekt, {}).get(sam)
            budget = float(e["budget"]) if e and e.get("datum") == heute.isoformat() else tagesbudget
            a.setdefault("max_budget", a.pop("budget", tagesbudget))
            key_abgleichen(api, a, {"max_budget": budget, "models": modelle, "rpm_limit": rpm}, projekt)

        soll_gesperrt = not aktiv
        if st["team_id"] and st["team_gesperrt"] != soll_gesperrt:
            api.post("/team/block" if soll_gesperrt else "/team/unblock", {"team_id": st["team_id"]})
            st["team_gesperrt"] = soll_gesperrt
            log(f"  Gruppe {'GESPERRT' if soll_gesperrt else 'FREIGEGEBEN'}")

        if not args.probelauf:
            pdir = ordner(os.path.join(kigw.KEYDIR, projekt))
            soll_dateien = set()
            for sam, a in st["azubis"].items():
                if not a["gesperrt"] and home:
                    schreibe(os.path.join(pdir, f"{sam}.txt"),
                             zugangstext(projekt, S, api_url, a.get("key") or ohne_klartext(api_url), termine, heute))
                    soll_dateien.add(f"{sam}.txt")
            for f in os.listdir(pdir):
                if f.endswith(".txt") and f not in soll_dateien:
                    os.remove(os.path.join(pdir, f))

    lehrkraefte_abgleichen(S, conn, api, salt, api_url, args.probelauf, jetzt)

    if not args.probelauf:
        kigw.json_schreiben(kigw.DECKEL, deckel, 0o640)
        kigw.json_schreiben(kigw.STATE, state, 0o640)


def ein_lauf(argv=None):
    """Ein Abgleich; Ergebnis für die Seite „System“ festhalten."""
    try:
        main(argv)
        ergebnis = "ok"
    except Exception as e:  # noqa: BLE001
        log(f"FEHLER: {e}")
        ergebnis = f"Fehler: {e}"[:300]
    try:
        kigw.json_schreiben(kigw.LETZTER_LAUF, {"zeit": f"{dt.datetime.now():%d.%m.%Y %H:%M:%S}", "ergebnis": ergebnis}, 0o640)
    except OSError:
        pass
    return ergebnis == "ok"


def schleife(takt=60, pruefen=3):
    """Dauerbetrieb im Container: jede Minute, sofort nach Änderungen im Web."""
    import time
    beobachtet = (kigw.SETTINGS, kigw.WEBDATA)
    stand = lambda: tuple(os.path.getmtime(p) if os.path.exists(p) else 0 for p in beobachtet)
    while True:
        vorher = stand()
        ein_lauf([])
        ende = time.time() + takt
        while time.time() < ende and stand() == vorher:
            time.sleep(pruefen)


if __name__ == "__main__":
    if "--schleife" in sys.argv:
        schleife()
    sys.exit(0 if ein_lauf() else 1)
