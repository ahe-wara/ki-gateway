"""Abgleich mit linuxmuster (LDAP) für kisync. Die Steuerung jede Minute liest nur das Ergebnis (verzeichnis.json).

  nachts / Knopf „Jetzt aktualisieren“   Klassennamen mit eingeschriebenen Lehrkräften, Azubis der Klassen in Freigaben
  stündlich                              gesperrte und gelöschte Konten (Azubis in Freigaben, Lehrkräfte);
                                         Freigaben gesperrter oder gelöschter Lehrkräfte sind damit ausgesetzt;
                                         offene Anmeldungen enden mit dem Konto oder der Rolle
  sofort                                 Azubis einer Klasse, die neu in einer Freigabe steckt

Gespeichert werden nur Azubis laufender Freigaben. Regeln, damit ein Fehler in linuxmuster niemanden aussperrt:
  - nicht erreichbar, Suchfehler, keine einzige Klasse oder Lehrkraft: nichts ändern, letzter Stand gilt, Meldung unter „System“
  - verschwinden auf einmal viele Konten (mehr als 5 und mehr als 20 %): zurückstellen, bis ein Admin bestätigt
  - wer die Klasse wechselt, verlässt die Freigabe; ist eine ganze Klasse leer, gelöscht oder umbenannt,
    bleiben ihre bisherigen Azubis in der Freigabe
"""
import datetime as dt
import json
import os

from ldap3.utils.conv import escape_filter_chars as esc

import kigw

NACHTS = 2                         # Stunde des nächtlichen Abgleichs
KONTEN_TAKT = 3600                 # Sekunden zwischen zwei Kontenprüfungen
PAUSE = 300                        # nach einem Fehler: Sekunden bis zum nächsten Versuch
GESPERRT = ("D", "L", "F", "R", "K")   # sophomorixStatus: deaktiviert, gesperrt, eingefroren, zum Löschen vorgemerkt
PERSON = ["sAMAccountName", "givenName", "sn", "sophomorixAdminClass", "sophomorixStatus", "userAccountControl",
          "sophomorixRole"]


def jetzt():
    return dt.datetime.now()


def laden():
    V = {}
    if os.path.exists(kigw.VERZEICHNIS):
        with open(kigw.VERZEICHNIS) as f:
            V = json.load(f)
    for k, leer in (("klassen", {}), ("azubis", {}), ("geladen", []), ("lehrkraefte", None), ("fehler", None),
                    ("zurueckgestellt", {}), ("anforderung", ""), ("lk_weg", []), ("beendet", [])):
        V.setdefault(k, leer)
    return V


def suche(conn, basedn, filt, attrs):
    """Suche, die einen Fehler oder eine abgebrochene Antwort nie wie „nichts gefunden“ aussehen lässt."""
    conn.search(basedn, filt, attributes=attrs)
    code = (getattr(conn, "result", None) or {}).get("result", 0)
    if code:
        raise kigw.Fehler(f"linuxmuster: Suche fehlgeschlagen (LDAP-Code {code}).")
    return list(conn.entries)


def werte(e, name):
    w = getattr(e, name, None)
    return [str(x) for x in (w.values if w is not None else [])]


def konto_ok(e):
    uac = werte(e, "userAccountControl")
    return str(e.sophomorixStatus) not in GESPERRT and not (uac and uac[0].isdigit() and int(uac[0]) & 2)


def person(e):
    return {"name": f"{e.sn}, {e.givenName}", "klasse": str(e.sophomorixAdminClass), "ok": konto_ok(e)}


def konten(conn, basedn, sams, zusatz=""):
    """Konten beliebiger Rolle: {name in Kleinschrift: Eintrag}. zusatz: weiterer Filter."""
    erg, sams = {}, sorted(sams)
    for i in range(0, len(sams), 100):
        oder = "".join(f"(sAMAccountName={esc(s)})" for s in sams[i:i + 100])
        for e in suche(conn, basedn, f"(&(objectClass=user)(|{oder}){zusatz})", PERSON):
            erg[str(e.sAMAccountName).lower()] = e
    return erg


