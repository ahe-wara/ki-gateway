"""Freigaben -> LiteLLM: Tage, Keys, Sperren, Deckel, Zugangsdateien, Abgleich mit linuxmuster.
linuxmuster und LiteLLM sind nachgebildet (conftest.py)."""
import datetime as dt
import json
import os

import pytest

import kigw
import kisync
import verzeichnis
from conftest import FakeLiteLLM, einstellungen


# ---------------------------------------------------------------- kleine Funktionen
@pytest.mark.parametrize("name, tage", [("p_ki_test", 1), ("p_ki_hausmesse-3", 3), ("p_ki_x-0", 1),
                                         ("p_ki_x-99", 10), ("p_ki_2026", 1)])
def test_laufzeit_aus_projektname(name, tage):
    assert kisync.laufzeit_tage(name, 1, 10) == tage


def test_datum_beide_schreibweisen():
    assert kisync.datum("12.01.2027") == kisync.datum(" 2027-01-12 ") == dt.date(2027, 1, 12)


def test_terminliste_aus_excel(tmp_path):
    csv = tmp_path / "KI-Termine.csv"
    csv.write_bytes("Projekt;Von;Bis;Lehrkraft\r\np_ki_a;14.12.2026;16.12.2026;Müller\r\n"
                    "p_ki_b;2026-12-20;;Weiß\r\np_ki_c;kaputt;;x\r\n;;;\r\np_ki_d;01.01.2026;31.12.2027;zu lang\r\n"
                    .encode("cp1252"))
    t = kisync.termine_aus_csv(str(csv))
    assert t == {"p_ki_a": {dt.date(2026, 12, 14), dt.date(2026, 12, 15), dt.date(2026, 12, 16)},
                 "p_ki_b": {dt.date(2026, 12, 20)}}


def test_terminliste_utf8_mit_bom(tmp_path):
    csv = tmp_path / "KI-Termine.csv"
    csv.write_bytes("\ufeffProjekt;Von;Bis\np_ki_ä;14.12.2026;\n".encode("utf-8"))
    assert kisync.termine_aus_csv(str(csv)) == {"p_ki_ä": {dt.date(2026, 12, 14)}}


def test_keine_terminliste(tmp_path):
    assert kisync.termine_aus_csv(str(tmp_path / "fehlt.csv")) == {}


def test_pseudonym_ist_stabil_und_ohne_namen():
    a = kisync.pseudonym("salz", "p_ki_x", "mueller")
    assert a == kisync.pseudonym("salz", "p_ki_x", "mueller") and a.startswith("p_ki_x-")
    assert "mueller" not in a
    assert a != kisync.pseudonym("anderes-salz", "p_ki_x", "mueller")


# ---------------------------------------------------------------- ganzer Abgleich
@pytest.fixture
def lauf(umgebung, ldap, monkeypatch):
    """lauf(heute, tag=0, woche=0) führt einen kisync-Lauf aus und gibt die LiteLLM-Aufrufe zurück.
    lauf.uhr ist die Uhr des Abgleichs: stündliche und nächtliche Suchen mit lauf.spaeter(stunden) auslösen."""
    kosten = {"tag": 0.0, "woche": 0.0, "lk": 0.0}
    monkeypatch.setattr(kigw, "ldap_dienst", verbinden(ldap))
    monkeypatch.setattr(verzeichnis, "jetzt", lambda: ausfuehren.uhr)

    def ausgaben(dienst, seit, nur_team=None, ohne_team=None):
        if nur_team:
            return kosten["lk"]
        return kosten["tag"] if seit.date() == dt.date.today() else kosten["woche"]
    monkeypatch.setattr(kigw, "ausgaben_seit", ausgaben)

    def ausfuehren(heute, tag=0.0, woche=0.0, lk=0.0, probelauf=False):
        kosten.update(tag=tag, woche=woche, lk=lk)
        api = FakeLiteLLM()
        monkeypatch.setattr(kisync, "LiteLLM", lambda master, probe: api)
        ldap.filter.clear()
        kisync.main(["--heute", heute.isoformat()] + (["--probelauf"] if probelauf else []))
        return api
    ausfuehren.uhr = dt.datetime(2026, 12, 14, 8, 0)

    def spaeter(stunden):
        ausfuehren.uhr += dt.timedelta(hours=stunden)
    ausfuehren.spaeter = spaeter
    return ausfuehren


def verbinden(ldap):
    def dienst(S, name):
        if ldap.kaputt == "weg":
            raise kigw.Fehler("linuxmuster nicht erreichbar.")
        return ldap
    return dienst


def webdaten(**teile):
    """Wie eine Änderung im Web: webdaten(termine={...}, erhoehungen={...})"""
    d = json.load(open(kigw.WEBDATA)) if os.path.exists(kigw.WEBDATA) else {}
    for k, v in teile.items():
        d[k] = {**d.get(k, {}), **v} if isinstance(v, dict) else v
    kigw.json_schreiben(kigw.WEBDATA, d)


def freigabe(i, tage, klassen=(), dazu=(), ohne=(), **mehr):
    webdaten(freigaben={i: {"titel": "Webprojekt", "lehrkraefte": ["tlehrer"], "lehrkraft": "Vor Tlehrer",
                            "klassen": list(klassen), "dazu": list(dazu), "ohne": list(ohne),
                            "angelegt": "2026-12-01", **mehr}},
             termine={i: [t.isoformat() for t in tage]})
    return i


def state(projekt):
    return json.load(open(kigw.STATE))[projekt]


def keys():
    return json.load(open(kigw.AZUBIS))["keys"]


