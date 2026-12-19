#!/usr/bin/env python3
"""kisync - Freigaben der Lehrkräfte in LiteLLM-Keys umsetzen. Läuft als Benutzer kisync.

Läuft als eigener Container (--schleife): jede Minute und sofort nach Änderungen an web.json/settings.json.
Alle Einstellungen kommen aus /var/lib/ki-gateway/web/settings.json (Web-Oberfläche „Einstellungen“).

Jeder Azubi hat einen Key (Alias = Pseudonym), der über alle Freigaben hinweg gleich bleibt:
  - Key nur an Tagen offen, an denen eine Freigabe für den Azubi gilt (pro Klasse und Tag gibt es genau eine),
  - Tagesbudget aus der Freigabe plus Erhöhungen von heute, Schul-Deckel sperrt alle auf einmal,
  - Tagebuch für die Abrechnung: wer hat für wen freigegeben und erhöht,
  - auf Wunsch Zugangsdateien zum Abholen durch den Schulserver bereitlegen.
Dazu je aktiver Lehrkraft ein Key mit Monatsbudget und Monatsdeckel.
Wer in welcher Klasse ist, steht in verzeichnis.json; linuxmuster wird nur nachts, stündlich (gesperrte Konten),
auf Knopfdruck und für neu gewählte Klassen gefragt (siehe verzeichnis.py).

Aufruf von Hand (als root):  ki-gateway kisync [--heute JJJJ-MM-TT] [--probelauf] [--abgleich]
"""
import argparse
import copy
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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kigw  # noqa: E402
import verzeichnis  # noqa: E402

DIENST = "kisync"
ROLLE_PROJEKT_TEAM = "Lehrkräfte"
ROLLE_AZUBI_TEAM = "Azubis"
VERGESSEN = 365                       # Tage ohne Freigabe, nach denen der Key eines Azubis gelöscht wird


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


def zugangstext(S, api_url, key, tage, tagesbudget):
    A = S["azubis"]
    wann = ", ".join(dt.date.fromisoformat(t).strftime("%d.%m.%Y") for t in tage[:10])
    modelle = modelle_fuer(S, "azubis")
    return (
        f"Dein KI-Zugang\n"
        f"=====================================\n\n"
        f"API-Adresse (OpenAI-kompatibel): {api_url}\n"
        f"Modell:                          {modelle[0] if modelle else '-'}\n"
        f"Weitere Modelle:                 {', '.join(modelle[1:]) or '-'}\n"
        f"Key:                             {key}\n\n"
        f"Der Key funktioniert nur an den freigegebenen Tagen: {wann}\n"
        f"Tagesbudget: {eur(tagesbudget)} Euro, höchstens {A['rpm']} Anfragen pro Minute.\n\n"
        f"Den Key nicht weitergeben und nicht in Code-Repositories hochladen.\n"
    )


def modelle_fuer(S, gruppe):
    """Modelle für Keys: zuerst der Alias schul-modell (zeigt auf das Standardmodell), dann die Auswahl."""
    return kigw.modellnamen(S, gruppe)