def probe_lehrkraefte(conn, basedn):
    """Kein einziges gesuchtes Konto gefunden: Gibt es überhaupt Lehrkräfte? Sonst ist die Antwort unglaubwürdig."""
    if not suche(conn, basedn, "(&(objectClass=user)(sophomorixRole=teacher))", ["sAMAccountName"]):
        raise kigw.Fehler("linuxmuster liefert keine einzige Lehrkraft.")


def azubis_nach_namen(conn, basedn, sams):
    erg, sams = {}, sorted(sams)
    for i in range(0, len(sams), 100):
        oder = "".join(f"(sAMAccountName={esc(s)})" for s in sams[i:i + 100])
        for e in suche(conn, basedn, f"(&(objectClass=user)(sophomorixRole=student)(|{oder}))", PERSON):
            erg[str(e.sAMAccountName)] = person(e)
    return erg


def azubis_der_klasse(conn, basedn, klasse):
    return {str(e.sAMAccountName): person(e) for e in suche(
        conn, basedn, f"(&(objectClass=user)(sophomorixRole=student)(sophomorixAdminClass={esc(klasse)}))", PERSON)}


def bedarf(freigaben):
    """Klassen und einzelne Azubis, die in laufenden Freigaben stecken."""
    return ({k for f in freigaben.values() for k in f.get("klassen", [])},
            {s for f in freigaben.values() for s in f.get("dazu", [])})


def aufraeumen(V, freigaben):
    """Azubis vergessen, die in keiner laufenden Freigabe mehr stecken."""
    klassen, einzeln = bedarf(freigaben)
    V["azubis"] = {s: p for s, p in V["azubis"].items()
                   if s in einzeln or p["klasse"] in klassen or p.get("frueher") in klassen}
    V["geladen"] = sorted(set(V["geladen"]) & klassen)


def mitglieder(V, f):
    """Azubis einer Freigabe mit nutzbarem Konto: {sam: person}."""
    klassen, dazu, ohne = set(f.get("klassen", [])), set(f.get("dazu", [])), set(f.get("ohne", []))
    return {s: p for s, p in V["azubis"].items()
            if p["ok"] and s not in ohne and (s in dazu or p["klasse"] in klassen or p.get("frueher") in klassen)}


def zugaenge(V, web, laufend, heute, alt=None):
    """Welche Freigabe gilt für wen an welchem Tag: {sam: {"JJJJ-MM-TT": kennung}}, pro Azubi und Tag genau eine.
    Zuerst die Freigabe der eigenen Klasse, sonst die früheste, in die der Azubi einzeln aufgenommen ist."""
    bel, erg = kigw.belegung(web, heute, alt), {}
    reihe = sorted(laufend.items(), key=lambda x: (x[1].get("angelegt") or "", x[0]))
    for einzeln in (False, True):
        for i, f in reihe:
            tage = [t.isoformat() for t in kigw.freigabe_tage(web, i, f) if t >= heute]
            for s, p in mitglieder(V, f).items():
                klassen = {p["klasse"], p.get("frueher")} & set(f.get("klassen", []))
                if einzeln and s in f.get("dazu", []):
                    gilt = tage
                elif not einzeln:
                    gilt = [t for t in tage if any(bel.get(k, {}).get(t) == i for k in klassen)]
                else:
                    continue
                for t in gilt:
                    erg.setdefault(s, {}).setdefault(t, i)
    return erg


def bereit(V, f):
    """Sind alle Klassen und einzelnen Azubis der Freigabe schon einmal geladen?"""
    return set(f.get("klassen", [])) <= set(V["geladen"]) and set(f.get("dazu", [])) <= set(V["azubis"])


def lk_filter(S):
    lk = S["lehrkraefte"]
    return [bool(lk.get("aktiv")), (lk.get("nur_gruppe") or "").strip()]