def tok(sam):
    return {"key": keys()[sam]["token"]}


def datei(sam, ordner="azubis"):
    p = os.path.join(kigw.KEYDIR, ordner, f"{sam}.txt")
    return open(p).read() if os.path.exists(p) else None


@pytest.fixture
def personen(ldap):
    ldap.person("tlehrer", rolle="teacher")
    ldap.person("anna", klasse="fi23a")
    ldap.person("ben", klasse="fi23a")
    ldap.person("cem", klasse="fi23b")


@pytest.fixture
def projekt(umgebung, personen, heute):
    """Freigabe an zwei Tagen ab heute für die Klasse fi23a (2 Azubis)."""
    return freigabe("f-test", [heute, heute + dt.timedelta(days=1)], ["fi23a"])


def test_ohne_abgeschlossene_einrichtung_passiert_nichts(lauf, projekt, heute):
    einstellungen(lambda s: s.update(einrichtung_fertig=False))
    assert lauf(heute).aufrufe == []
    assert not os.path.exists(kigw.STATE)


def test_freigabe_gibt_jedem_azubi_einen_key(lauf, projekt, heute):
    api = lauf(heute)
    (team,) = api.pfade("/team/new")
    assert team["team_alias"] == "Azubis" and team["models"] == ["schul-modell", "qwen-test"]
    neu = api.pfade("/key/generate")
    assert len(neu) == 2
    for k in neu:
        assert k["max_budget"] == 0.5 and k["budget_duration"] == "1d" and k["rpm_limit"] == 10
        assert k["models"] == ["schul-modell", "qwen-test"] and k["team_id"] == "team-1"
        assert k["key_alias"].startswith("azubi-") and "anna" not in k["key_alias"] and "ben" not in k["key_alias"]
    assert api.pfade("/team/unblock") == [{"team_id": "team-1"}] and api.pfade("/key/block") == []
    text = datei("anna")
    assert "https://ki.schule.test/v1" in text and "sk-azubi-" in text and "14.12.2026, 15.12.2026" in text
    assert oct(os.stat(os.path.join(kigw.KEYDIR, "azubis", "anna.txt")).st_mode & 0o777) == "0o640"
    assert datei("cem") is None
    assert keys()["anna"]["heute"] == {"datum": "2026-12-14", "aktiv": True, "grund": "Termin", "freigabe": "f-test",
                                       "titel": "Webprojekt", "lehrkraft": "Vor Tlehrer"}


def test_zweiter_lauf_aendert_nichts(lauf, projekt, heute):
    lauf(heute)
    assert lauf(heute).aufrufe == []


def test_gleicher_key_ueber_mehrere_freigaben(lauf, projekt, heute):
    """Kern von 1.0.0-rc5: kein zweiter Key, kein zweites Budget."""
    lauf(heute)
    vorher = keys()["anna"]["token"]
    freigabe("f-zwei", [heute, heute + dt.timedelta(days=7)], ["fi23a"], lehrkraft="Vor Mueller", budget=3,
             angelegt="2026-12-02")
    assert lauf(heute).aufrufe == [] and keys()["anna"]["heute"]["freigabe"] == "f-test"      # heute war f-test zuerst
    api = lauf(heute + dt.timedelta(days=7))
    assert api.pfade("/key/generate") == [] and {u["max_budget"] for u in api.pfade("/key/update")} == {3.0}
    assert keys()["anna"]["token"] == vorher and keys()["anna"]["heute"]["lehrkraft"] == "Vor Mueller"


def test_nur_an_freigegebenen_tagen_offen(lauf, projekt, heute):
    lauf(heute)
    assert lauf(heute + dt.timedelta(days=1)).aufrufe == []
    api = lauf(heute + dt.timedelta(days=2))
    assert sorted(b["key"] for b in api.pfade("/key/block")) == sorted(keys()[s]["token"] for s in ("anna", "ben"))
    assert keys()["anna"]["heute"]["aktiv"] is False and datei("anna") is None


def test_neue_tage_im_kalender_geben_wieder_frei(lauf, projekt, heute):
    spaeter = heute + dt.timedelta(days=7)
    lauf(heute)
    webdaten(termine={projekt: [spaeter.isoformat()]})
    assert len(lauf(heute).pfade("/key/block")) == 2
    assert len(lauf(spaeter).pfade("/key/unblock")) == 2


def test_key_vor_dem_ersten_tag_ist_zu(lauf, personen, heute):
    freigabe("f-x", [heute + dt.timedelta(days=3)], ["fi23a"])
    api = lauf(heute)
    assert len(api.pfade("/key/generate")) == len(api.pfade("/key/block")) == 2
    assert keys()["anna"]["gesperrt"] and keys()["anna"]["tage"] == ["2026-12-17"]


def test_azubi_abwaehlen_und_wieder_dazu(lauf, projekt, ldap, heute):
    lauf(heute)
    webdaten(freigaben={projekt: {"titel": "x", "klassen": ["fi23a"], "ohne": ["ben"]}})
    (block,) = lauf(heute).pfade("/key/block")
    assert block == tok("ben") and datei("ben") is None and datei("anna")
    webdaten(freigaben={projekt: {"titel": "x", "klassen": ["fi23a"]}})
    assert lauf(heute).pfade("/key/unblock") == [block] and ldap.filter == []


