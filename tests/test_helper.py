"""Root-Dienst: erzeugte LiteLLM-Konfiguration, Caddyfile und Keys der Anbieter in .env."""
import json


import pytest

import helper
import kigw
from conftest import einstellungen


def config(S=None):
    text = helper.litellm_config(S or kigw.lade_settings())
    assert text.startswith("# erzeugt von KI-Gateway")
    return json.loads(text.split("\n", 1)[1])


def modell(cfg, name):
    return next(m["litellm_params"] for m in cfg["model_list"] if m["model_name"] == name)


def test_anbieter_meldet_kosten_dann_keine_eigenen_preise(umgebung):
    cfg = config()
    p = modell(cfg, "qwen-test")
    assert p == {"api_key": "os.environ/ANBIETER_DGPT_KEY", "model": "openai/qwen-test",
                 "api_base": "https://api.deutschlandgpt.de/v2"}
    assert modell(cfg, "schul-modell")["model"] == "openai/qwen-test"
    assert {m["model_name"] for m in cfg["model_list"]} == {"qwen-test", "gross", "schul-modell"}


def test_keys_stehen_nie_in_der_konfiguration(umgebung):
    text = helper.litellm_config(kigw.lade_settings())
    assert "sk-" not in text and "os.environ/ANBIETER_DGPT_KEY" in text
    assert '"master_key": "os.environ/LITELLM_MASTER_KEY"' in text


def test_keine_inhalte_in_der_datenbank(umgebung):
    assert config()["general_settings"]["store_prompts_in_spend_logs"] is False


def test_eigene_preise_in_euro_pro_million_tokens(umgebung):
    def setzen(s):
        s["anbieter"].append({"id": "mistral", "name": "Mistral", "art": "openai", "api_base": "https://api.mistral.ai/v1",
                              "api_version": "", "key_gesetzt": True, "kosten_vom_anbieter": False, "avv": True,
                              "verfuegbar": ["mistral-small"], "von_hand": []})
        s["modelle"].append({"anbieter": "mistral", "modell": "mistral-small", "azubis": True, "lehrkraefte": False,
                             "preis_ein": 0.2, "preis_aus": 0.6})
    einstellungen(setzen)
    p = modell(config(), "mistral-small")
    assert p["api_key"] == "os.environ/ANBIETER_MISTRAL_KEY"
    assert p["input_cost_per_token"] == pytest.approx(0.2e-6)
    assert p["output_cost_per_token"] == pytest.approx(0.6e-6)


def test_lokaler_server_ohne_key(umgebung):
    def setzen(s):
        s["anbieter"].append({"id": "lokal", "name": "KI-Server", "art": "openai", "api_base": "http://10.0.0.254:11434/v1",
                              "api_version": "", "key_gesetzt": False, "kosten_vom_anbieter": False, "avv": True,
                              "verfuegbar": ["gemma4:12b"], "von_hand": []})
        s["modelle"].append({"anbieter": "lokal", "modell": "gemma4:12b", "azubis": False, "lehrkraefte": True,
                             "preis_ein": 0, "preis_aus": 0})
    einstellungen(setzen)
    p = modell(config(), "gemma4:12b")
    assert p["api_key"] == "keiner" and p["input_cost_per_token"] == 0


def test_anthropic_und_azure(umgebung):
    def setzen(s):
        s["anbieter"] += [
            {"id": "anthropic", "name": "Anthropic", "art": "anthropic", "api_base": "https://api.anthropic.com",
             "api_version": "", "key_gesetzt": True, "kosten_vom_anbieter": False, "avv": True, "verfuegbar": ["c1"],
             "von_hand": []},
            {"id": "azure", "name": "Azure", "art": "azure", "api_base": "https://schule.openai.azure.com",
             "api_version": "2024-10-21", "key_gesetzt": True, "kosten_vom_anbieter": False, "avv": True,
             "verfuegbar": [], "von_hand": ["gpt-deploy"]}]
        s["modelle"] += [{"anbieter": "anthropic", "modell": "c1", "azubis": False, "lehrkraefte": True,
                          "preis_ein": 3, "preis_aus": 15},
                         {"anbieter": "azure", "modell": "gpt-deploy", "azubis": False, "lehrkraefte": True,
                          "preis_ein": 1, "preis_aus": 4}]
    einstellungen(setzen)
    cfg = config()
    assert modell(cfg, "c1")["model"] == "anthropic/c1" and "api_base" not in modell(cfg, "c1")
    az = modell(cfg, "gpt-deploy")
    assert az["model"] == "azure/gpt-deploy" and az["api_version"] == "2024-10-21"