def faellig(V, web, S, freigaben, alt_offen=False):
    """Was ist zu tun? Menge aus „alles“, „konten“, „neu“ (leer = nichts, kein LDAP)."""
    t = jetzt()
    zeit = lambda k: dt.datetime.fromisoformat(V[k]) if V.get(k) else dt.datetime.min
    angefordert = web.get("abgleich_anfordern", "") not in ("", V["anforderung"])
    if not angefordert and V["fehler"] and t < zeit("naechster_versuch"):
        return set()
    nacht = t.replace(hour=NACHTS, minute=0, second=0, microsecond=0)
    if t < nacht:
        nacht -= dt.timedelta(days=1)
    if angefordert or alt_offen or zeit("klassen_zeit") < nacht:
        return {"alles"}
    was = set()
    klassen, einzeln = bedarf(freigaben)
    if (klassen - set(V["geladen"])) or (einzeln - set(V["azubis"])):
        was.add("neu")
    if (t - zeit("konten_zeit")).total_seconds() >= KONTEN_TAKT or V.get("lk_filter") != lk_filter(S):
        was.add("konten")
    return was


def viele(fehlend, vorher):
    return len(fehlend) > 5 and len(fehlend) > 0.2 * len(vorher)


def abgleichen(conn, S, V, web, laufend, was, alt, log=print):
    """Ändert V (und alt: übernommene p_ki_-Projekte). Wirft Fehler; dann verwirft der Aufrufer die Änderungen.
    laufend() liefert die laufenden Freigaben (nach dem Prüfen der Projekte neu, ihre Klassen kommen erst dann dazu),
    laufend(alle=True) auch die, deren Lehrkraft gesperrt ist."""
    basedn, t = S["ldap"]["basedn"], jetzt().isoformat(timespec="seconds")
    anforderung = web.get("abgleich_anfordern", "")
    bestaetigt = web.get("abgleich_bestaetigt", "") == anforderung != V["anforderung"]
    alles = "alles" in was
    klassenliste = suche(conn, basedn, "(&(objectClass=group)(sophomorixType=adminclass))", ["cn", "sophomorixAdmins"])
    if not klassenliste:                          # Probe: ohne Klassen ist auch jede andere Antwort unglaubwürdig
        raise kigw.Fehler("linuxmuster liefert keine einzige Klasse.")
    if alles:
        V["klassen"] = {str(e.cn): {"lehrkraefte": werte(e, "sophomorixAdmins")}
                        for e in klassenliste if kigw.NAME_RE.match(str(e.cn))}
        V["klassen_zeit"] = t
    if alt and (alles or "konten" in was):
        projekte_pruefen(conn, basedn, V, alt, log)
    if alles or "konten" in was:                  # vor den Azubis: deren Bedarf hängt daran
        web["lk_weg"] = V["lk_weg"] = freigaben_lehrkraefte(conn, basedn, V, laufend(alle=True), bestaetigt, t, log)
    klassen, einzeln = bedarf(laufend())
    vorher = V["azubis"]
    neu, leer = {}, set()
    for k in sorted(klassen if alles else klassen - set(V["geladen"])):
        gefunden = azubis_der_klasse(conn, basedn, k)
        neu.update(gefunden)
        if not gefunden:
            leer.add(k)
        log(f"  Klasse {k}: {len(gefunden)} Azubis")
    # Einzeln nachsehen: nachts alle, die in keiner Klassenliste standen, stündlich alle, sonst nur neu dazugenommene
    offen = (set(vorher) | einzeln if alles or "konten" in was else einzeln - set(vorher)) - set(neu)
    gefunden = azubis_nach_namen(conn, basedn, offen) if offen else {}
    for s, p in gefunden.items():                 # stündlich nur das Konto, Klassenwechsel erst nachts
        neu[s] = p if alles or s not in vorher else {**vorher[s], "ok": p["ok"]}
    gewechselt = 0
    for s, p in neu.items() if alles else ():
        von = vorher[s].get("frueher") or vorher[s]["klasse"] if s in vorher else p["klasse"]
        if von != p["klasse"] and von in leer:
            p["frueher"] = von                    # ganze Klasse weg oder umbenannt: in der Freigabe bleiben
        elif von != p["klasse"] and von in klassen:
            gewechselt += 1
    if gewechselt:
        log(f"  {gewechselt} Azubis haben die Klasse gewechselt")

    fehlend = offen - set(gefunden)
    weg = {s for s in fehlend if vorher.get(s, {}).get("ok")}
    aktiv = [s for s, p in vorher.items() if p["ok"]]
    if alles or "konten" in was:
        V["zurueckgestellt"].pop("azubis", None)
    halten = viele(weg, aktiv) and not bestaetigt
    if halten:
        V["zurueckgestellt"]["azubis"] = {"anzahl": len(weg), "von": len(aktiv), "zeit": t}
        log(f"  {len(weg)} von {len(aktiv)} Azubi-Konten fehlen auf einmal - zurückgestellt, siehe „System“")
    elif weg:
        log(f"  {len(weg)} Azubi-Konten gibt es nicht mehr")
    for s in fehlend:
        neu[s] = {**vorher.get(s, {"name": s, "klasse": ""}), "ok": halten and s in weg}
    V["azubis"] = {**vorher, **neu}
    V["geladen"] = sorted(set(V["geladen"]) | klassen)

    if alles or "konten" in was:
        lehrkraefte(conn, S, V, bestaetigt, t, log)
        anmeldungen_pruefen(conn, S, V, bestaetigt, t, log)
        V["konten_zeit"] = t
    if alles:
        V["anforderung"] = anforderung
    for f in alt.values():                        # Projektmitglieder aus eingetragenen Klassen nicht doppelt führen
        if f.get("geprueft") and not f.get("bereinigt") and bereit(V, f):
            f["dazu"] = [s for s in f["dazu"] if V["azubis"][s]["klasse"] not in f["klassen"]]
            f["bereinigt"] = True