def test_ag_oeffnet_nur_die_uebrigen(lauf, projekt, ldap, heute):
    """Anna ist heute über ihre Klasse frei: Sie bleibt dort, die AG gibt nur Dora und an weiteren Tagen auch Anna frei."""
    ldap.person("dora", klasse="fi23c")
    morgen, spaeter = heute + dt.timedelta(days=1), heute + dt.timedelta(days=2)
    freigabe("f-ag", [heute, spaeter], [], dazu=["anna", "dora"], budget=1.5, angelegt="2026-11-01")
    webdaten(termine={projekt: [heute.isoformat(), morgen.isoformat()]})
    lauf(heute)
    assert {s: k["heute"]["freigabe"] for s, k in keys().items()} == {"anna": "f-test", "ben": "f-test", "dora": "f-ag"}
    assert keys()["anna"]["max_budget"] == 0.5 and keys()["dora"]["max_budget"] == 1.5
    lauf(spaeter)
    assert keys()["anna"]["heute"]["freigabe"] == "f-ag" and keys()["anna"]["max_budget"] == 1.5 and keys()["ben"]["gesperrt"]


def test_mehrere_klassen_und_einzelne_azubis(lauf, personen, ldap, heute):
    ldap.person("dora", klasse="fi23c")
    ldap.person("emil", klasse="fi23c")
    lauf(heute)
    freigabe("f-ag", [heute], ["fi23a", "fi23b"], dazu=["dora"], ohne=["ben"], budget=1.5)
    api = lauf(heute)
    assert set(keys()) == {"anna", "cem", "dora"}
    assert {k["max_budget"] for k in api.pfade("/key/generate")} == {1.5}
    assert "1,50 Euro" in datei("dora")


def test_zuerst_freigegeben_gilt_und_rueckt_nach(umgebung, heute):
    tage = [heute, heute + dt.timedelta(days=1)]
    freigabe("f-a", tage, ["fi23a", "fi23b"], angelegt="2026-12-05")
    freigabe("f-b", tage, ["fi23a"], angelegt="2026-12-01")
    web = json.load(open(kigw.WEBDATA))
    t0, t1 = (t.isoformat() for t in tage)
    assert kigw.belegung(web, heute) == {"fi23a": {t0: "f-b", t1: "f-b"}, "fi23b": {t0: "f-a", t1: "f-a"}}
    web["klassentage"] = {"fi23a": {t0: "f-a", t1: "f-a"}}                    # f-a war nachweislich zuerst da
    assert kigw.belegung(web, heute)["fi23a"] == {t0: "f-a", t1: "f-a"}
    web["termine"]["f-a"] = [t0]                                              # gibt den zweiten Tag zurück
    assert kigw.belegung(web, heute)["fi23a"] == {t0: "f-a", t1: "f-b"}
    assert kigw.belegung(web, tage[1])["fi23a"] == {t1: "f-b"}                # vergangene Tage fallen weg


def test_budget_hoechstens_bis_zur_obergrenze(lauf, personen, heute):
    freigabe("f-x", [heute], ["fi23a"], budget=99)
    assert {k["max_budget"] for k in lauf(heute).pfade("/key/generate")} == {4.0}


def test_tagesdeckel_der_schule_sperrt_alle_azubis(lauf, projekt, heute):
    lauf(heute)
    api = lauf(heute, tag=15.0, woche=15.0)
    assert api.aufrufe == [("/team/block", {"team_id": "team-1"})]
    assert "Tagesdeckel" in json.load(open(kigw.DECKEL))["gesperrt"] and "Tagesdeckel" in keys()["anna"]["heute"]["grund"]
    assert lauf(heute, tag=1.0, woche=1.0).aufrufe == [("/team/unblock", {"team_id": "team-1"})]


def test_wochendeckel(lauf, projekt, heute):
    lauf(heute)
    einstellungen(lambda s: s["deckel"].update(tag=0))
    lauf(heute, tag=80.0, woche=80.0)
    assert "Wochendeckel" in json.load(open(kigw.DECKEL))["gesperrt"]


def test_deckel_null_bedeutet_kein_deckel(lauf, projekt, heute):
    einstellungen(lambda s: s["deckel"].update(tag=0, woche=0))
    assert lauf(heute, tag=1000.0, woche=1000.0).pfade("/team/unblock") == [{"team_id": "team-1"}]


def test_budget_erhoehung_gilt_nur_heute(lauf, projekt, heute):
    lauf(heute)
    um = lambda x, name: {"von": name.lower(), "name": name, "um": x}
    webdaten(erhoeht={heute.isoformat(): {"anna": [um(0.5, "Petra"), um(1.0, "Theo")], "ben": [um(9.0, "Petra")]}})
    api = lauf(heute)
    assert {u["key"]: u["max_budget"] for u in api.pfade("/key/update")} == {tok("anna")["key"]: 2.0, tok("ben")["key"]: 4.0}
    assert {u["max_budget"] for u in lauf(heute + dt.timedelta(days=1)).pfade("/key/update")} == {0.5}


def test_tagebuch_fuer_die_abrechnung(lauf, projekt, heute):
    webdaten(erhoeht={heute.isoformat(): {"anna": [{"von": "petra", "name": "Petra Beispiel", "um": 0.5}]}})
    lauf(heute)
    b = kigw.lade_tagebuch(heute)
    anna, ben = keys()["anna"]["alias"], keys()["ben"]["alias"]
    eintrag = {"f": {"f-test": ["Webprojekt", "Vor Tlehrer"]}, "e": {anna: [["Petra Beispiel", 0.5]]},
               "a": {anna: ["fi23a", "f-test", 0.5], ben: ["fi23a", "f-test", 0.5]}}
    assert b == {"2026-12-14": eintrag} and "anna" not in json.dumps(b)
    webdaten(termine={projekt: []})                           # Tag zurückgegeben: Nutzung bis dahin bleibt zugeordnet
    lauf(heute)
    assert kigw.lade_tagebuch(heute) == b
    lauf(heute + dt.timedelta(days=1))
    assert kigw.lade_tagebuch(heute) == b                     # Tage ohne Freigabe stehen nicht darin


