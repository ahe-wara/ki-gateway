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
                            "klassen": list(klassen), "dazu": list(dazu), "ohne": list(ohne), **mehr}},
             termine={i: [t.isoformat() for t in tage]})
    return i


def state(projekt):
    return json.load(open(kigw.STATE))[projekt]


def datei(projekt, sam):
    p = os.path.join(kigw.KEYDIR, projekt, f"{sam}.txt")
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


def test_neue_freigabe_bekommt_team_und_keys(lauf, projekt, heute):
    api = lauf(heute)
    (team,) = api.pfade("/team/new")
    assert team["team_alias"] == projekt and team["models"] == ["schul-modell", "qwen-test"]
    keys = api.pfade("/key/generate")
    assert len(keys) == 2
    for k in keys:
        assert k["max_budget"] == 0.5 and k["budget_duration"] == "1d" and k["rpm_limit"] == 10
        assert k["models"] == ["schul-modell", "qwen-test"] and k["team_id"] == "team-1"
        assert "anna" not in k["key_alias"] and "ben" not in k["key_alias"]      # Anbieter sieht keine Namen
    assert api.pfade("/team/unblock") == [{"team_id": "team-1"}]
    text = datei(projekt, "anna")
    assert "https://ki.schule.test/v1" in text and "sk-f-test-" in text and "Webprojekt" in text and "14.12.2026, 15.12.2026" in text
    assert oct(os.stat(os.path.join(kigw.KEYDIR, projekt, "anna.txt")).st_mode & 0o777) == "0o640"
    assert datei(projekt, "cem") is None


def test_zweiter_lauf_aendert_nichts(lauf, projekt, heute):
    lauf(heute)
    assert lauf(heute).aufrufe == []


def test_nach_der_laufzeit_wird_gesperrt(lauf, projekt, heute):
    lauf(heute)
    assert lauf(heute + dt.timedelta(days=1)).aufrufe == []
    api = lauf(heute + dt.timedelta(days=2))
    assert api.pfade("/team/block") == [{"team_id": "team-1"}]
    assert state(projekt)["team_gesperrt"] is True


def test_neue_tage_im_kalender_geben_wieder_frei(lauf, projekt, heute):
    spaeter = heute + dt.timedelta(days=7)
    lauf(heute)
    webdaten(termine={projekt: [spaeter.isoformat()]})
    assert lauf(heute).pfade("/team/block") == [{"team_id": "team-1"}]
    assert lauf(spaeter).pfade("/team/unblock") == [{"team_id": "team-1"}]


def test_azubi_abwaehlen_und_wieder_dazu(lauf, projekt, ldap, heute):
    lauf(heute)
    webdaten(freigaben={projekt: {"titel": "x", "klassen": ["fi23a"], "ohne": ["ben"]}})
    api = lauf(heute)
    (block,) = api.pfade("/key/block")
    assert block["key"] == state(projekt)["azubis"]["ben"]["token"] == kigw.key_token(state(projekt)["azubis"]["ben"]["key"])
    assert datei(projekt, "ben") is None and datei(projekt, "anna")
    webdaten(freigaben={projekt: {"titel": "x", "klassen": ["fi23a"]}})
    assert lauf(heute).pfade("/key/unblock") == [block] and ldap.filter == []


def test_mehrere_klassen_und_einzelne_azubis(lauf, personen, ldap, heute):
    ldap.person("dora", klasse="fi23c")
    ldap.person("emil", klasse="fi23c")
    lauf(heute)
    freigabe("f-ag", [heute], ["fi23a", "fi23b"], dazu=["dora"], ohne=["ben"], budget=1.5)
    api = lauf(heute)
    assert set(state("f-ag")["azubis"]) == {"anna", "cem", "dora"}
    assert {k["max_budget"] for k in api.pfade("/key/generate")} == {1.5}
    assert state("f-ag")["info"] == {"titel": "Webprojekt", "lehrkraefte": ["Vor Tlehrer"],
                                     "klassen": ["fi23a", "fi23b", "fi23c"]}
    assert "1,50 Euro" in datei("f-ag", "dora")


def test_budget_hoechstens_bis_zur_obergrenze(lauf, personen, heute):
    freigabe("f-x", [heute], ["fi23a"], budget=99)
    assert {k["max_budget"] for k in lauf(heute).pfade("/key/generate")} == {4.0}


def test_unsichere_kennung_wird_ignoriert(lauf, personen, heute):
    freigabe("f-../../etc", [heute], ["fi23a"])
    assert lauf(heute).aufrufe == []
    assert os.listdir(kigw.KEYDIR) == ["lehrkraefte"]