def azubis_abgleichen(S, V, web, alt, laufend, api, salt, api_url, probelauf, heute, deckel, state):
    """Ein Key je Azubi. Alle liegen in der LiteLLM-Gruppe „Azubis“, die der Schul-Deckel im Ganzen sperrt."""
    A, tag = S["azubis"], heute.isoformat()
    modelle, rpm, home = modelle_fuer(S, "azubis"), int(A["rpm"]), S["verteilung"]["home"]
    neue, erhoeht = web.get("neue_keys", {}).get("azubis", {}), web.get("erhoeht", {}).get(tag, {})
    st = json.load(open(kigw.AZUBIS)) if os.path.exists(kigw.AZUBIS) else {}
    for k, leer in (("team_id", None), ("gesperrt", None), ("keys", {})):
        st.setdefault(k, leer)
    zug = verzeichnis.zugaenge(V, web, laufend, heute, alt)
    aktiv = [sam for sam, t in zug.items() if tag in t]
    log(f"Azubis: {len(aktiv)} heute freigegeben, {len(zug)} mit kommenden Tagen, {len(st['keys'])} Keys")
    try:
        if zug and not st["team_id"]:
            st["team_id"] = api.post("/team/new", {"team_alias": ROLLE_AZUBI_TEAM, "models": modelle}).get("team_id")
            st["modelle"] = modelle
            log(f"  Gruppe Azubis angelegt: {st['team_id']}")
        if st["team_id"] and st.get("modelle") != modelle:
            api.post("/team/update", {"team_id": st["team_id"], "models": modelle})
            st["modelle"] = modelle
        if st["team_id"] and st["gesperrt"] != bool(deckel["gesperrt"]):
            api.post("/team/block" if deckel["gesperrt"] else "/team/unblock", {"team_id": st["team_id"]})
            st["gesperrt"] = bool(deckel["gesperrt"])
            log(f"  Gruppe Azubis {'GESPERRT' if st['gesperrt'] else 'FREIGEGEBEN'}")

        def budget(sam, i):
            return kigw.tagesbudget(laufend[i], A, erhoeht.get(sam, []) if tag in zug[sam] else [])

        for sam in sorted(set(zug) - set(st["keys"])):
            alias = pseudonym(salt, "azubi", sam)
            soll = {"max_budget": budget(sam, zug[sam][min(zug[sam])]), "models": modelle, "rpm_limit": rpm}
            res = api.post("/key/generate", {"key_alias": alias, "team_id": st["team_id"], "budget_duration": "1d",
                                             "metadata": {"rolle": "azubi"}, **soll})
            if res.get("key"):
                st["keys"][sam] = {**neuer_eintrag(alias, res["key"], soll, home), "zuletzt": tag}
            log(f"  neuer Key {alias}")

        for sam, a in sorted(st["keys"].items()):
            kigw.key_eintrag(a, home)
            web_key_uebernehmen(api, a, neue.get(sam), "Azubi")
            i = zug.get(sam, {}).get(tag)
            if i is None and not V.get("klassen_zeit"):
                continue                          # linuxmuster noch nie gelesen: niemanden aussperren
            if i:
                a["zuletzt"] = tag
                key_abgleichen(api, a, {"max_budget": budget(sam, i), "models": modelle, "rpm_limit": rpm}, "Azubi")
            if a["gesperrt"] != (i is None):
                api.post("/key/unblock" if i else "/key/block", {"key": a["token"]})
                a["gesperrt"] = i is None
                log(f"  {a['alias']} {'freigegeben' if i else 'gesperrt'}")
            grund = deckel["gesperrt"] or "Termin" if i else "heute kein Termin"
            f = laufend.get(i, {})                # für „Mein KI-Zugang“ und die Seiten der Lehrkräfte
            a["heute"] = {"datum": tag, "aktiv": bool(i and not deckel["gesperrt"]), "grund": grund, "freigabe": i,
                          "titel": f.get("titel") or i or "", "lehrkraft": f.get("lehrkraft", "")}
            a["tage"] = sorted(zug.get(sam, {}))[:10]

        # länger als ein Jahr ohne Freigabe: Key löschen und den Azubi vergessen (Buchungen bleiben unter dem Pseudonym)
        grenze = (heute - dt.timedelta(days=VERGESSEN)).isoformat()
        for sam in [s for s, a in st["keys"].items() if s not in zug and a.get("zuletzt", tag) < grenze]:
            api.post("/key/delete", {"keys": [st["keys"][sam]["token"]]})
            log(f"  {st['keys'].pop(sam)['alias']} seit über einem Jahr ohne Freigabe - Key gelöscht")

        # Umstieg von 1.0.0-rc4: erst wenn die neuen Keys stehen, die Gruppen der alten Keys sperren
        for i, g in sorted(state.items()):
            for a in g.get("azubis", {}).values():
                kigw.key_eintrag(a, False)
            bereit = i not in laufend or V.get("klassen_zeit")
            if g.get("team_id") and not g.get("team_gesperrt") and bereit:
                api.post("/team/block", {"team_id": g["team_id"]})
                g["team_gesperrt"] = True
                log(f"  alte Keys der Gruppe {i} gesperrt")
    finally:                                      # auch bei einem Abbruch: schon angelegte Keys nicht vergessen
        if not probelauf:
            kigw.json_schreiben(kigw.AZUBIS, st, 0o640)
            if state:
                kigw.json_schreiben(kigw.STATE, state, 0o640)
    if probelauf:
        return

    tagebuch_fuehren(heute, {sam: zug[sam][tag] for sam in aktiv if sam in st["keys"]}, st["keys"], V, laufend, A, erhoeht)

    inhalt = {}
    for sam, t in zug.items() if home else ():
        a = st["keys"].get(sam)
        if a:
            inhalt[f"{sam}.txt"] = zugangstext(S, api_url, a.get("key") or ohne_klartext(api_url), sorted(t), budget(sam, t[min(t)]))
    pdir = ordner(os.path.join(kigw.KEYDIR, "azubis"))
    for name, text in inhalt.items():
        schreibe(os.path.join(pdir, name), text)
    for o in os.listdir(kigw.KEYDIR):             # auch die Ordner je Freigabe bis 1.0.0-rc4
        if o == "lehrkraefte" or not os.path.isdir(os.path.join(kigw.KEYDIR, o)):
            continue
        for f in os.listdir(os.path.join(kigw.KEYDIR, o)):
            if f.endswith(".txt") and not (o == "azubis" and f in inhalt):
                os.remove(os.path.join(kigw.KEYDIR, o, f))