def test_geaenderte_einstellungen_werden_auf_bestehende_keys_uebertragen(lauf, projekt, heute):
    lauf(heute)
    einstellungen(lambda s: (s["azubis"].update(rpm=5), s["modelle"][1].update(azubis=True)))
    api = lauf(heute)
    assert api.pfade("/team/update") == [{"team_id": "team-1", "models": ["schul-modell", "qwen-test", "gross"]}]
    assert {u["rpm_limit"] for u in api.pfade("/key/update")} == {5}
    assert "gross" in datei("anna")


def test_probelauf_aendert_nichts(lauf, projekt, heute):
    api = lauf(heute, probelauf=True)
    assert api.aufrufe                                   # zeigt an, was passieren würde
    assert not os.path.exists(kigw.AZUBIS) and not os.path.exists(os.path.join(kigw.KEYDIR, "azubis"))
    assert kigw.lade_tagebuch(heute) == {}


def test_key_wird_nach_einem_jahr_ohne_freigabe_vergessen(lauf, projekt, heute):
    lauf(heute)
    ende = heute + dt.timedelta(days=1)
    lauf(ende)
    assert lauf(ende + dt.timedelta(days=365)).pfade("/key/delete") == [] and set(keys()) == {"anna", "ben"}
    token = tok("anna")["key"]
    api = lauf(ende + dt.timedelta(days=366))
    assert {"keys": [token]} in api.pfade("/key/delete") and keys() == {} and verz()["azubis"] == {}


# ---------------------------------------------------------------- Abgleich mit linuxmuster
def verz():
    return json.load(open(kigw.VERZEICHNIS))


def viele_azubis(ldap, klasse, n):
    for k in range(n):
        ldap.person(f"a{k:02}", klasse=klasse)


def test_jede_minute_ohne_ldap_und_wann_gesucht_wird(lauf, projekt, ldap, heute):
    lauf(heute)
    assert ldap.filter and verz()["klassen"]["fi23b"] == {"lehrkraefte": []}
    assert set(verz()["azubis"]) == {"anna", "ben"}           # nur Azubis der Freigabe, nicht die ganze Schule
    lauf.spaeter(0.9)
    lauf(heute)
    assert ldap.filter == []
    lauf.spaeter(0.2)
    lauf(heute)
    assert len(ldap.filter) == 3 and not any("AdminClass" in f for f in ldap.filter)      # stündlich nur Konten
    lauf.spaeter(17)                                          # 02:06
    lauf(heute)
    assert any("AdminClass=fi23a" in f for f in ldap.filter)
    assert not any("memberOf" in f for f in ldap.filter)


def test_knopf_und_neue_klasse_wirken_sofort(lauf, projekt, ldap, heute):
    ldap.klassen["fi23b"] = ["tlehrer"]
    lauf(heute)
    assert verz()["klassen"]["fi23b"] == {"lehrkraefte": ["tlehrer"]}
    ldap.person("neu", klasse="fi23a")
    assert lauf(heute).aufrufe == []
    webdaten(abgleich_anfordern="2026-12-14T08:01:00")
    assert len(lauf(heute).pfade("/key/generate")) == 1
    lauf(heute)
    assert ldap.filter == []                                  # ein Klick, ein Abgleich
    freigabe(projekt, [heute], ["fi23a", "fi23b"])
    assert len(lauf(heute).pfade("/key/generate")) == 1 and "cem" in keys()


@pytest.mark.parametrize("aenderung", [{"status": "L"}, {"uac": 514}, None])
def test_gesperrtes_oder_geloeschtes_konto(lauf, projekt, ldap, heute, aenderung):
    lauf(heute)
    ldap.benutzer["ben"].update(aenderung) if aenderung else ldap.benutzer.pop("ben")
    lauf.spaeter(1)
    assert lauf(heute).pfade("/key/block") == [tok("ben")]
    ldap.person("ben", klasse="fi23a")
    lauf.spaeter(1)
    assert len(lauf(heute).pfade("/key/unblock")) == 1


def test_anmeldungen_enden_mit_der_stuendlichen_pruefung(lauf, projekt, ldap, heute):
    """Im echten Lauf: gesperrt → beendet (auch nach dem Entsperren), bei Störung nicht, Notfallzugang nie."""
    a = lambda user, rolle: {"user": user, "rolle": rolle, "gruppen": [], "seit": 0}
    kigw.json_schreiben(kigw.ANMELDUNGEN, {"s1": a("ben", "student"), "s2": a("anna", "student"),
                                           "s3": a("einrichtung", kigw.NOTFALL)})
    lauf(heute)
    ldap.benutzer["ben"]["uac"] = 514
    ldap.kaputt = "leer"
    lauf.spaeter(1)
    lauf(heute)
    assert verz()["beendet"] == []
    ldap.kaputt = None
    lauf.spaeter(1)
    lauf(heute)
    assert verz()["beendet"] == ["s1"]
    ldap.benutzer["ben"]["uac"] = 512
    lauf.spaeter(1)
    lauf(heute)
    assert verz()["beendet"] == ["s1"]
    kigw.json_schreiben(kigw.ANMELDUNGEN, {})
    lauf.spaeter(1)
    lauf(heute)
    assert verz()["beendet"] == []