def test_tagesdeckel_der_schule_sperrt_alle_freigaben(lauf, projekt, heute):
    lauf(heute)
    api = lauf(heute, tag=15.0, woche=15.0)
    assert api.pfade("/team/block") == [{"team_id": "team-1"}]
    d = json.load(open(kigw.DECKEL))
    assert "Tagesdeckel" in d["gesperrt"]
    assert lauf(heute, tag=1.0, woche=1.0).pfade("/team/unblock") == [{"team_id": "team-1"}]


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
    webdaten(erhoehungen={projekt: {"anna": {"datum": heute.isoformat(), "budget": 1.0}}})
    api = lauf(heute)
    (upd,) = api.pfade("/key/update")
    assert upd["max_budget"] == 1.0 and upd["key"] == state(projekt)["azubis"]["anna"]["token"]
    (upd,) = lauf(heute + dt.timedelta(days=1)).pfade("/key/update")
    assert upd["max_budget"] == 0.5


def test_geaenderte_einstellungen_werden_auf_bestehende_keys_uebertragen(lauf, projekt, heute):
    lauf(heute)
    einstellungen(lambda s: (s["azubis"].update(rpm=5), s["modelle"][1].update(azubis=True)))
    api = lauf(heute)
    assert api.pfade("/team/update") == [{"team_id": "team-1", "models": ["schul-modell", "qwen-test", "gross"]}]
    assert {u["rpm_limit"] for u in api.pfade("/key/update")} == {5}
    assert "gross" in datei(projekt, "anna")


def test_probelauf_aendert_nichts(lauf, projekt, heute):
    api = lauf(heute, probelauf=True)
    assert api.aufrufe                                   # zeigt an, was passieren würde
    assert not os.path.exists(kigw.STATE) and not os.path.exists(os.path.join(kigw.KEYDIR, projekt))


def test_abrechnungsinfo_bleibt_nach_dem_ende(lauf, projekt, heute):
    lauf(heute)
    lauf(heute + dt.timedelta(days=9))
    info = state(projekt)["info"]
    assert info == {"titel": "Webprojekt", "klassen": ["fi23a"], "lehrkraefte": ["Vor Tlehrer"]}
    assert verz()["azubis"] == {} and os.listdir(os.path.join(kigw.KEYDIR, projekt)) == []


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
    assert len(ldap.filter) == 2 and not any("AdminClass" in f for f in ldap.filter)      # stündlich nur Konten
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
    assert len(lauf(heute).pfade("/key/generate")) == 1 and "cem" in state(projekt)["azubis"]


@pytest.mark.parametrize("aenderung", [{"status": "L"}, {"uac": 514}, None])
def test_gesperrtes_oder_geloeschtes_konto(lauf, projekt, ldap, heute, aenderung):
    lauf(heute)
    ldap.benutzer["ben"].update(aenderung) if aenderung else ldap.benutzer.pop("ben")
    lauf.spaeter(1)
    assert lauf(heute).pfade("/key/block") == [{"key": state(projekt)["azubis"]["ben"]["token"]}]
    ldap.person("ben", klasse="fi23a")
    lauf.spaeter(1)
    assert len(lauf(heute).pfade("/key/unblock")) == 1


@pytest.mark.parametrize("art", ["weg", "leer", "fehler"])
def test_linuxmuster_gestoert_sperrt_niemanden(lauf, projekt, ldap, heute, art):
    lauf(heute)
    ldap.kaputt = art
    lauf.spaeter(24)
    assert lauf(heute).aufrufe == []
    assert verz()["fehler"]["seit"] == "15.12.2026 08:00" and len(verz()["azubis"]) == 2
    assert lauf(heute).aufrufe == [] and ldap.filter == []    # erst nach fünf Minuten wieder versuchen
    assert lauf(heute + dt.timedelta(days=2)).pfade("/team/block")       # Tage gelten auch ohne linuxmuster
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
    assert state(projekt)["heute"]["grund"] == "beendet"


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
    assert lauf(heute).aufrufe == [] and "geladen" in state("f-x")["heute"]["grund"]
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


