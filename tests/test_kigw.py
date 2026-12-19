"""Gemeinsames Modul: Prüfung von Eingaben, Versionen, Einstellungen und Umstellung alter Versionen."""
import json

import pytest

import kigw
from conftest import einstellungen


@pytest.mark.parametrize("klein, gross", [
    ("0.9.0", "0.9.1"), ("0.9.9", "0.10.0"), ("0.10.0", "1.0.0"), ("1.0.0-rc1", "1.0.0"),
    ("1.0.0-rc1", "1.0.0-rc2"), ("1.0.0", "1.0.1"), ("1.9", "1.10.0"),
])
def test_versionen_werden_richtig_verglichen(klein, gross):
    assert kigw.versionsschluessel(klein) < kigw.versionsschluessel(gross)


def test_gleiche_version_ist_gleich():
    assert kigw.versionsschluessel("1.0") == kigw.versionsschluessel("1.0.0")


@pytest.mark.parametrize("host, ok", [
    ("ki.schule.de", True), ("gateway", True), ("10.0.0.6", True), ("xn--mnchen-3ya.de", True),
    ("ki schule.de", False), ("ki.schule.de {", False), ("ki.schule.de\nimport x", False), ("-ki.de", False),
    ("", False), ("a" * 300, False),
])
def test_hostnamen(host, ok):
    assert bool(kigw.gueltiger_host(host)) == ok


@pytest.mark.parametrize("url, ok", [
    ("https://api.deutschlandgpt.de/v2", True), ("https://api.mistral.ai/v1", True),
    ("http://10.0.0.254:11434/v1", True), ("http://ki-server:8000/v1", True), ("http://ollama.lan/v1", True),
    ("http://api.anbieter.de/v1", False),          # öffentlicher Anbieter nur mit HTTPS
    ("https://api.x.de/v1?x=1", False), ("https://api.x.de/v1\nfoo", False), ("ftp://x.de", False), ("", False),
])
def test_api_adressen(url, ok):
    assert kigw.gueltige_base(url) == ok


@pytest.mark.parametrize("name, ok", [
    ("p_ki_hausmesse-3", True), ("tlehrer", True), ("../etc", False), ("a b", False), ("x;rm", False),
    ("*", False), ("a)(cn=*", False), ("", False),
])
def test_namen_fuer_ordner_und_ldap(name, ok):
    assert bool(kigw.NAME_RE.match(name)) == ok


@pytest.mark.parametrize("modell, ok", [
    ("qwen3.8-27b", True), ("gemma4:12b", True), ("hf.co/unsloth/gemma-4-12b-it-GGUF:UD-Q4_K_XL", True),
    ("claude-sonnet-5@20260101", True), ("modell\nx", False), ('a"b', False), ("a b", False), ("-x", False),
])
def test_modellnamen(modell, ok):
    assert bool(kigw.MODELL_RE.match(modell)) == ok


def test_domain_aus_basedn():
    assert kigw.domain("DC=linuxmuster,DC=lan") == "linuxmuster.lan"
    assert kigw.domain("OU=x, dc=schule,DC=de") == "schule.de"


def test_umstellung_von_version_1_0(umgebung):
    alt = {"einrichtung_fertig": True, "erledigt": ["linuxmuster", "deutschlandgpt", "rollen"],
           "dgpt": {"api_base": "https://api.deutschlandgpt.de/v2", "key_gesetzt": True,
                    "verfuegbar": ["a", "b", "c"], "modelle_azubis": ["a"], "modelle_lehrkraefte": ["a", "b"],
                    "standardmodell": "a"}}
    json.dump(alt, open(kigw.SETTINGS, "w"))
    S = kigw.lade_settings()
    assert "dgpt" not in S
    (a,) = S["anbieter"]
    assert a["id"] == "dgpt" and a["kosten_vom_anbieter"] and a["avv"] and a["verfuegbar"] == ["a", "b", "c"]
    assert {(m["modell"], m["azubis"], m["lehrkraefte"]) for m in S["modelle"]} == {("a", True, True),
                                                                                   ("b", False, True)}
    assert S["standardmodell"] == "dgpt/a"
    assert "modelle" in S["erledigt"] and "deutschlandgpt" not in S["erledigt"]
    # beim nächsten Speichern steht die neue Form in der Datei
    einstellungen(lambda s: None)
    d = json.load(open(kigw.SETTINGS))
    assert "dgpt" not in d and d["anbieter"][0]["id"] == "dgpt"


def test_umstellung_ohne_key_legt_keinen_anbieter_an(umgebung):
    json.dump({"dgpt": {"key_gesetzt": False, "api_base": "https://x.de/v2"}}, open(kigw.SETTINGS, "w"))
    assert kigw.lade_settings()["anbieter"] == []


def test_fehlende_einstellungen_kommen_aus_den_voreinstellungen(umgebung):
    json.dump({"azubis": {"tagesbudget": 2.0}}, open(kigw.SETTINGS, "w"))
    S = kigw.lade_settings()
    assert S["azubis"]["tagesbudget"] == 2.0
    assert S["azubis"]["rpm"] == kigw.STANDARD["azubis"]["rpm"]
    assert S["https"]["modus"] == "intern"