@pytest.mark.parametrize("art", ["weg", "leer", "fehler"])
def test_linuxmuster_gestoert_sperrt_niemanden(lauf, projekt, ldap, heute, art):
    lauf(heute)
    ldap.kaputt = art
    lauf.spaeter(24)
    assert lauf(heute).aufrufe == []
    assert verz()["fehler"]["seit"] == "15.12.2026 08:00" and len(verz()["azubis"]) == 2
    assert lauf(heute).aufrufe == [] and ldap.filter == []    # erst nach fünf Minuten wieder versuchen
    assert lauf(heute + dt.timedelta(days=2)).pfade("/key/block")        # Tage gelten auch ohne linuxmuster
    ldap.kaputt = None
    lauf.spaeter(0.1)
    lauf(heute)
    assert ldap.filter and verz()["fehler"] is None


def test_fehler_gibt_die_sperre_sofort_frei(lauf, projekt, heute, monkeypatch):
    gemerkt = []

    def kaputt(S, dienst):
        e = kigw.Fehler("weg")
        gemerkt.append(e)                                     # wie ldap3: Ausnahme (und mit ihr der Aufruf) lebt weiter
        raise e
    monkeypatch.setattr(kigw, "ldap_dienst", kaputt)
    lauf(heute)
    webdaten(termine={projekt: []})
    lauf(heute)
    assert len(gemerkt) == 1 and keys() == {}                 # zweiter Lauf kam durch


def test_abbruch_vergisst_keine_angelegten_keys(lauf, projekt, heute, monkeypatch):
    original = FakeLiteLLM.post

    def post(self, pfad, daten):
        if pfad == "/key/generate" and self.pfade(pfad):
            raise ConnectionError("LiteLLM weg")
        return original(self, pfad, daten)
    monkeypatch.setattr(FakeLiteLLM, "post", post)
    with pytest.raises(ConnectionError):
        lauf(heute)
    monkeypatch.setattr(FakeLiteLLM, "post", original)
    api = lauf(heute)
    assert api.pfade("/team/new") == [] and len(api.pfade("/key/generate")) == 1      # nur noch der fehlende


def test_neue_freigabe_wartet_auf_linuxmuster(lauf, personen, ldap, heute):
    ldap.kaputt = "weg"
    freigabe("f-x", [heute], ["fi23a"])
    assert lauf(heute).aufrufe == [] and keys() == {}
    ldap.kaputt = None
    lauf.spaeter(0.1)
    assert len(lauf(heute).pfade("/key/generate")) == 2


def test_viele_fehlende_konten_werden_zurueckgestellt(lauf, projekt, ldap, heute):
    viele_azubis(ldap, "fi23a", 10)
    lauf(heute)
    for k in range(6):
        del ldap.benutzer[f"a{k:02}"]
    lauf.spaeter(1)
    assert lauf(heute).aufrufe == []
    assert verz()["zurueckgestellt"]["azubis"]["anzahl"] == 6
    lauf.spaeter(0.1)
    webdaten(freigaben={"f-y": {"titel": "y", "klassen": ["fi23b"]}}, termine={"f-y": [heute.isoformat()]})
    lauf(heute)
    assert verz()["zurueckgestellt"]["azubis"]["anzahl"] == 6  # Meldung bleibt, bis jemand bestätigt
    webdaten(abgleich_anfordern="t1", abgleich_bestaetigt="t1")
    assert len(lauf(heute).pfade("/key/block")) == 6 and verz()["zurueckgestellt"] == {}


def test_klassenwechsel_behaelt_den_key(lauf, projekt, ldap, heute):
    freigabe("f-b", [heute], ["fi23b"], budget=2)
    lauf(heute)
    vorher = tok("ben")
    ldap.benutzer["ben"]["klasse"] = "fi23b"
    lauf.spaeter(24)
    api = lauf(heute)
    assert [p for p, _ in api.aufrufe] == ["/key/update"] and api.pfade("/key/update")[0]["max_budget"] == 2
    assert tok("ben") == vorher and keys()["ben"]["heute"]["freigabe"] == "f-b"


def test_klasse_umbenannt_azubis_bleiben(lauf, projekt, ldap, heute):
    lauf(heute)
    for sam in ("anna", "ben"):
        ldap.benutzer[sam]["klasse"] = "fi24a"
    ldap.person("neu", klasse="fi24a")
    for _ in range(3):                                        # auch nach weiteren Nächten
        lauf.spaeter(24)
        assert lauf(heute).aufrufe == []
    assert "fi23a" not in verz()["klassen"] and verz()["azubis"]["ben"]["frueher"] == "fi23a"
    freigabe(projekt, [heute], ["fi24a"])
    api = lauf(heute)
    assert len(api.pfade("/key/generate")) == 1 and api.pfade("/key/block") == []


# ---------------------------------------------------------------- Freigaben gesperrter oder gelöschter Lehrkräfte
@pytest.mark.parametrize("aenderung", [{"status": "L"}, {"uac": 514}, None])
def test_freigabe_endet_mit_dem_konto_der_lehrkraft(lauf, projekt, ldap, heute, aenderung):
    ldap.person("mueller", rolle="teacher")
    freigabe("f-mu", [heute], ["fi23b"], lehrkraefte=["mueller"])
    lauf(heute)
    ldap.benutzer["tlehrer"].update(aenderung) if aenderung else ldap.benutzer.pop("tlehrer")
    assert lauf(heute).aufrufe == []                          # geprüft wird stündlich
    lauf.spaeter(1)
    api = lauf(heute)
    assert sorted(b["key"] for b in api.pfade("/key/block")) == sorted(tok(s)["key"] for s in ("anna", "ben"))
    assert not keys()["cem"]["gesperrt"] and verz()["lk_weg"] == ["tlehrer"] and set(verz()["azubis"]) == {"cem"}
    web = json.load(open(kigw.WEBDATA))
    assert "lk_weg" not in web and "fi23a" not in kigw.belegung(web, heute)            # Tage sind für andere frei
    assert "anna" not in json.dumps(web) and lauf(heute).aufrufe == []
    ldap.person("tlehrer", rolle="teacher")                   # Konto wieder da: restliche Tage gelten wieder
    lauf.spaeter(1)
    assert len(lauf(heute).pfade("/key/unblock")) == 2 and verz()["lk_weg"] == []