def test_klassenwechsel(lauf, projekt, ldap, heute):
    freigabe("f-b", [heute], ["fi23b"])
    freigabe("f-einzeln", [heute], [], dazu=["ben"])
    lauf(heute)
    ldap.benutzer["ben"]["klasse"] = "fi23b"
    lauf.spaeter(24)
    api = lauf(heute)
    assert api.pfade("/key/block") == [{"key": state(projekt)["azubis"]["ben"]["token"]}]
    assert [k["metadata"]["projekt"] for k in api.pfade("/key/generate")] == ["f-b"]
    assert state("f-einzeln")["azubis"]["ben"]["gesperrt"] is False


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
    vorher = state(altes_projekt)["azubis"]
    api = lauf(heute)
    assert api.aufrufe == [("/team/block", {"team_id": "team-vorbei"})]       # gleiche Keys, gleiches Team
    assert state(altes_projekt)["azubis"] == vorher and state(altes_projekt)["team_id"] == "team-alt"
    (i, f), = kigw.lade_altprojekte().items()
    assert i == altes_projekt and f["tage"] == ["2026-12-13", "2026-12-14", "2026-12-15"]
    assert f["klassen"] == ["fi23a"] and f["dazu"] == ["cem"] and f["lehrkraefte"] == ["tlehrer"]
    assert state(altes_projekt)["info"]["titel"] == altes_projekt
    ldap.gruppe("p_ki_neu", projekt=True, admins=["tlehrer"], angelegt=heute, mitglieder=["fi23a"])
    lauf.spaeter(24)
    assert lauf(heute).aufrufe == [] and "p_ki_neu" not in json.load(open(kigw.STATE))
    assert lauf(dt.date(2026, 12, 16)).pfade("/team/block") == [{"team_id": "team-alt"}]
    assert set(state(altes_projekt)["azubis"]) == {"anna", "ben", "cem", "weg"}


def test_uebergang_mit_terminliste_und_kalender(lauf, altes_projekt, heute):
    (open(os.path.join(kigw.TERMINEDIR, "KI-Termine.csv"), "w").write("Projekt;Von;Bis\np_ki_test-3;20.12.2026;\n"))
    webdaten(termine={altes_projekt: ["2026-12-14"]})
    lauf(heute)
    assert state(altes_projekt)["tage"] == ["2026-12-14", "2026-12-20"]
    webdaten(freigaben={altes_projekt: {"tage_im_web": True}}, termine={altes_projekt: ["2026-12-21"]})
    lauf(heute)
    assert state(altes_projekt)["tage"] == ["2026-12-21"]


def test_uebergang_ohne_linuxmuster_laesst_alles_laufen(lauf, altes_projekt, ldap, heute):
    ldap.kaputt = "weg"
    assert lauf(heute).pfade("/key/block") == []
    assert state(altes_projekt)["team_gesperrt"] is False and state(altes_projekt)["heute"]["aktiv"] is True
    ldap.kaputt = None
    lauf.spaeter(0.1)
    assert lauf(heute).aufrufe == [] and kigw.lade_altprojekte()[altes_projekt]["klassen"] == ["fi23a"]


def test_projekt_in_linuxmuster_geloescht(lauf, altes_projekt, ldap, heute):
    lauf(heute)
    del ldap.gruppen[altes_projekt]
    lauf.spaeter(1)
    assert lauf(heute).pfade("/team/block") == [{"team_id": "team-alt"}]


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
    assert datei(projekt, "anna") and state(projekt)["azubis"]["anna"]["key"]
    einstellungen(lambda s: s["verteilung"].update(home=False))
    assert lauf(heute).aufrufe == []              # Umstellen ändert nichts an den Keys selbst
    a = state(projekt)["azubis"]["anna"]
    assert "key" not in a and a["token"] == kigw.key_token(f"sk-{a['alias']}") and a["maske"].startswith("sk-…")
    assert datei(projekt, "anna") is None and "sk-" not in open(kigw.STATE).read().replace("sk-…", "")
    assert state(projekt)["heute"]["aktiv"] is True and state(projekt)["tage"][0] == heute.isoformat()


def test_neue_installation_ohne_home(lauf, projekt, heute):
    einstellungen(lambda s: s["verteilung"].update(home=None))
    assert kigw.lade_settings()["verteilung"]["home"] is False      # Assistent: Schritt Verteilung nicht erledigt
    lauf(heute)
    assert "key" not in state(projekt)["azubis"]["anna"] and datei(projekt, "anna") is None
    einstellungen(lambda s: s.update(erledigt=s["erledigt"] + ["verteilung"]) or s["verteilung"].update(home=None))
    assert kigw.lade_settings()["verteilung"]["home"] is True       # bestehende Installation mit Skript


def test_im_web_neu_erzeugter_key_wird_uebernommen(lauf, projekt, ldap, heute):
    lauf(heute)
    neu = {"token": "f" * 64, "maske": "sk-…wxyz"}
    webdaten(neue_keys={projekt: {"anna": neu, "ben": {"token": "e" * 64}}})
    ldap.benutzer["ben"]["status"] = "L"
    lauf.spaeter(1)
    api = lauf(heute)
    a = state(projekt)["azubis"]["anna"]
    assert a["token"] == "f" * 64 and a["maske"] == "sk-…wxyz" and "key" not in a
    assert "im Gateway abholen" in datei(projekt, "anna") and "sk-f-test" not in datei(projekt, "anna")
    assert api.pfade("/key/block") == [{"key": "e" * 64}]          # ben: neuer Key gleich gesperrt
    assert lauf(heute).aufrufe == []
