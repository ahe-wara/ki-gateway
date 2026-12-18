"""Web-Oberfläche: Einrichtungscode, Anmeldung, Rollen, CSRF-Schutz und dass alle Seiten fehlerfrei erscheinen."""
import hashlib

import pytest

import kigw
from conftest import einstellungen


@pytest.fixture
def web(umgebung, ldap, monkeypatch):
    import web as w
    w.app.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)
    monkeypatch.setattr(w, "LOGFILE", str(umgebung / "web.log"))
    monkeypatch.setattr(w, "ldap", lambda: ldap)
    monkeypatch.setattr(w, "gateway_ips", lambda: ["10.0.0.6"])
    monkeypatch.setattr(w, "monatsabrechnung", lambda monat: [])
    monkeypatch.setattr(w.time, "sleep", lambda s: None)
    monkeypatch.setattr(w, "FEHLVERSUCHE", {})
    import os
    os.makedirs(kigw.SSHDIR, exist_ok=True)
    open(os.path.join(kigw.SSHDIR, "ssh_host_ed25519_key.pub"), "w").write("ssh-ed25519 AAAAHOSTKEY root@gw\n")

    def bind(L, user, pw, fingerprint=None):
        if pw != "richtig":
            raise kigw.Fehler("Anmeldung abgelehnt (Benutzer oder Passwort falsch).")
        return ldap
    monkeypatch.setattr(kigw, "ldap_verbindung", bind)
    ldap.person("tlehrer", rolle="teacher", nachname="Lehrer")
    ldap.person("mueller", rolle="teacher")
    ldap.person("admin1", rolle="staff")
    ldap.person("sekretariat", rolle="staff")
    ldap.person("anna", klasse="fi23a")
    ldap.gruppe("p_ki_tlehrer", projekt=True, admins=["tlehrer"], mitglieder=["fi23a"])
    ldap.gruppe("p_ki_mueller", projekt=True, admins=["mueller"], mitglieder=["fi23a"])
    return w


@pytest.fixture
def client(web):
    return web.app.test_client()


def csrf(client):
    client.get("/health")
    with client.session_transaction() as s:
        return s["csrf"]


def anmelden(client, user, pw="richtig"):
    return client.post("/login", data={"csrf": csrf(client), "user": user, "pw": pw})


def setup_code(code="ABCD-1234-EFGH"):
    open(kigw.SETUPCODE, "w").write(hashlib.sha256(code.encode()).hexdigest())
    return code


# ---------------------------------------------------------------- CSRF und Einrichtung
def test_post_ohne_csrf_wird_abgelehnt(client):
    assert client.post("/login", data={"user": "tlehrer", "pw": "richtig"}).status_code == 400
    assert client.post("/login", data={"csrf": "falsch", "user": "tlehrer", "pw": "richtig"}).status_code == 400