def test_vertretung_behaelt_den_tag_und_erhoehung_bleibt(lauf, projekt, ldap, heute):
    ldap.person("mueller", rolle="teacher")
    webdaten(erhoeht={heute.isoformat(): {"anna": [{"von": "tlehrer", "name": "Vor Tlehrer", "um": 0.5}]}})
    lauf(heute)
    ldap.benutzer["tlehrer"]["status"] = "L"
    lauf.spaeter(1)
    lauf(heute)
    freigabe("f-mu", [heute], ["fi23a"], lehrkraefte=["mueller"], lehrkraft="Vor Mueller", budget=1, angelegt=heute.isoformat())
    webdaten(klassentage={"fi23a": {heute.isoformat(): "f-mu"}})
    api = lauf(heute)
    assert len(api.pfade("/key/unblock")) == 2 and api.pfade("/key/generate") == []       # gleiche Keys
    assert {b["key"]: b["max_budget"] for b in api.pfade("/key/update")} == {tok("anna")["key"]: 1.5, tok("ben")["key"]: 1.0}
    ldap.benutzer["tlehrer"]["status"] = "U"                  # entsperrt: heute bleibt bei der Vertretung, morgen gilt wieder
    lauf.spaeter(1)
    assert lauf(heute).aufrufe == [] and keys()["anna"]["heute"]["freigabe"] == "f-mu"
    lauf(heute + dt.timedelta(days=1))
    assert keys()["anna"]["heute"]["freigabe"] == "f-test"


def test_ausgesetzte_freigabe_bleibt_gespeichert(lauf, projekt, ldap, heute):
    lauf(heute)
    vorher = json.load(open(kigw.WEBDATA))
    ldap.benutzer["tlehrer"]["status"] = "L"
    for _ in range(20):                                       # auch über die nächtliche Prüfung hinweg
        lauf.spaeter(1)
        lauf(heute)
    web = json.load(open(kigw.WEBDATA))
    assert (web["freigaben"], web["termine"]) == (vorher["freigaben"], vorher["termine"]) and set(keys()) == {"anna", "ben"}
    ldap.benutzer["tlehrer"]["status"] = "U"
    lauf.spaeter(1)
    assert len(lauf(heute).pfade("/key/unblock")) == 2


def test_konto_ohne_lehrkraft_rolle_setzt_nicht_aus(lauf, personen, ldap, heute):
    ldap.person("global-admin", rolle="globaladministrator")
    freigabe("f-ad", [heute], ["fi23a"], lehrkraefte=["global-admin"])
    freigabe("f-ohne", [heute], ["fi23b"], lehrkraefte=[])
    lauf(heute)
    lauf.spaeter(1)
    assert lauf(heute).aufrufe == [] and verz()["lk_weg"] == [] and not any(a["gesperrt"] for a in keys().values())


def test_leere_antwort_setzt_nichts_aus(lauf, projekt, ldap, heute):
    lauf(heute)
    for s in ("tlehrer", "anna", "ben"):                      # Klassen kommen noch, aber keine einzige Lehrkraft
        del ldap.benutzer[s]
    lauf.spaeter(1)
    assert lauf(heute).aufrufe == [] and verz()["lk_weg"] == [] and "keine einzige Lehrkraft" in verz()["fehler"]["text"]


def test_projekt_mit_zweiter_lehrkraft_laeuft_weiter(lauf, projekt, ldap, heute):
    ldap.person("mueller", rolle="teacher")
    freigabe(projekt, [heute], ["fi23a"], lehrkraefte=["tlehrer", "mueller"])
    lauf(heute)
    ldap.benutzer["tlehrer"]["status"] = "L"
    lauf.spaeter(1)
    assert lauf(heute).aufrufe == [] and verz()["lk_weg"] == ["tlehrer"]


def test_viele_fehlende_lehrkraefte_beenden_keine_freigaben(lauf, personen, ldap, heute):
    for k in range(7):
        ldap.person(f"lk{k}", rolle="teacher")
        freigabe(f"f-{k}", [heute], ["fi23a"], lehrkraefte=[f"lk{k}"])
    lauf(heute)
    for k in range(7):
        del ldap.benutzer[f"lk{k}"]
    lauf.spaeter(1)
    assert lauf(heute).aufrufe == [] and verz()["zurueckgestellt"]["freigaben"]["anzahl"] == 7
    webdaten(abgleich_anfordern="t1", abgleich_bestaetigt="t1")
    assert len(lauf(heute).pfade("/key/block")) == 2 and verz()["zurueckgestellt"] == {} and len(verz()["lk_weg"]) == 7