def tagebuch_fuehren(heute, gilt, keys, V, laufend, A, erhoeht):
    """Für die Abrechnung festhalten, wer heute für wen freigegeben und erhöht hat. Nimmt die Lehrkraft den Tag
    später zurück, bleibt der Eintrag stehen. Gibt ihn danach jemand anderes frei, zählt der Tag zu dieser Lehrkraft."""
    buch = kigw.lade_tagebuch(heute)
    vorher = json.dumps(buch, sort_keys=True)
    b = buch.setdefault(heute.isoformat(), {"f": {}, "a": {}, "e": {}})
    for sam, i in gilt.items():
        alias, f = keys[sam]["alias"], laufend[i]
        b["f"][i] = [f.get("titel") or i, f.get("lehrkraft") or "–"]
        b["a"][alias] = [V["azubis"][sam]["klasse"], i, kigw.freigabe_budget(f, A)]
        if erhoeht.get(sam):
            b["e"][alias] = [[e["name"], e["um"]] for e in erhoeht[sam]]
    if b["a"] and json.dumps(buch, sort_keys=True) != vorher:
        kigw.json_schreiben(kigw.tagebuch_pfad(heute), buch, 0o640)


def lehrkraefte_abgleichen(S, V, web, api, salt, api_url, probelauf, jetzt):
    """Jede aktive Lehrkraft bekommt einen eigenen Key (alle Tage, Monatsbudget). Alle Lehrkräfte-Keys
    liegen in der LiteLLM-Gruppe „Lehrkräfte“; erreicht sie den Monatsdeckel, wird sie bis zum Monatsersten
    gesperrt. Die Schul-Deckel für Azubis zählen sie nicht mit."""
    lk = S["lehrkraefte"]
    st = json.load(open(kigw.LEHRKRAEFTE)) if os.path.exists(kigw.LEHRKRAEFTE) else {}
    st.setdefault("team_id", None)
    st.setdefault("gesperrt", None)
    st.setdefault("keys", {})
    modelle = modelle_fuer(S, "lehrkraefte")
    budget = float(lk["monatsbudget"])
    rpm = int(lk["rpm"])

    if not lk.get("aktiv"):
        aktiv = set()
    elif V["lehrkraefte"] is None:                # noch nie abgeglichen: Stand behalten
        aktiv = {sam for sam, a in st["keys"].items() if not a["gesperrt"]}
    else:
        aktiv = set(V["lehrkraefte"])
    log(f"Lehrkräfte: {len(aktiv)} mit KI-Zugang")

    try:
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
        neue = web.get("neue_keys", {})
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
    finally:                                      # auch bei einem Abbruch: schon angelegte Keys nicht vergessen
        if not probelauf:
            kigw.json_schreiben(kigw.LEHRKRAEFTE, st, 0o640)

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


def altprojekte(state, web, A, heute):
    """Einmal beim Update auf 1.0.0-rc4: laufende p_ki_-Projekte (Tage ab heute) als Freigaben übernehmen.
    Tage wie bisher: Terminliste (CSV) und Kalender, sonst Laufzeit ab Anlage. Neue Projekte kommen nicht mehr dazu."""
    if os.path.exists(kigw.ALTPROJEKTE):
        return kigw.lade_altprojekte()
    liste, web_termine = termine_aus_csv(os.path.join(kigw.TERMINEDIR, "KI-Termine.csv")), web.get("termine", {})
    alt = {}
    for p, st in state.items():
        if p in web.get("freigaben", {}):
            continue
        info = st.get("info", {})
        tage = set(liste.get(p, set())) | {dt.date.fromisoformat(t) for t in web_termine.get(p, [])}
        if p not in liste and p not in web_termine and info.get("angelegt") and p.startswith(A["praefix"].strip() or "-"):
            von = dt.date.fromisoformat(info["angelegt"])
            n = laufzeit_tage(p, int(A["standard_tage"]), int(A["max_tage"]))
            tage = set(tage_zwischen(von, von + dt.timedelta(days=n - 1)))
        dabei = sorted(sam for sam, a in st.get("azubis", {}).items() if not a["gesperrt"])
        if dabei and any(t >= heute for t in tage):
            alt[p] = {"titel": p, "lehrkraefte": [], "lehrkraft": ", ".join(info.get("lehrkraefte", [])), "klassen": [],
                      "dazu": dabei, "ohne": [], "tage": sorted(t.isoformat() for t in tage)}
            log(f"Projekt {p} läuft als Freigabe weiter bis {max(tage):%d.%m.%Y}")
    return alt