def test_ausweichmodell(umgebung):
    einstellungen(lambda s: s.update(ausweichmodell="dgpt/gross"))
    assert config()["router_settings"] == {"fallbacks": [{"schul-modell": ["gross"]}]}
    einstellungen(lambda s: s.update(ausweichmodell=""))
    assert "router_settings" not in config()


def test_nicht_freigegebene_und_ungueltige_modelle_fehlen(umgebung):
    def setzen(s):
        s["modelle"].append({"anbieter": "dgpt", "modell": "nicht-frei", "azubis": False, "lehrkraefte": False})
        s["modelle"].append({"anbieter": "gibtsnicht", "modell": "x", "azubis": True, "lehrkraefte": True})
        s["modelle"].append({"anbieter": "dgpt", "modell": 'bös"e', "azubis": True, "lehrkraefte": True})
    einstellungen(setzen)
    namen = {m["model_name"] for m in config()["model_list"]}
    assert namen == {"qwen-test", "gross", "schul-modell"}


def test_anbieter_mit_unsicherer_adresse_wird_ausgelassen(umgebung):
    einstellungen(lambda s: s["anbieter"][0].update(api_base="http://api.deutschlandgpt.de/v2"))
    assert config()["model_list"] == []


# ---------------------------------------------------------------- Caddy
@pytest.fixture
def caddy(umgebung, monkeypatch):
    monkeypatch.setattr(helper, "eigene_ips", lambda: ["10.0.0.6"])
    monkeypatch.setattr(helper, "TLS_DIR", str(umgebung / "tls"))

    def erzeugen(**https):
        einstellungen(lambda s: s["https"].update(https))
        return helper.caddyfile(kigw.lade_settings())
    return erzeugen


def test_caddy_selbst_signiert(caddy):
    c = caddy(hostname="ki.schule.test", modus="intern")
    assert "ki.schule.test {\n\ttls internal\n\timport ki\n}" in c
    assert "https://10.0.0.6, https://localhost {" in c
    assert "handle /v1/* {" in c and "reverse_proxy litellm:4000" in c and "reverse_proxy web:8080" in c
    assert "trusted_proxies" not in c


def test_caddy_lets_encrypt(caddy):
    c = caddy(hostname="ki.schule.de", modus="letsencrypt", email="it@schule.de")
    assert "ki.schule.de {\n\n\timport ki\n}" in c
    assert "\temail it@schule.de" in c


def test_caddy_eigenes_zertifikat_fehlt_dann_intern(caddy):
    assert "ki.schule.de {\n\ttls internal" in caddy(hostname="ki.schule.de", modus="eigen")


def test_caddy_ip_als_hostname_immer_intern(caddy):
    c = caddy(hostname="10.0.0.6", modus="letsencrypt", email="it@schule.de")
    assert "email" not in c and "https://10.0.0.6, https://localhost {\n\ttls internal" in c


def test_caddy_hinter_reverse_proxy(caddy):
    c = caddy(hostname="ki.schule.de", modus="proxy", proxy_ips="10.0.0.254, 192.168.1.0/24 boese{x}")
    assert c.count("trusted_proxies 10.0.0.254 192.168.1.0/24\n") == 2
    assert "boese" not in c and "ki.schule.de {\n\ttls internal" in c


def test_caddy_lehnt_unsicheren_hostnamen_ab(caddy):
    with pytest.raises(kigw.Fehler):
        caddy(hostname="ki.de {\n}\nevil.de", modus="intern")