# ---------------------------------------------------------------- Übergang laufender p_ki_-Projekte
@pytest.fixture
def altes_projekt(umgebung, personen, ldap, heute):
    """Stand von 1.0.0-rc3: Projekt p_ki_test-3 seit gestern, Team und Keys vorhanden."""
    ldap.gruppe("p_ki_test-3", projekt=True, admins=["tlehrer"], mitglieder=["fi23a", "cem"])
    key = lambda n, gesperrt=False: {"alias": f"p_ki_test-3-{n}", "token": n * 64, "maske": "sk-…" + n, "gesperrt": gesperrt,
                                     "max_budget": 0.5, "models": ["schul-modell", "qwen-test"], "rpm_limit": 10}
    st = {"team_id": "team-alt", "team_gesperrt": False, "modelle": ["schul-modell", "qwen-test"],
          "azubis": {"anna": key("a"), "ben": key("b"), "cem": key("c"), "weg": key("d", True)},
          "info": {"lehrkraefte": ["Vor Tlehrer"], "klassen": ["fi23a"], "angelegt": "2026-12-13"}}
    kigw.json_schreiben(kigw.STATE, {"p_ki_test-3": st, "p_ki_vorbei": {**st, "team_id": "team-vorbei",
                        "info": {**st["info"], "angelegt": "2026-12-01"}}})
    einstellungen(lambda s: s["verteilung"].update(home=False))
    return "p_ki_test-3"


def test_laufendes_projekt_geht_als_freigabe_weiter(lauf, altes_projekt, ldap, heute):
    api = lauf(heute)
    assert len(api.pfade("/key/generate")) == 3 and set(keys()) == {"anna", "ben", "cem"}
    assert api.pfade("/team/block") == [{"team_id": "team-alt"}, {"team_id": "team-vorbei"}]      # alte Keys gelten nicht mehr
    assert [p for p, _ in api.aufrufe].index("/team/block") > max(n for n, (p, _) in enumerate(api.aufrufe) if p == "/key/generate")
    (i, f), = kigw.lade_altprojekte().items()
    assert i == altes_projekt and f["tage"] == ["2026-12-13", "2026-12-14", "2026-12-15"]
    assert f["klassen"] == ["fi23a"] and f["dazu"] == ["cem"] and f["lehrkraefte"] == ["tlehrer"]
    assert state(altes_projekt)["info"]["lehrkraefte"] == ["Vor Tlehrer"]                         # bleibt für die Abrechnung
    ldap.gruppe("p_ki_neu", projekt=True, admins=["tlehrer"], angelegt=heute, mitglieder=["fi23a"])
    lauf.spaeter(24)
    assert lauf(heute).aufrufe == [] and "p_ki_neu" not in kigw.lade_altprojekte()
    assert len(lauf(dt.date(2026, 12, 16)).pfade("/key/block")) == 3


def test_umstieg_von_rc4(lauf, projekt, heute):
    """Freigabe aus 1.0.0-rc4 läuft weiter, die Keys je Freigabe werden durch einen Key je Azubi ersetzt."""
    alt = {"alias": "f-test-1", "key": "sk-alt", "gesperrt": False}
    kigw.json_schreiben(kigw.STATE, {"f-test": {"team_id": "team-alt", "team_gesperrt": False, "azubis": {"anna": alt},
                                                "info": {"titel": "Webprojekt"}}})
    os.makedirs(os.path.join(kigw.KEYDIR, "f-test"))
    open(os.path.join(kigw.KEYDIR, "f-test", "anna.txt"), "w").write("alt")
    webdaten(neue_keys={"f-test": {"anna": {"token": "a" * 64}}}, erhoehungen={"f-test": {}})
    assert lauf(heute).pfade("/team/block") == [{"team_id": "team-alt"}]
    assert "sk-alt" not in open(kigw.STATE).read() and state("f-test")["info"]["titel"] == "Webprojekt"
    assert datei("anna", "f-test") is None and "sk-azubi-" in datei("anna")
    assert lauf(heute).aufrufe == []


def test_uebergang_mit_terminliste_und_kalender(lauf, altes_projekt, heute):
    (open(os.path.join(kigw.TERMINEDIR, "KI-Termine.csv"), "w").write("Projekt;Von;Bis\np_ki_test-3;20.12.2026;\n"))
    webdaten(termine={altes_projekt: ["2026-12-14"]})
    lauf(heute)
    assert keys()["anna"]["tage"] == ["2026-12-14", "2026-12-20"]
    webdaten(freigaben={altes_projekt: {"tage_im_web": True}}, termine={altes_projekt: ["2026-12-21"]})
    lauf(heute)
    assert keys()["anna"]["tage"] == ["2026-12-21"]


def test_uebergang_ohne_linuxmuster_laesst_alles_laufen(lauf, altes_projekt, ldap, heute):
    ldap.kaputt = "weg"
    assert lauf(heute).aufrufe == [("/team/block", {"team_id": "team-vorbei"})]        # alte Keys laufen vorerst weiter
    assert state(altes_projekt)["team_gesperrt"] is False
    ldap.kaputt = None
    lauf.spaeter(0.1)
    api = lauf(heute)
    assert len(api.pfade("/key/generate")) == 3 and api.pfade("/team/block") == [{"team_id": "team-alt"}]


def test_projekt_in_linuxmuster_geloescht(lauf, altes_projekt, ldap, heute):
    lauf(heute)
    del ldap.gruppen[altes_projekt]
    lauf.spaeter(1)
    assert len(lauf(heute).pfade("/key/block")) == 3


# ---------------------------------------------------------------- Lehrkräfte
@pytest.fixture
def lehrkraefte(ldap):
    einstellungen(lambda s: s["lehrkraefte"].update(aktiv=True))
    ldap.person("tlehrer", rolle="teacher")
    ldap.person("mueller", rolle="teacher")
    ldap.person("anna", klasse="fi23a")