def test_modellnamen_fuer_keys(umgebung):
    S = kigw.lade_settings()
    assert kigw.modellnamen(S, "azubis") == ["schul-modell", "qwen-test"]
    assert kigw.modellnamen(S, "lehrkraefte") == ["schul-modell", "qwen-test", "gross"]
    S["standardmodell"] = ""
    assert kigw.modellnamen(S, "azubis") == ["qwen-test"]


def test_einstellungen_werden_nicht_fuer_alle_lesbar_gespeichert(umgebung):
    import os
    einstellungen(lambda s: s["azubis"].update(rpm=7))
    assert oct(os.stat(kigw.SETTINGS).st_mode & 0o777) == "0o640"
    assert kigw.lade_settings()["azubis"]["rpm"] == 7


@pytest.mark.parametrize("heute, monate, grenze", [
    ("2026-12-18", 3, "2026-09-01"), ("2026-12-01", 12, "2025-12-01"), ("2027-01-05", 2, "2026-11-01"),
    ("2027-03-31", 14, "2026-01-01"),
])
def test_loeschgrenze(heute, monate, grenze):
    import datetime as dt
    assert kigw.loeschgrenze(monate, dt.date.fromisoformat(heute)) == dt.date.fromisoformat(grenze)


def test_archivierter_monat_kommt_nicht_aus_der_datenbank(umgebung, monkeypatch):
    import datetime as dt
    zeile = {"projekt": "p_ki_alt", "kosten": 1.5, "anfragen": 3}
    import os
    os.makedirs(kigw.ARCHIVDIR, exist_ok=True)
    json.dump({"2026-01": [zeile]}, open(kigw.ARCHIV, "w"))
    monkeypatch.setattr(kigw, "sql", lambda *a: pytest.fail("Datenbank abgefragt"))
    assert kigw.monatsabrechnung("kiweb", dt.date(2026, 1, 1)) == [zeile]


# ---------------------------------------------------------------- Abrechnung nach Klasse, Lehrkraft und Erhöhung
@pytest.mark.parametrize("kosten, anteile", [
    (0.0, [0, 0, 0]), (0.3, [0.3, 0, 0]), (0.8, [0.5, 0.3, 0]), (1.2, [0.5, 0.5, 0.2]), (1.6, [0.5, 0.5, 0.6])])
def test_kosten_aufteilen(kosten, anteile):
    erg = kigw.aufteilen(kosten, 0.5, [["Petra", 0.5], ["Max", 0.5]])
    assert erg == pytest.approx(anteile) and sum(erg) == pytest.approx(kosten)
    assert kigw.aufteilen(kosten, 0.5, []) == [kosten]


def test_abrechnung_nach_lehrkraft(umgebung, monkeypatch):
    import datetime as dt
    tag, frueher = dt.date(2026, 12, 14), dt.date(2026, 12, 10)
    kigw.json_schreiben(kigw.tagebuch_pfad(tag), {"2026-12-14": {
        "f": {"f-1": ["Web", "Theo Lehrer"]},
        "a": {"azubi-1": ["fi23a", "f-1", 0.5], "azubi-2": ["fi23a", "f-1", 0.5], "azubi-3": ["fi23b", "f-1", 0.5]},
        "e": {"azubi-1": [["Petra Beispiel", 0.5]], "azubi-2": [["Petra Beispiel", 0.5]]}}})
    kigw.json_schreiben(kigw.STATE, {"f-alt": {"team_id": "t-alt", "info": {"titel": "Alt", "lehrkraefte": ["Max"],
                                                                           "klassen": ["fi23a"]}}})
    monkeypatch.setattr(kigw, "sql", lambda *a: [
        ("t-az", "Azubis", "azubi-1", tag, 4, 100, 0.9), ("t-az", "Azubis", "azubi-2", tag, 1, 10, 0.2),
        ("t-alt", "f-alt", "f-alt-1", frueher, 2, 20, 0.1), ("t-lk", "Lehrkräfte", "lehrkraefte-1", tag, 3, 30, 0.3),
        ("", "", "azubi-1", frueher, 1, 5, 0.05)])
    erg = kigw.monatsabrechnung("kiweb", dt.date(2026, 12, 1))
    kurz = {(p["klassen"], p["lehrkraefte"], p["projekt"]): (p["azubis"], p["anfragen"], round(p["kosten"], 4), p.get("budget"))
            for p in erg}
    assert kurz == {("fi23a", "Theo Lehrer", "Web"): (2, 5, 0.7, 1.0), ("fi23a", "Petra Beispiel", "Web"): (1, 0, 0.4, 1.0),
                    ("fi23b", "Theo Lehrer", "Web"): (0, 0, 0, 0.5), ("fi23a", "Max", "Alt"): (1, 2, 0.1, None),
                    ("", "", "Lehrkräfte"): (1, 3, 0.3, None), ("", "", "ohne Freigabe (IT, Tests)"): (1, 1, 0.05, None)}
    assert sum(p["kosten"] for p in erg) == pytest.approx(0.9 + 0.2 + 0.1 + 0.3 + 0.05)      # Summe stimmt immer
    (petra,) = [p for p in erg if p["lehrkraefte"] == "Petra Beispiel"]
    (e,) = petra["einzeln"]
    assert (e["tag"], e["aktion"], e["azubis"], e["budget"], round(e["kosten"], 4)) == ("2026-12-14", "erhöht", 2, 1.0, 0.4)
    assert "azubi-" not in json.dumps(erg)                    # auch keine Pseudonyme im Archiv