# ---------------------------------------------------------------- Keys der Anbieter
def test_env_alter_key_wird_uebernommen_und_fremde_geloescht(umgebung, monkeypatch):
    env = umgebung / ".env"
    env.write_text("LITELLM_MASTER_KEY=sk-m\nDGPT_API_KEY=sk-alt\nANBIETER_WEG_KEY=sk-weg\n")
    monkeypatch.setattr(helper, "ENV", str(env))
    monkeypatch.setattr(helper.os, "chown", lambda *a: None)
    assert helper.env_abgleichen(kigw.lade_settings()) is True
    assert helper.lese_env() == {"LITELLM_MASTER_KEY": "sk-m", "ANBIETER_DGPT_KEY": "sk-alt"}
    assert oct(env.stat().st_mode & 0o777) == "0o600"
    assert helper.env_abgleichen(kigw.lade_settings()) is False      # nichts mehr zu tun


@pytest.mark.parametrize("wert", ["", "a\nb", "a\rb", "a\0b", "x" * 501, "\x1b[31m"])
def test_geheimnisse_ohne_steuerzeichen(wert):
    with pytest.raises(kigw.Fehler):
        helper.pruefe_geheimnis(wert)


def test_geheimnis_wird_getrimmt():
    assert helper.pruefe_geheimnis("  sk-abc  ") == "sk-abc"


def test_caddy_verwaltung_bleibt_im_container(caddy):
    # Standard: localhost:2019 im Caddy-Container, von Web und kisync aus nicht erreichbar; nie nach außen
    c = caddy(hostname="ki.schule.test", modus="intern")
    assert "admin" not in c and "2019" not in c


# ---------------------------------------------------------------- Vorbereiten (Installation, Update, Übernahme)
@pytest.fixture
def vorbereitet(umgebung, monkeypatch):
    opt = umgebung / "opt"
    opt.mkdir()
    (opt / ".env").write_text("LITELLM_MASTER_KEY=sk-master\nPOSTGRES_PASSWORD=pw\nKIGW_VERSION=1.0.0\n")
    for name, wert in {"OPT": opt, "ENV": opt / ".env", "LITELLM_DIR": opt / "litellm", "TLS_DIR": umgebung / "etc/tls",
                       "CADDYDIR": umgebung / "ki-gateway/caddy",
                       "CADDYFILE": umgebung / "ki-gateway/caddy/conf/Caddyfile"}.items():
        monkeypatch.setattr(helper, name, str(wert))
    besitzer = {}
    monkeypatch.setattr(helper.os, "chown", lambda p, u, g: besitzer.__setitem__(str(p), (u, g)))
    monkeypatch.setattr(helper, "eigene_ips", lambda: ["10.0.0.6"])
    monkeypatch.setattr(helper.pwd, "getpwnam", lambda n: type("P", (), {"pw_uid": helper.UID[n]})())
    monkeypatch.setattr(helper.grp, "getgrnam", lambda n: type("G", (), {"gr_gid": helper.UID[n]})())
    helper.vorbereiten()
    return besitzer


def test_vorbereiten_geheimnisse_und_abholung(vorbereitet):
    import os
    assert kigw.geheimnis("master-key", "kiweb") == kigw.geheimnis("master-key", "kisync") == "sk-master"
    assert len(kigw.geheimnis("web-secret", "kiweb")) == 64
    ak = open(os.path.join(kigw.SSHDIR, "authorized_keys")).read().splitlines()
    assert ak[0].startswith(f'command="/usr/bin/rrsync -ro {kigw.KEYDIR}",restrict ssh-ed25519 ')
    assert ak[1].startswith(f'command="/usr/bin/rrsync -wo {kigw.TERMINEDIR}",restrict ssh-ed25519 ')
    assert oct(os.stat(os.path.join(kigw.SSHDIR, "ssh_host_ed25519_key")).st_mode & 0o777) == "0o600"
    assert os.path.exists(helper.CADDYFILE) and os.path.exists(os.path.join(helper.LITELLM_DIR, "config.yaml"))


def test_vorbereiten_rechte(vorbereitet):
    import os
    U = helper.UID
    assert vorbereitet[kigw.WEBDIR] == (U["kiweb"], U["kigw"])
    assert vorbereitet[kigw.KEYDIR] == (U["kisync"], U["abholen"])        # nur die Abholung liest die Keys
    assert vorbereitet[kigw.TERMINEDIR] == (U["abholen"], U["kigw"])
    assert vorbereitet[os.path.join(kigw.SECRETS, "kiweb", "master-key.neu")] == (U["kiweb"], U["kiweb"])  # vor rename
    assert oct(os.stat(kigw.KEYDIR).st_mode & 0o7777) == "0o2750"