def freigaben_lehrkraefte(conn, basedn, V, freigaben, bestaetigt, t, log):
    """Lehrkräfte laufender Freigaben, deren Konto gesperrt oder gelöscht ist: Ihre Freigaben sind ausgesetzt, die Tage
    für andere frei. Wird das Konto wieder freigegeben, gelten die restlichen Tage wieder, soweit noch frei.
    Es zählt nur das Konto, nicht die Rolle; Freigaben ohne eingetragene Lehrkraft laufen immer weiter."""
    sams, bisher = sorted({s for f in freigaben.values() for s in f.get("lehrkraefte", [])}), set(V["lk_weg"])
    ok = {s: konto_ok(e) for s, e in konten(conn, basedn, sams).items()}
    if sams and not ok:
        probe_lehrkraefte(conn, basedn)
    weg = {s for s in sams if not ok.get(s.lower())}
    fehlend = {s for s in weg - bisher if s.lower() not in ok}
    V["zurueckgestellt"].pop("freigaben", None)
    if viele(fehlend, sams) and not bestaetigt:
        V["zurueckgestellt"]["freigaben"] = {"anzahl": len(fehlend), "von": len(sams), "zeit": t}
        log(f"  {len(fehlend)} von {len(sams)} Lehrkräften mit Freigaben fehlen auf einmal - zurückgestellt, siehe „System“")
        weg -= fehlend
    for i, f in sorted(freigaben.items()):
        lk = set(f.get("lehrkraefte", []))
        if lk and lk <= weg and not lk <= bisher:
            log(f"  Freigabe {i} ausgesetzt: Konto der Lehrkraft gesperrt oder gelöscht")
        elif lk and lk <= bisher and not lk <= weg:
            log(f"  Freigabe {i} läuft wieder: Konto der Lehrkraft ist wieder frei")
    return sorted(weg)


def lehrkraefte(conn, S, V, bestaetigt, t, log):
    an, gruppe = lk_filter(S)
    gleich = V.get("lk_filter") == [an, gruppe]
    V["zurueckgestellt"].pop("lehrkraefte", None)
    if an:
        alle = {str(e.sAMAccountName): konto_ok(e) for e in suche(
            conn, S["ldap"]["basedn"], "(&(objectClass=user)(sophomorixRole=teacher))", PERSON)}
        erlaubt = set(alle)
        if gruppe:
            g = suche(conn, S["ldap"]["basedn"], f"(&(objectClass=group)(cn={esc(gruppe)}))", ["cn"])
            erlaubt = {str(e.sAMAccountName) for e in suche(
                conn, S["ldap"]["basedn"], "(&(objectClass=user)(sophomorixRole=teacher)"
                f"(memberOf:1.2.840.113556.1.4.1941:={esc(g[0].entry_dn)}))", PERSON)} if g else set()
        neu = {s for s, ok in alle.items() if ok and s in erlaubt}
        vorher = set(V["lehrkraefte"] or [])
        fehlend = {s for s in vorher if s not in alle or s not in erlaubt}
        if gleich and not bestaetigt and viele(fehlend, vorher):
            V["zurueckgestellt"]["lehrkraefte"] = {"anzahl": len(fehlend), "von": len(vorher), "zeit": t}
            log(f"  {len(fehlend)} von {len(vorher)} Lehrkräften fehlen auf einmal - zurückgestellt, siehe „System“")
            neu |= fehlend
        V["lehrkraefte"] = sorted(neu)
    V["lk_filter"] = [an, gruppe]