def mit_linuxmuster_abgleichen(S, web, alt, heute, sofort=False):
    """Verzeichnis bei Bedarf aus linuxmuster auffrischen. Klappt das nicht, gilt der letzte Stand weiter."""
    V = verzeichnis.laden()
    web["lk_weg"] = V["lk_weg"]
    offen = any(not f.get("geprueft") and not f.get("beendet") for f in alt.values())
    was = {"alles"} if sofort else verzeichnis.faellig(V, web, S, kigw.laufende(web, heute, alt), offen)
    if not was:
        return V, alt
    log(f"Abgleich mit linuxmuster ({', '.join(sorted(was))})")
    neu, neu_alt = copy.deepcopy(V), copy.deepcopy(alt)
    try:
        verzeichnis.aufraeumen(neu, kigw.laufende(web, heute, alt))
        conn = kigw.ldap_dienst(S, DIENST)
        try:
            verzeichnis.abgleichen(conn, S, neu, web, lambda alle=False: kigw.laufende(
                {**web, "lk_weg": []} if alle else web, heute, neu_alt), was, neu_alt, log)
        finally:
            conn.unbind()
        neu["fehler"] = None
        return neu, neu_alt
    except Exception as e:  # noqa: BLE001
        zeit = verzeichnis.jetzt()
        log(f"Abgleich mit linuxmuster fehlgeschlagen, letzter Stand gilt weiter: {e}")
        V["fehler"] = {"seit": (V["fehler"] or {}).get("seit") or f"{zeit:%d.%m.%Y %H:%M}", "text": str(e)[:300]}
        V["naechster_versuch"] = (zeit + dt.timedelta(seconds=verzeichnis.PAUSE)).isoformat(timespec="seconds")
        V["anforderung"] = web.get("abgleich_anfordern", "")      # Knopf: ein Versuch je Klick
        return V, alt


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--heute", help="Datum für Tests, JJJJ-MM-TT")
    ap.add_argument("--probelauf", action="store_true", help="nichts ändern, nur anzeigen")
    ap.add_argument("--abgleich", action="store_true", help="jetzt vollständig mit linuxmuster abgleichen")
    args = ap.parse_args(argv)
    heute = datum(args.heute) if args.heute else dt.date.today()

    # nie zwei Läufe gleichzeitig (Schleife, Handaufruf); „with“ gibt die Sperre auch nach einem Fehler sofort frei
    with open(os.path.join(os.environ.get("RUNTIME_DIRECTORY", "/run/kisync"), "lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("kisync läuft bereits - dieser Aufruf wird übersprungen")
            return
        umsetzen(args, heute)


def umsetzen(args, heute):
    S = kigw.lade_settings()
    if not S["einrichtung_fertig"]:
        log("Einrichtung im Web noch nicht abgeschlossen - nichts zu tun")
        return
    master = kigw.geheimnis("master-key", DIENST)
    api = LiteLLM(master, args.probelauf)
    host = S["https"]["hostname"] or S["verteilung"]["adresse"]
    api_url = f"https://{host}/v1"
    A = S["azubis"]

    if not os.path.exists(kigw.SALTFILE):
        with open(os.open(kigw.SALTFILE, os.O_WRONLY | os.O_CREAT, 0o600), "w") as f:
            f.write(secrets.token_hex(16))
    salt = open(kigw.SALTFILE).read().strip()
    state = json.load(open(kigw.STATE)) if os.path.exists(kigw.STATE) else {}

    web = json.load(open(kigw.WEBDATA)) if os.path.exists(kigw.WEBDATA) else {}
    alt = altprojekte(state, web, A, heute)
    V, alt = mit_linuxmuster_abgleichen(S, web, alt, heute, args.abgleich)
    web["lk_weg"] = V["lk_weg"]                   # nur im Speicher; die Web-Oberfläche liest es aus verzeichnis.json
    laufend = kigw.laufende(web, heute, alt)
    verzeichnis.aufraeumen(V, laufend)
    if not args.probelauf:                        # vor den Keys: auch nach einem Fehler dort gilt der neue Stand
        kigw.json_schreiben(kigw.ALTPROJEKTE, {"projekte": alt}, 0o640)
        kigw.json_schreiben(kigw.VERZEICHNIS, V, 0o640)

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

    azubis_abgleichen(S, V, web, alt, laufend, api, salt, api_url, args.probelauf, heute, deckel, state)
    lehrkraefte_abgleichen(S, V, web, api, salt, api_url, args.probelauf, jetzt)

    if not args.probelauf:
        kigw.json_schreiben(kigw.DECKEL, deckel, 0o640)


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
