"""Abgleich linuxmuster -> LiteLLM: Projekttage, Keys, Sperren, Deckel, Zugangsdateien.
linuxmuster und LiteLLM sind nachgebildet (conftest.py)."""
import datetime as dt
import json
import os

import pytest

import kigw
import kisync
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
    """lauf(heute, kosten_tag=0, kosten_woche=0) führt einen kisync-Lauf aus und gibt die LiteLLM-Aufrufe zurück."""
    kosten = {"tag": 0.0, "woche": 0.0, "lk": 0.0}
    monkeypatch.setattr(kigw, "ldap_dienst", lambda S, dienst: ldap)

    def ausgaben(dienst, seit, nur_team=None, ohne_team=None):
        if nur_team:
            return kosten["lk"]
        return kosten["tag"] if seit.date() == dt.date.today() else kosten["woche"]
    monkeypatch.setattr(kigw, "ausgaben_seit", ausgaben)

    def ausfuehren(heute, tag=0.0, woche=0.0, lk=0.0, probelauf=False):
        kosten.update(tag=tag, woche=woche, lk=lk)
        api = FakeLiteLLM()
        monkeypatch.setattr(kisync, "LiteLLM", lambda master, probe: api)
        kisync.main(["--heute", heute.isoformat()] + (["--probelauf"] if probelauf else []))
        return api
    return ausfuehren


def state(projekt):
    return json.load(open(kigw.STATE))[projekt]


def datei(projekt, sam):
    p = os.path.join(kigw.KEYDIR, projekt, f"{sam}.txt")
    return open(p).read() if os.path.exists(p) else None


@pytest.fixture
def projekt(ldap, heute):
    """Projekt p_ki_test-2 (2 Tage ab heute) mit Klasse fi23a (2 Azubis) und einer einzelnen Azubi."""
    ldap.person("tlehrer", rolle="teacher")
    ldap.person("anna", klasse="fi23a")
    ldap.person("ben", klasse="fi23a")
    ldap.person("cem", klasse="fi23b")
    ldap.gruppe("p_ki_test-2", projekt=True, admins=["tlehrer"], angelegt=heute, mitglieder=["fi23a"])
    return "p_ki_test-2"


def test_ohne_abgeschlossene_einrichtung_passiert_nichts(lauf, projekt, heute):
    einstellungen(lambda s: s.update(einrichtung_fertig=False))
    assert lauf(heute).aufrufe == []
    assert not os.path.exists(kigw.STATE)


def test_neues_projekt_bekommt_team_und_keys(lauf, projekt, heute):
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
    assert "https://ki.schule.test/v1" in text and "sk-p_ki_test-2-" in text and "14.12.2026, 15.12.2026" in text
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


def test_termine_aus_dem_kalender_ersetzen_die_laufzeit(lauf, projekt, heute):
    spaeter = heute + dt.timedelta(days=7)
    kigw.json_schreiben(kigw.WEBDATA, {"termine": {projekt: [spaeter.isoformat()]}})
    api = lauf(heute)
    assert api.pfade("/team/unblock") == [] and len(api.pfade("/key/generate")) == 2
    assert lauf(spaeter).pfade("/team/unblock") == [{"team_id": "team-1"}]


def test_terminliste_vom_server(lauf, projekt, heute):
    (open(os.path.join(kigw.TERMINEDIR, "KI-Termine.csv"), "w")
     .write(f"Projekt;Von;Bis\n{projekt};{(heute + dt.timedelta(days=3)):%d.%m.%Y};\n"))
    assert lauf(heute).pfade("/team/unblock") == []
    assert lauf(heute + dt.timedelta(days=3)).pfade("/team/unblock") == [{"team_id": "team-1"}]


def test_azubi_verlaesst_projekt_key_gesperrt_und_datei_weg(lauf, projekt, ldap, heute):
    lauf(heute)
    ldap.gruppen["fi23a"]["mitglieder"].discard("ben")
    api = lauf(heute)
    (block,) = api.pfade("/key/block")
    assert block["key"] == state(projekt)["azubis"]["ben"]["token"] == kigw.key_token(state(projekt)["azubis"]["ben"]["key"])
    assert datei(projekt, "ben") is None and datei(projekt, "anna")
    ldap.gruppen["fi23a"]["mitglieder"].add("ben")
    assert lauf(heute).pfade("/key/unblock") == [block]


def test_projekt_in_linuxmuster_geloescht(lauf, projekt, ldap, heute):
    lauf(heute)
    del ldap.gruppen[projekt]
    api = lauf(heute)
    assert len(api.pfade("/key/block")) == 2 and api.pfade("/team/block") == [{"team_id": "team-1"}]
    assert os.listdir(os.path.join(kigw.KEYDIR, projekt)) == []


def test_projekte_ohne_praefix_werden_ignoriert(lauf, ldap, heute):
    ldap.person("anna", klasse="fi23a")
    ldap.gruppe("p_mathe", projekt=True, admins=[], angelegt=heute, mitglieder=["fi23a"])
    ldap.gruppe("p_kifi", projekt=True, admins=[], angelegt=heute, mitglieder=["fi23a"])
    assert lauf(heute).aufrufe == []


def test_unsichere_projektnamen_werden_ignoriert(lauf, ldap, heute):
    ldap.person("anna", klasse="fi23a")
    ldap.gruppe("p_ki_../../etc", projekt=True, admins=[], angelegt=heute, mitglieder=["fi23a"])
    assert lauf(heute).aufrufe == []
    assert os.listdir(kigw.KEYDIR) == ["lehrkraefte"]


def test_tagesdeckel_der_schule_sperrt_alle_projekte(lauf, projekt, heute):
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
    kigw.json_schreiben(kigw.WEBDATA, {"erhoehungen": {projekt: {"anna": {"datum": heute.isoformat(), "budget": 1.0}}}})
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


def test_abrechnungsinfo_bleibt_nach_dem_loeschen(lauf, projekt, ldap, heute):
    lauf(heute)
    del ldap.gruppen[projekt]
    lauf(heute)
    info = state(projekt)["info"]
    assert info["klassen"] == ["fi23a"] and info["lehrkraefte"] == ["Vor Tlehrer"]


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
    assert len(lauf(heute).pfade("/key/block")) == 1
    assert lk_datei("mueller") is None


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
    kigw.json_schreiben(kigw.WEBDATA, {"neue_keys": {projekt: {"anna": neu, "ben": {"token": "e" * 64}}}})
    ldap.gruppen["fi23a"]["mitglieder"].discard("ben")
    api = lauf(heute)
    a = state(projekt)["azubis"]["anna"]
    assert a["token"] == "f" * 64 and a["maske"] == "sk-…wxyz" and "key" not in a
    assert "im Gateway abholen" in datei(projekt, "anna") and "sk-p_ki" not in datei(projekt, "anna")
    assert api.pfade("/key/block") == [{"key": "e" * 64}]          # ben: neuer Key gleich gesperrt
    assert lauf(heute).aufrufe == []