def anmeldungen_pruefen(conn, S, V, bestaetigt, t, log):
    """Offene Anmeldungen im Web beenden, deren Konto gesperrt oder gelöscht ist oder die ihre Rolle verloren haben.
    Beendet wird die einzelne Anmeldung: Sie bleibt beendet, auch wenn das Konto wieder frei ist. Der Notfallzugang
    (Einrichtungscode) hat kein Konto in linuxmuster und wird nicht geprüft."""
    offen = {}
    if os.path.exists(kigw.ANMELDUNGEN):
        with open(kigw.ANMELDUNGEN) as f:
            offen = json.load(f)
    V["beendet"] = [k for k in V["beendet"] if k in offen]
    V["zurueckgestellt"].pop("anmeldungen", None)
    offen = {k: a for k, a in offen.items() if a["rolle"] != kigw.NOTFALL and k not in V["beendet"]}
    sams, basedn = {a["user"] for a in offen.values()}, S["ldap"]["basedn"]
    if not sams:
        return
    da = konten(conn, basedn, sams)
    if not da:
        probe_lehrkraefte(conn, basedn)
    drin = {}
    for g in {S["rollen"]["admin_gruppe"], S["rollen"]["abrechnung_gruppe"]} - {""}:
        wer = {a["user"] for a in offen.values() if g in a["gruppen"]}
        dn = suche(conn, basedn, f"(&(objectClass=group)(cn={esc(g)}))", ["cn"]) if wer else []
        drin[g] = konten(conn, basedn, wer, f"(memberOf:1.2.840.113556.1.4.1941:={esc(dn[0].entry_dn)})") if dn else {}
    gesperrt = {k for k, a in offen.items() if a["user"] in da and not konto_ok(da[a["user"]])}
    fehlend = {k for k, a in offen.items() if a["user"] not in da or str(da[a["user"]].sophomorixRole) != a["rolle"]
               or any(g in drin and a["user"] not in drin[g] for g in a["gruppen"])} - gesperrt
    wer = {offen[k]["user"] for k in fehlend}
    if viele(wer, sams) and not bestaetigt:
        V["zurueckgestellt"]["anmeldungen"] = {"anzahl": len(wer), "von": len(sams), "zeit": t}
        log(f"  {len(wer)} von {len(sams)} angemeldeten Konten fehlen auf einmal - zurückgestellt, siehe „System“")
        fehlend = set()
    if gesperrt | fehlend:
        log(f"  {len(gesperrt | fehlend)} Anmeldungen beendet (Konto gesperrt, gelöscht oder Rolle entzogen)")
    V["beendet"] = sorted(set(V["beendet"]) | gesperrt | fehlend)


def projekte_pruefen(conn, basedn, V, alt, log):
    """Übernommene p_ki_-Projekte: einmal Lehrkräfte und Klassen nachtragen; gelöschte Projekte beenden."""
    da = {str(e.cn): e for e in suche(conn, basedn, "(&(objectClass=group)(sophomorixType=project))",
                                      ["cn", "sophomorixAdmins", "sophomorixMemberGroups"])}
    for name, f in alt.items():
        e = da.get(name)
        if e is None:
            if not f.get("beendet"):
                f["beendet"] = True
                log(f"  Projekt {name} in linuxmuster gelöscht - beendet")
        elif not f.get("geprueft"):
            f["lehrkraefte"] = werte(e, "sophomorixAdmins")
            f["klassen"] = sorted(k for k in werte(e, "sophomorixMemberGroups") if k in V["klassen"])
            f["geprueft"] = True
            log(f"  Projekt {name} übernommen (Klassen: {', '.join(f['klassen']) or '-'})")