def test_vorbereiten_mehrfach_ohne_schaden(vorbereitet):
    vorher = kigw.geheimnis("web-secret", "kiweb"), kigw.geheimnis("db-read", "kisync")
    helper.vorbereiten()
    assert (kigw.geheimnis("web-secret", "kiweb"), kigw.geheimnis("db-read", "kisync")) == vorher


def test_vorbereiten_ohne_env_bricht_ab(vorbereitet):
    open(helper.ENV, "w").close()
    with pytest.raises(kigw.Fehler, match="install.sh"):
        helper.vorbereiten()


@pytest.mark.parametrize("version", ["0.9.4", "1.0.0-rc1", "kaputt;rm"])
def test_update_verweigert_aeltere_und_ungueltige_versionen(umgebung, monkeypatch, version):
    monkeypatch.setattr(kigw, "version", lambda *a: "1.0.0-rc1")
    monkeypatch.setattr(helper, "run", lambda *a, **k: pytest.fail("Docker aufgerufen"))
    with pytest.raises(kigw.Fehler):
        helper.update(version=version)


# ---------------------------------------------------------------- Löschfrist
@pytest.fixture
def datenbank(umgebung, monkeypatch):
    befehle = []

    def psql(befehl):
        befehle.append(befehl)
        if befehl.startswith('select min('):
            return "2026-05-03 10:00:00.123\n"
        if befehl.startswith("select count(*)"):
            return "42\n"
        return ""
    monkeypatch.setattr(helper, "psql", psql)
    monkeypatch.setattr(helper.os, "chown", lambda *a: None)
    # Benutzer und Gruppen des Gateways gibt es auf dem Testrechner nicht
    monkeypatch.setattr(helper.pwd, "getpwnam", lambda n: type("P", (), {"pw_uid": 0})())
    monkeypatch.setattr(helper.grp, "getgrnam", lambda n: type("G", (), {"gr_gid": 0})())
    monkeypatch.setattr(kigw, "monatsabrechnung", lambda dienst, monat: [{"projekt": f"p_ki_{monat:%m}", "kosten": 1.0}])
    import time
    monkeypatch.setenv("TZ", "Europe/Berlin")        # Zeitzone des Gateways, auch auf Testrechnern mit UTC
    time.tzset()
    yield befehle
    monkeypatch.undo()
    time.tzset()


def test_loeschfrist_aus(datenbank):
    import datetime as dt
    assert helper.aufraeumen(dt.date(2026, 12, 18)) == "Keine Löschfrist eingestellt."
    assert datenbank == []


def test_loeschfrist_archiviert_und_loescht(datenbank):
    import datetime as dt
    einstellungen(lambda s: s["datenschutz"].update(einzelbuchungen_monate=3))
    for m in (8, 9):
        kigw.json_schreiben(kigw.tagebuch_pfad(dt.date(2026, m, 1)), {})
    assert helper.aufraeumen(dt.date(2026, 12, 18)) == "42 Einzelbuchungen vor 01.09.2026 gelöscht."
    archiv = json.load(open(kigw.ARCHIV))
    assert sorted(archiv) == ["2026-05", "2026-06", "2026-07", "2026-08"]
    import os
    assert [f for f in os.listdir(kigw.STATEDIR) if f.startswith("tagebuch")] == ["tagebuch-2026-09.json"]
    assert archiv["2026-06"] == [{"projekt": "p_ki_06", "kosten": 1.0}]
    (loeschen,) = [b for b in datenbank if b.startswith("delete")]
    assert loeschen.startswith('delete from "LiteLLM_SpendLogs" where "startTime" < \'2026-08-31 2')   # UTC


def test_loeschfrist_bestehendes_archiv_bleibt(datenbank):
    import datetime as dt
    import os
    os.makedirs(kigw.ARCHIVDIR, exist_ok=True)
    json.dump({"2026-05": [{"projekt": "alt", "kosten": 9.0}]}, open(kigw.ARCHIV, "w"))
    einstellungen(lambda s: s["datenschutz"].update(einzelbuchungen_monate=6))
    helper.aufraeumen(dt.date(2026, 12, 18))
    assert json.load(open(kigw.ARCHIV)) == {"2026-05": [{"projekt": "alt", "kosten": 9.0}]}