def lk_datei(sam):
    p = os.path.join(kigw.KEYDIR, "lehrkraefte", f"{sam}.txt")
    return open(p).read() if os.path.exists(p) else None


def test_lehrkraefte_bekommen_keys_mit_monatsbudget(lauf, lehrkraefte, heute):
    api = lauf(heute)
    keys = api.pfade("/key/generate")
    assert len(keys) == 2 and all(k["budget_duration"] == "1mo" for k in keys)
    assert keys[0]["models"] == ["schul-modell", "qwen-test", "gross"]
    assert "Monatsbudget" in lk_datei("tlehrer") and lk_datei("anna") is None


def test_lehrkraefte_nur_aus_gruppe(lauf, lehrkraefte, ldap, heute):
    ldap.gruppe("ki-lehrkraefte", mitglieder=["mueller"])
    einstellungen(lambda s: s["lehrkraefte"].update(nur_gruppe="ki-lehrkraefte"))
    lauf(heute)
    assert lk_datei("mueller") and lk_datei("tlehrer") is None


def test_gesperrtes_konto_verliert_den_key(lauf, lehrkraefte, ldap, heute):
    lauf(heute)
    ldap.benutzer["mueller"]["status"] = "L"
    lauf.spaeter(1)
    assert len(lauf(heute).pfade("/key/block")) == 1
    assert lk_datei("mueller") is None


def test_viele_fehlende_lehrkraefte_werden_zurueckgestellt(lauf, lehrkraefte, ldap, heute):
    for k in range(8):
        ldap.person(f"lk{k}", rolle="teacher")
    ldap.gruppe("ki-lk", mitglieder=list(ldap.benutzer))
    einstellungen(lambda s: s["lehrkraefte"].update(nur_gruppe="ki-lk"))
    lauf(heute)
    ldap.gruppen["ki-lk"]["mitglieder"].clear()
    lauf.spaeter(1)
    assert lauf(heute).aufrufe == [] and verz()["zurueckgestellt"]["lehrkraefte"]["anzahl"] == 10
    einstellungen(lambda s: s["lehrkraefte"].update(nur_gruppe="gibt-es-nicht"))      # bewusst umgestellt: gilt sofort
    assert len(lauf(heute).pfade("/key/block")) == 10


def test_monatsdeckel_lehrkraefte(lauf, lehrkraefte, heute):
    lauf(heute)
    assert lauf(heute, lk=100.0).pfade("/team/block") == [{"team_id": "team-1"}]


def test_lehrkraefte_abschalten_sperrt_alle(lauf, lehrkraefte, heute):
    lauf(heute)
    einstellungen(lambda s: s["lehrkraefte"].update(aktiv=False))
    assert len(lauf(heute).pfade("/key/block")) == 2
    assert os.listdir(os.path.join(kigw.KEYDIR, "lehrkraefte")) == []


def test_letzter_lauf_fuer_die_systemseite(umgebung, monkeypatch):
    import json
    monkeypatch.setattr(kisync, "main", lambda argv=None: None)
    assert kisync.ein_lauf([]) is True
    assert json.load(open(kigw.LETZTER_LAUF))["ergebnis"] == "ok"

    def kaputt(argv=None):
        raise RuntimeError("LDAP weg")
    monkeypatch.setattr(kisync, "main", kaputt)
    assert kisync.ein_lauf([]) is False
    assert json.load(open(kigw.LETZTER_LAUF))["ergebnis"] == "Fehler: LDAP weg"


# ---------------------------------------------------------------- Abholen im Web statt Home-Laufwerk
def test_ohne_home_kein_klartext_und_keine_dateien(lauf, projekt, heute):
    lauf(heute)                                   # mit Home-Laufwerk: Klartext und Datei
    assert datei("anna") and keys()["anna"]["key"]
    einstellungen(lambda s: s["verteilung"].update(home=False))
    assert lauf(heute).aufrufe == []              # Umstellen ändert nichts an den Keys selbst
    a = keys()["anna"]
    assert "key" not in a and a["token"] == kigw.key_token(f"sk-{a['alias']}") and a["maske"].startswith("sk-…")
    assert datei("anna") is None and "sk-" not in open(kigw.AZUBIS).read().replace("sk-…", "")


def test_neue_installation_ohne_home(lauf, projekt, heute):
    einstellungen(lambda s: s["verteilung"].update(home=None))
    assert kigw.lade_settings()["verteilung"]["home"] is False      # Assistent: Schritt Verteilung nicht erledigt
    lauf(heute)
    assert "key" not in keys()["anna"] and datei("anna") is None
    einstellungen(lambda s: s.update(erledigt=s["erledigt"] + ["verteilung"]) or s["verteilung"].update(home=None))
    assert kigw.lade_settings()["verteilung"]["home"] is True       # bestehende Installation mit Skript


def test_im_web_neu_erzeugter_key_wird_uebernommen(lauf, projekt, ldap, heute):
    lauf(heute)
    neu = {"token": "f" * 64, "maske": "sk-…wxyz"}
    webdaten(neue_keys={"azubis": {"anna": neu, "ben": {"token": "e" * 64}}})
    ldap.benutzer["ben"]["status"] = "L"
    lauf.spaeter(1)
    api = lauf(heute)
    a = keys()["anna"]
    assert a["token"] == "f" * 64 and a["maske"] == "sk-…wxyz" and "key" not in a
    assert "im Gateway abholen" in datei("anna") and "sk-azubi" not in datei("anna")
    assert api.pfade("/key/block") == [{"key": "e" * 64}]          # ben: neuer Key gleich gesperrt
    assert lauf(heute).aufrufe == []