def test_health_ist_offen(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json["einrichtung_fertig"] is True


def test_vor_der_einrichtung_nur_der_code(client):
    einstellungen(lambda s: s.update(einrichtung_fertig=False))
    for pfad in ["/", "/login", "/abrechnung", "/einstellungen/rollen", "/system", "/p/p_ki_tlehrer"]:
        r = client.get(pfad)
        assert r.status_code == 302 and r.location.endswith("/setup"), pfad


def test_einrichtungscode(client):
    einstellungen(lambda s: s.update(einrichtung_fertig=False, erledigt=[]))
    code = setup_code()
    r = client.post("/setup", data={"csrf": csrf(client), "code": "FALSCH"}, follow_redirects=True)
    assert "Der Code stimmt nicht" in r.text
    r = client.post("/setup", data={"csrf": csrf(client), "code": code.lower()})
    assert r.status_code == 302
    assert client.get("/einstellungen/linuxmuster").status_code == 200
    assert client.get("/abrechnung").location.endswith("/setup")      # Abrechnung erst nach der Einrichtung


def test_zu_viele_fehlversuche(client):
    einstellungen(lambda s: s.update(einrichtung_fertig=False))
    code = setup_code()
    for _ in range(10):
        client.post("/setup", data={"csrf": csrf(client), "code": "FALSCH"})
    r = client.post("/setup", data={"csrf": csrf(client), "code": code}, follow_redirects=True)
    assert "Zu viele Fehlversuche" in r.text
    with client.session_transaction() as s:
        assert not s.get("setup_ok")


def test_notfallcode_gilt_nur_einmal(client):
    code = setup_code()
    r = client.post("/setup", data={"csrf": csrf(client), "code": code})
    assert r.location.endswith("/einstellungen/rollen")
    client.get("/logout")
    r = client.post("/setup", data={"csrf": csrf(client), "code": code}, follow_redirects=True)
    assert "Kein Code aktiv" in r.text


# ---------------------------------------------------------------- Anmeldung und Rollen
def rollen(client):
    with client.session_transaction() as s:
        return {k: s.get(k) for k in ("user", "admin", "lehrkraft", "abrechnung")}


def test_falsches_passwort(client):
    r = anmelden(client, "tlehrer", "falsch")
    assert r.status_code == 200 and "Anmeldung fehlgeschlagen" in r.text and rollen(client)["user"] is None


def test_unbekannte_rolle_kommt_nicht_hinein(client, ldap):
    ldap.person("gast", rolle="examuser")
    anmelden(client, "gast")
    assert rollen(client)["user"] is None


@pytest.mark.parametrize("eingabe", ["LINUXMUSTER\\TLehrer", "tlehrer@schule.test", " tlehrer "])
def test_anmeldename_schreibweisen(client, eingabe):
    anmelden(client, eingabe)
    assert rollen(client)["user"] == "tlehrer"


def test_ldap_injection_im_namen(client):
    anmelden(client, "*)(sophomorixRole=teacher")
    assert rollen(client)["user"] is None


def test_lehrkraft(client):
    anmelden(client, "tlehrer")
    assert rollen(client) == {"user": "tlehrer", "admin": False, "lehrkraft": True, "abrechnung": False}
    for pfad in ["/einstellungen/rollen", "/system", "/abrechnung", "/abrechnung.csv", "/einstellungen/verteilung/skript"]:
        assert client.get(pfad).status_code == 403, pfad


def test_lehrkraft_sieht_nur_eigene_projekte(client):
    anmelden(client, "tlehrer")
    assert client.get("/p/p_ki_mueller").status_code == 403
    assert client.get("/p/gibt_es_nicht").status_code == 403
    assert client.get("/").location.endswith("/p/p_ki_tlehrer")
    assert client.post("/p/p_ki_mueller/budget", data={"csrf": csrf(client)}).status_code == 403


def test_admin_als_benutzer(client):
    anmelden(client, "admin1")
    assert rollen(client) == {"user": "admin1", "admin": True, "lehrkraft": False, "abrechnung": False}
    assert client.get("/abrechnung").status_code == 200


def test_admin_ueber_verschachtelte_gruppe(client, ldap):
    ldap.gruppe("it-team", mitglieder=["mueller"])
    ldap.gruppe("p_gwadmins", untergruppen=["it-team"])
    einstellungen(lambda s: s["rollen"].update(admin_gruppe="p_gwadmins", admin_benutzer=[]))
    anmelden(client, "mueller")
    assert rollen(client)["admin"] is True and rollen(client)["lehrkraft"] is True


def test_abrechnung_sieht_nur_die_abrechnung(client):
    einstellungen(lambda s: s["rollen"].update(abrechnung_benutzer=["sekretariat"]))
    anmelden(client, "sekretariat")
    assert rollen(client) == {"user": "sekretariat", "admin": False, "lehrkraft": False, "abrechnung": True}
    assert client.get("/").location.endswith("/abrechnung")
    assert client.get("/abrechnung").status_code == 200
    assert client.get("/abrechnung.csv").status_code == 200
    for pfad in ["/einstellungen/budgets", "/system", "/p/p_ki_tlehrer"]:
        assert client.get(pfad).status_code == 403, pfad


def test_abmelden(client):
    anmelden(client, "admin1")
    client.get("/logout")
    assert client.get("/abrechnung").location.endswith("/login")


@pytest.mark.parametrize("schritt", ["linuxmuster", "modelle", "https", "budgets", "rollen", "verteilung"])
def test_alle_einstellungsseiten_erscheinen(client, schritt):
    anmelden(client, "admin1")
    r = client.get(f"/einstellungen/{schritt}")
    assert r.status_code == 200 and "Einstellungen" in r.text


def test_einrichtung_zeigt_schritte_und_ueberspringen(client):
    einstellungen(lambda s: s.update(einrichtung_fertig=False, erledigt=["linuxmuster"]))
    client.post("/setup", data={"csrf": csrf(client), "code": setup_code()})
    r = client.get("/einstellungen/https")
    assert "Schritt 3 von 6" in r.text and "Überspringen" in r.text
    assert "Weiter →" in client.get("/einstellungen/linuxmuster").text
    assert "Überspringen" not in client.get("/einstellungen/rollen").text


def test_admin_rollen_mit_unbekanntem_benutzer(client, web, monkeypatch):
    anmelden(client, "admin1")
    r = client.post("/einstellungen/rollen", data={"csrf": csrf(client), "admin_benutzer": "admin1, gibtsnicht",
                                                   "schulname": "Testschule"}, follow_redirects=True)
    assert "gibtsnicht gibt es in linuxmuster nicht" in r.text
    assert kigw.lade_settings()["rollen"]["admin_benutzer"] == ["admin1"]


# ---------------------------------------------------------------- Adresse hinter dem Reverse Proxy
@pytest.mark.parametrize("modus, kette, erwartet", [
    ("intern", "1.2.3.4", "1.2.3.4"),
    ("intern", "9.9.9.9, 1.2.3.4", "1.2.3.4"),          # gefälschter Eintrag des Rechners wird ignoriert
    ("proxy", "10.1.2.3, 10.0.0.254", "10.1.2.3"),      # Caddy hat dem Proxy vertraut
    ("proxy", "1.2.3.4", "1.2.3.4"),                    # direkt, nicht über den Proxy
])
def test_echte_adresse(web, modus, kette, erwartet):
    einstellungen(lambda s: s["https"].update(modus=modus))
    with web.app.test_request_context("/", headers={"X-Forwarded-For": kette}):
        assert web.echte_ip() == erwartet


# ---------------------------------------------------------------- Skript für den linuxmuster-Server
@pytest.mark.parametrize("pfad", ["/srv/x.csv; rm -rf /", "relativ.csv", "/srv/mit leer.csv", "/srv/$(id).csv"])
def test_terminliste_nur_sichere_pfade(client, pfad):
    anmelden(client, "admin1")
    r = client.post("/einstellungen/verteilung", data={"csrf": csrf(client), "adresse": "10.0.0.6",
                                                       "termine_csv": pfad}, follow_redirects=True)
    assert "Nicht gespeichert" in r.text
    assert kigw.lade_settings()["verteilung"]["termine_csv"] != pfad


def test_server_skript_ist_gueltiges_bash(web, tmp_path):
    import shutil
    import subprocess
    text = web.SKRIPTE.get_template("server-skript.sh").render(
        gw="10.0.0.6", port=2222, csv="/srv/samba/schools/default-school/share/teachers/KI-Termine.csv",
        hostkey="ssh-ed25519 AAAAC3Nza", version="0.9.1", datum="18.12.2026 12:00",
        key_keys="-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----",
        key_termine="-----BEGIN OPENSSH PRIVATE KEY-----\ndef\n-----END OPENSSH PRIVATE KEY-----")
    skript = tmp_path / "ki-gateway-server.sh"
    skript.write_text(text)
    # das Skript, das danach alle 5 Minuten als root läuft, und sein Python-Teil
    innen = text.split("<<'SKRIPT'\n", 1)[1].split("\nSKRIPT\n", 1)[0]
    (tmp_path / "verteilen.sh").write_text(innen)
    python = innen.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    compile(python, "verteilen.py", "exec")
    for s in (skript, tmp_path / "verteilen.sh"):
        assert subprocess.run(["bash", "-n", str(s)]).returncode == 0
        if shutil.which("shellcheck"):
            r = subprocess.run(["shellcheck", "-S", "warning", str(s)], capture_output=True, text=True)
            assert r.returncode == 0, r.stdout
    # root schreibt nie über einen Pfad im Home-Laufwerk (Symlinks), nur über Datei-Deskriptoren
    assert "O_NOFOLLOW" in python and "dir_fd=d" in python
    assert "chown" not in innen.replace("fchown", "") and '> "$ziel' not in innen
    assert "sophomorixRole=student" in innen


def test_verteilung_folgt_keinen_symlinks(web, tmp_path):
    """Python-Teil des Server-Skripts: eine Verknüpfung im Home-Laufwerk wird ersetzt, nicht befolgt."""
    import os
    import subprocess
    import sys
    text = web.SKRIPTE.get_template("server-skript.sh").render(gw="10.0.0.6", csv="/x.csv", hostkey="k", version="1",
                                                               datum="", key_keys="", key_termine="")
    python = text.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    home, opfer, quelle = tmp_path / "home", tmp_path / "opfer.txt", tmp_path / "quelle.txt"
    home.mkdir()
    opfer.write_text("geheim")
    quelle.write_text("Key: sk-1\nAdresse: https://gw/v1\n")
    ziel = home / "KI-Zugang-p_ki_test.txt"
    ziel.symlink_to(opfer)
    python = python.replace("uid, 100)", "uid, -1)")      # Gruppe users (100) darf nur root setzen
    lauf = lambda: subprocess.run([sys.executable, "-c", python, str(quelle), str(ziel), str(os.getuid())]).returncode
    assert lauf() == 0
    assert opfer.read_text() == "geheim" and not ziel.is_symlink()
    assert ziel.read_bytes() == b"Key: sk-1\r\nAdresse: https://gw/v1\r\n"
    assert oct(ziel.stat().st_mode & 0o777) == "0o600"
    assert lauf() == 3                                   # unverändert: nichts geschrieben


# ---------------------------------------------------------------- Bremse bei der Anmeldung
@pytest.fixture
def zaehler(web, monkeypatch):
    monkeypatch.setattr(web, "ANMELDEFEHLER", {})
    aufrufe = []
    echt = kigw.ldap_verbindung

    def bind(*a, **k):
        aufrufe.append(a[1])
        return echt(*a, **k)
    monkeypatch.setattr(kigw, "ldap_verbindung", bind)
    return aufrufe


def test_bremse_pro_benutzer(client, zaehler):
    for _ in range(5):
        anmelden(client, "tlehrer", "falsch")
    r = anmelden(client, "tlehrer", "richtig")
    assert "Zu viele Fehlversuche" in r.text and rollen(client)["user"] is None
    assert len(zaehler) == 5                      # linuxmuster wird nicht weiter gefragt (keine Kontosperre)
    anmelden(client, "mueller")                   # andere Konten sind nicht betroffen
    assert rollen(client)["user"] == "mueller"


def test_bremse_pro_adresse(client, zaehler):
    for i in range(20):
        anmelden(client, f"rate{i}", "falsch")
    assert "Zu viele Fehlversuche" in anmelden(client, "tlehrer").text


def test_bremse_endet_nach_15_minuten(client, web, zaehler, monkeypatch):
    for _ in range(5):
        anmelden(client, "tlehrer", "falsch")
    jetzt = web.time.time()
    monkeypatch.setattr(web.time, "time", lambda: jetzt + 901)
    anmelden(client, "tlehrer")
    assert rollen(client)["user"] == "tlehrer"


# ---------------------------------------------------------------- Löschfrist und Archiv
BUDGETS = {"praefix": "p_ki_", "standard_tage": "1", "max_tage": "10", "tagesbudget": "0,50", "rpm": "10",
           "max_tagesbudget": "4,00", "schritt": "0,50", "deckel_tag": "15", "deckel_woche": "75",
           "lk_budget": "10", "lk_rpm": "20", "lk_deckel": "100"}


@pytest.mark.parametrize("monate, ok", [("0", True), ("6", True), ("1", False), ("-1", False), ("x", False)])
def test_loeschfrist_einstellen(client, monate, ok):
    anmelden(client, "admin1")
    client.post("/einstellungen/budgets", data={"csrf": csrf(client), **BUDGETS, "einzelbuchungen_monate": monate})
    gespeichert = kigw.lade_settings()["datenschutz"]["einzelbuchungen_monate"]
    assert (gespeichert == int(monate)) if ok else gespeichert == 0


def test_abrechnung_zeigt_archiv(client):
    import json
    import os
    os.makedirs(kigw.ARCHIVDIR, exist_ok=True)
    json.dump({"2026-01": []}, open(kigw.ARCHIV, "w"))
    anmelden(client, "admin1")
    assert "Aus dem Archiv" in client.get("/abrechnung?monat=2026-01").text
    assert "Aus dem Archiv" not in client.get("/abrechnung?monat=2026-02").text


def test_csv_ohne_formeln(client, web, monkeypatch):
    zeile = {"projekt": "p_ki_x", "lehrkraefte": '=HYPERLINK("http://boese")', "klassen": "@fi23a;-1", "azubis": 1,
             "tage": 1, "anfragen": 2, "tokens": 30, "kosten": 0.5}
    monkeypatch.setattr(web, "monatsabrechnung", lambda monat: [zeile])
    anmelden(client, "admin1")
    zeilen = client.get("/abrechnung.csv").text.splitlines()
    assert zeilen[1].split(";")[2:4] == ["'=HYPERLINK(\"http://boese\")", "'@fi23a,-1"]


# ---------------------------------------------------------------- System (Container) und Update
def test_system_zeigt_container_und_litellm_version(client, web, monkeypatch):
    kigw.json_schreiben(kigw.STATUS, {"zeit": "18.12.2026 20:00:00", "ips": ["10.0.0.6"],
                                      "dienste": {"web": "running (Up 5 minutes)", "kisync": "exited (Exited (1))"}})
    kigw.json_schreiben(kigw.LETZTER_LAUF, {"zeit": "18.12.2026 19:59:00", "ergebnis": "ok"})

    class Antwort:
        def raise_for_status(self):
            pass

        def json(self):
            return {"info": {"version": "1.114.1"}}
    monkeypatch.setattr(web.requests, "get", lambda url, **k: Antwort() if url.endswith("/openapi.json") else None)
    web._NEUESTE.clear()
    anmelden(client, "admin1")
    text = client.get("/system").text
    assert "bereit, Version 1.114.1" in text
    assert "running (Up 5 minutes)" in text and 'class="status aus">exited' in text
    assert "18.12.2026 19:59:00" in text


@pytest.mark.parametrize("eigene, releases, erwartet", [
    ("1.0.0", [("v1.0.1", False, ""), ("v1.1.0-rc1", True, "")], ("1.0.1", False)),           # keine Vorabversion
    ("1.0.0-rc1", [("v1.0.0-rc2", True, "**Sicherheitsupdate**: LiteLLM")], ("1.0.0-rc2", True)),
    ("1.0.0", [("v1.0.2", False, ""), ("v1.0.1", False, "Sicherheitsupdate")], ("1.0.2", True)),  # dazwischen
    ("1.0.2", [("v1.0.2", False, ""), ("v1.0.1", False, "")], None),
    ("1.0.0", "fehler", None)])
def test_hinweis_auf_neue_version(client, web, monkeypatch, eigene, releases, erwartet):
    class Antwort:
        def raise_for_status(self):
            if releases == "fehler":
                raise web.requests.HTTPError("404")

        def json(self):
            if url_gefragt[-1].endswith("/openapi.json"):
                return {"info": {"version": "1.114.1"}}
            return [{"tag_name": t, "prerelease": p, "draft": False, "body": b} for t, p, b in releases]
    url_gefragt = []
    monkeypatch.setattr(web.requests, "get", lambda url, **k: url_gefragt.append(url) or Antwort())
    monkeypatch.setattr(kigw, "version", lambda *a: eigene)
    web._NEUESTE.clear()
    assert (lambda w: w and (w["version"], w["sicherheit"]))(web.neueste_version()) == (erwartet or None)
    anmelden(client, "admin1")
    text = client.get("/system").text
    if erwartet:
        assert f"{'Sicherheitsupdate' if erwartet[1] else 'Neue Version'} {erwartet[0]} verfügbar" in text
    else:
        assert "verfügbar</h2>" not in text


@pytest.mark.parametrize("version, ok", [("1.0.1", True), ("v1.2.0-rc1", True), ("1.0;rm -rf", False), ("latest", False)])
def test_online_update(client, web, monkeypatch, version, ok):
    auftraege = []
    monkeypatch.setattr(kigw, "auftrag", lambda a, d=None, warten=0: auftraege.append((a, d)) or {"id": "1-abcdefabcdef"})
    anmelden(client, "admin1")
    client.post("/system/update", data={"csrf": csrf(client), "version": version})
    assert auftraege == ([("update", {"version": version.lstrip("v"), "aelter": False})] if ok else [])


def test_server_skript_mit_port_der_abholung(client, monkeypatch):
    monkeypatch.setenv("KIGW_SSH_PORT", "2222")
    einstellungen(lambda s: s["verteilung"].update(adresse="10.0.0.6"))
    anmelden(client, "admin1")
    text = client.get("/einstellungen/verteilung/skript").text
    assert "echo '[10.0.0.6]:2222 ssh-ed25519 AAAAHOSTKEY' >" in text
    assert "GW=abholen@10.0.0.6" in text and 'SSH="ssh -p 2222 ' in text


# ---------------------------------------------------------------- „Mein KI-Zugang“: Azubis holen ihren Key selbst ab
class FakeKeys:
    """LiteLLM-Schlüsselverwaltung für die Web-Tests."""
    def __init__(self, fehler=False):
        self.aufrufe, self.fehler = [], fehler

    def __call__(self, methode, pfad, **kw):
        self.aufrufe.append((pfad, kw.get("json") or kw.get("params")))
        werte = {"/key/info": {"info": {"key_alias": "p_ki_tlehrer-1234abcd", "team_id": "team-1", "spend": 0.3,
                                        "max_budget": 0.5, "budget_duration": "1d", "models": ["schul-modell"],
                                        "rpm_limit": 10, "metadata": {"projekt": "p_ki_tlehrer"}, "blocked": None}},
                 "/key/generate": {"key": "sk-NEUERKEY123456wxyz"}}
        if pfad == "/key/generate" and self.fehler:
            raise web_modul().requests.ConnectionError("weg")
        return type("Antwort", (), {"json": lambda s: werte.get(pfad, {})})()

    def pfade(self):
        return [p for p, _ in self.aufrufe]


def web_modul():
    import web as w
    return w


@pytest.fixture
def zugang(web, monkeypatch):
    kigw.json_schreiben(kigw.STATE, {"p_ki_tlehrer": {
        "team_id": "team-1", "heute": {"datum": __import__("datetime").date.today().isoformat(), "aktiv": True,
                                       "grund": "Termin"}, "tage": [],
        "azubis": {"anna": {"alias": "p_ki_tlehrer-1234abcd", "token": "a" * 64, "maske": "sk-…abcd",
                            "gesperrt": False, "models": ["schul-modell"], "max_budget": 0.5}}}})
    keys = FakeKeys()
    monkeypatch.setattr(web, "litellm", keys)
    return keys


def test_azubi_sieht_nur_den_eigenen_zugang(client, zugang):
    anmelden(client, "anna")
    assert rollen(client) == {"user": "anna", "admin": False, "lehrkraft": False, "abrechnung": False}
    assert client.get("/").location.endswith("/zugang")
    for seite in ["/system", "/abrechnung", "/einstellungen", "/p/p_ki_tlehrer", "/einstellungen/verteilung/skript"]:
        assert client.get(seite).location.endswith("/zugang"), seite
    text = client.get("/zugang").text
    assert "Projekt p_ki_tlehrer" in text and "heute freigegeben" in text and "Key anzeigen" in text
    assert "https://ki.schule.test/v1" in text and "0.30 von 0.50" in text and "sk-…abcd" not in text


def test_azubi_in_admin_gruppe_bleibt_azubi(client, zugang):
    einstellungen(lambda s: s["rollen"].update(admin_benutzer=["admin1", "anna"]))
    anmelden(client, "anna")
    assert rollen(client)["admin"] is False and client.get("/system").location.endswith("/zugang")


def test_key_wird_einmal_gezeigt_alter_gesperrt(client, zugang, web):
    anmelden(client, "anna")
    r = client.post("/zugang/neu", data={"csrf": csrf(client), "projekt": "p_ki_tlehrer"})
    assert "sk-NEUERKEY123456wxyz" in r.text and r.headers["Cache-Control"] == "no-store"
    assert zugang.pfade() == ["/key/info", "/key/update", "/key/block", "/key/generate"]
    umbenannt, gesperrt, neu = (d for p, d in zugang.aufrufe[1:])
    assert umbenannt["key"] == gesperrt["key"] == "a" * 64 and umbenannt["key_alias"].startswith("p_ki_tlehrer-1234abcd-ersetzt-")
    assert neu["key_alias"] == "p_ki_tlehrer-1234abcd" and neu["spend"] == 0.3 and neu["team_id"] == "team-1"
    assert neu["max_budget"] == 0.5 and neu["budget_duration"] == "1d"
    gespeichert = open(kigw.WEBDATA).read() + open(kigw.STATE).read() + open(web.LOGFILE).read()
    assert "NEUERKEY" not in gespeichert and kigw.key_token("sk-NEUERKEY123456wxyz") in gespeichert
    text = client.get("/zugang").text                 # danach nur noch maskiert
    assert "sk-…wxyz" in text and "NEUERKEY" not in text and "Neuen Key erzeugen" in text
    client.post("/zugang/neu", data={"csrf": csrf(client), "projekt": "p_ki_tlehrer"})
    assert zugang.aufrufe[-3][1]["key"] == kigw.key_token("sk-NEUERKEY123456wxyz")   # sperrt den neuesten


def test_hoechstens_fuenf_keys_am_tag(client, zugang):
    anmelden(client, "anna")
    for _ in range(6):
        r = client.post("/zugang/neu", data={"csrf": csrf(client), "projekt": "p_ki_tlehrer"}, follow_redirects=True)
    assert "Heute wurden schon 5 neue Keys erzeugt" in r.text and zugang.pfade().count("/key/generate") == 5


def test_fremdes_projekt_und_ohne_csrf(client, zugang):
    anmelden(client, "anna")
    assert client.post("/zugang/neu", data={"csrf": csrf(client), "projekt": "p_ki_mueller"}).status_code == 403
    assert client.post("/zugang/neu", data={"projekt": "p_ki_tlehrer"}).status_code == 400
    assert zugang.aufrufe == []


def test_fehler_beim_erzeugen_stellt_alten_key_wieder_her(client, zugang):
    zugang.fehler = True
    anmelden(client, "anna")
    r = client.post("/zugang/neu", data={"csrf": csrf(client), "projekt": "p_ki_tlehrer"}, follow_redirects=True)
    assert "konnte gerade nicht erzeugt werden" in r.text
    assert zugang.pfade()[:6] == ["/key/info", "/key/update", "/key/block", "/key/generate", "/key/update", "/key/unblock"]
    assert zugang.aufrufe[4][1]["key_alias"] == "p_ki_tlehrer-1234abcd"


def test_lehrkraft_sieht_ihren_lehrkraefte_key(client, zugang):
    kigw.json_schreiben(kigw.LEHRKRAEFTE, {"team_id": "team-9", "gesperrt": False, "keys": {
        "tlehrer": {"alias": "lehrkraefte-1", "key": "sk-alt0000", "gesperrt": False, "models": ["schul-modell"]}}})
    anmelden(client, "tlehrer")
    text = client.get("/zugang").text
    assert "Lehrkräfte-Zugang" in text and "sk-…0000" in text and "Neuen Key erzeugen" in text   # Datei im Home
    r = client.post("/zugang/neu", data={"csrf": csrf(client), "projekt": "lehrkraefte"})
    assert "sk-NEUERKEY123456wxyz" in r.text and zugang.aufrufe[1][1]["key"] == kigw.key_token("sk-alt0000")


def test_verteilung_ohne_home_braucht_keine_adresse(client):
    anmelden(client, "admin1")
    r = client.post("/einstellungen/verteilung", data={"csrf": csrf(client), "adresse": "",
                                                       "termine_csv": "/srv/KI-Termine.csv"}, follow_redirects=True)
    assert "Mein KI-Zugang" in r.text and kigw.lade_settings()["verteilung"]["home"] is False
    r = client.post("/einstellungen/verteilung", data={"csrf": csrf(client), "adresse": "", "home": "1",
                                                       "termine_csv": "/srv/KI-Termine.csv"}, follow_redirects=True)
    assert "Nicht gespeichert" in r.text
