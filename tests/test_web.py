"""Web-Oberfläche: Einrichtungscode, Anmeldung, Rollen, CSRF-Schutz und dass alle Seiten fehlerfrei erscheinen."""
import datetime as dt
import hashlib
import json

import pytest

import kigw
import verzeichnis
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
    ldap.person("cem", klasse="fi23b", vorname="Cem", nachname="Çelik")
    morgen = (dt.date.today() + dt.timedelta(days=1)).isoformat()
    f = lambda sam: {"titel": f"KI bei {sam}", "lehrkraefte": [sam], "lehrkraft": sam, "klassen": ["fi23a"],
                     "dazu": [], "ohne": [], "budget": 0.5}
    kigw.json_schreiben(kigw.WEBDATA, {"freigaben": {"f-tl": f("tlehrer"), "f-mu": f("mueller")},
                                       "termine": {"f-tl": [morgen], "f-mu": [morgen]}})
    kigw.json_schreiben(kigw.VERZEICHNIS, {
        "klassen": {"fi23a": {"lehrkraefte": ["tlehrer"]}, "fi23b": {"lehrkraefte": []}}, "geladen": ["fi23a"],
        "azubis": {"anna": {"name": "Anna, Vor", "klasse": "fi23a", "ok": True}}})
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
    for pfad in ["/", "/login", "/abrechnung", "/einstellungen/rollen", "/system", "/freigabe/f-tl", "/freigabe/neu"]:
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


def test_lehrkraft_sieht_nur_eigene_freigaben(client):
    anmelden(client, "tlehrer")
    text = client.get("/").text
    assert "KI bei tlehrer" in text and "KI bei mueller" not in text
    for i in ("f-mu", "gibt_es_nicht"):
        assert client.get(f"/freigabe/{i}").status_code == 403
        for p in ("budget", "termine", "aendern", "azubi", "suche"):
            assert client.post(f"/freigabe/{i}/{p}", data={"csrf": csrf(client), "sam": "anna", "aktion": "ohne"}).status_code == 403
    assert client.get("/p/f-tl").location.endswith("/freigabe/f-tl")        # alte Lesezeichen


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
    for pfad in ["/einstellungen/budgets", "/system", "/freigabe/f-tl", "/freigabe/neu"]:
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


# ---------------------------------------------------------------- Ende einer laufenden Anmeldung
def stuendlich(ldap, bestaetigt=False):
    """Prüfung der offenen Anmeldungen, wie kisync sie stündlich macht."""
    V = verzeichnis.laden()
    verzeichnis.anmeldungen_pruefen(ldap, kigw.lade_settings(), V, bestaetigt, "2026-12-21T08:00:00", print)
    kigw.json_schreiben(kigw.VERZEICHNIS, V)
    return V


def offen(client, pfad="/"):
    r = client.get(pfad)
    return not (r.status_code == 302 and r.location.endswith("/login"))


@pytest.fixture
def alle_rollen(ldap):
    einstellungen(lambda s: s["rollen"].update(abrechnung_benutzer=["sekretariat"]))
    return {"tlehrer": "/freigabe/neu", "anna": "/zugang", "admin1": "/system", "sekretariat": "/abrechnung"}


@pytest.mark.parametrize("wie", ["status", "uac", "geloescht"])
@pytest.mark.parametrize("user", ["tlehrer", "anna", "admin1", "sekretariat"])
def test_gesperrtes_konto_beendet_die_anmeldung(client, web, ldap, alle_rollen, user, wie):
    anmelden(client, user)
    stuendlich(ldap)
    assert client.get(alle_rollen[user]).status_code == 200
    vorher = dict(ldap.benutzer[user])
    if wie == "geloescht":
        del ldap.benutzer[user]
    else:
        ldap.benutzer[user].update({"status": "L"} if wie == "status" else {"uac": 514})
    assert offen(client, alle_rollen[user])                 # kein LDAP bei jedem Klick
    cookie = client.get_cookie("kigw").value                # altes Cookie aufheben
    stuendlich(ldap)
    assert not offen(client, alle_rollen[user])
    assert "Ihre Anmeldung ist beendet" in client.get("/login").text
    ldap.benutzer[user] = vorher                            # entsperrt: das alte Cookie bleibt ungültig, neu anmelden geht
    stuendlich(ldap)
    alt = web.app.test_client()
    alt.set_cookie("kigw", cookie)
    assert not offen(alt, alle_rollen[user])
    anmelden(client, user)
    stuendlich(ldap)
    assert client.get(alle_rollen[user]).status_code == 200


def test_beendete_anmeldung_kann_nichts_mehr_aendern(client, web, ldap, monkeypatch):
    monkeypatch.setattr(web, "litellm", lambda *a, **k: pytest.fail("LiteLLM darf nicht aufgerufen werden"))
    for user, pfade in {"tlehrer": ["/klasse/fi23a/budget", "/freigabe/f-tl/budget", "/zugang/neu"],
                        "anna": ["/zugang/neu"], "admin1": ["/einstellungen/budgets", "/system/update"]}.items():
        anmelden(client, user)
        token = csrf(client)
        ldap.benutzer[user]["uac"] = 514
        stuendlich(ldap)
        cookie = client.get_cookie("kigw").value
        dateien = [open(p).read() for p in (kigw.WEBDATA, kigw.SETTINGS)]
        for pfad in pfade:
            client.set_cookie("kigw", cookie)
            r = client.post(pfad, data={"csrf": token, "projekt": "azubis", "betrag": "1", "sam": "anna"})
            assert r.status_code == 302 and r.location.endswith("/login"), pfad
        assert dateien == [open(p).read() for p in (kigw.WEBDATA, kigw.SETTINGS)]


def test_gesperrtes_konto_kommt_nicht_neu_hinein(client, ldap):
    ldap.benutzer["tlehrer"]["status"] = "L"
    anmelden(client, "tlehrer")
    assert rollen(client)["user"] is None


def test_entzogene_rolle_gilt_sofort(client, web):
    einstellungen(lambda s: s["rollen"].update(admin_benutzer=["admin1", "tlehrer"], abrechnung_benutzer=["sekretariat"]))
    chefin, zweite = web.app.test_client(), web.app.test_client()
    anmelden(client, "tlehrer")
    anmelden(zweite, "sekretariat")
    anmelden(chefin, "admin1")
    assert client.get("/system").status_code == 200 and zweite.get("/abrechnung").status_code == 200
    chefin.post("/einstellungen/rollen", data={"csrf": csrf(chefin), "admin_benutzer": "admin1"})
    assert client.get("/system").status_code == 403 and client.get("/").status_code == 200     # Lehrkraft bleibt sie
    assert not offen(zweite, "/abrechnung")                                                    # keine Rolle mehr
    assert chefin.get("/system").status_code == 200


def test_sich_selbst_entfernen_und_neue_gruppe(client, ldap):
    ldap.gruppe("ki-admins", mitglieder=["admin1"])
    ldap.gruppe("andere", mitglieder=["mueller"])
    anmelden(client, "admin1")
    speichern = lambda **d: client.post("/einstellungen/rollen", data={"csrf": csrf(client), **d})
    assert speichern(admin_gruppe="ki-admins").location.endswith("/einstellungen/rollen")      # jetzt über die Gruppe
    assert client.get("/system").status_code == 200
    assert speichern(admin_gruppe="andere").location == "/"
    assert not offen(client)


def test_gruppe_verloren_endet_stuendlich(client, ldap):
    ldap.gruppe("it-team", mitglieder=["mueller"])
    ldap.gruppe("ki-admins", untergruppen=["it-team"])
    einstellungen(lambda s: s["rollen"].update(admin_gruppe="ki-admins"))
    anmelden(client, "mueller")
    stuendlich(ldap)
    assert client.get("/system").status_code == 200
    ldap.gruppen["it-team"]["mitglieder"].clear()
    stuendlich(ldap)
    assert not offen(client, "/system")
    anmelden(client, "mueller")
    assert client.get("/system").status_code == 403 and client.get("/").status_code == 200


@pytest.mark.parametrize("art", ["fehler", "leer"])
def test_gestoertes_linuxmuster_meldet_niemanden_ab(client, ldap, art):
    anmelden(client, "admin1")
    ldap.kaputt = art
    with pytest.raises(kigw.Fehler):
        stuendlich(ldap)
    assert client.get("/system").status_code == 200


def test_viele_fehlende_konten_bleiben_angemeldet(web, ldap):
    clients = []
    for n in range(8):
        ldap.person(f"lk{n}", rolle="teacher")
        clients.append(web.app.test_client())
        anmelden(clients[-1], f"lk{n}")
    for n in range(7):
        del ldap.benutzer[f"lk{n}"]
    assert stuendlich(ldap)["zurueckgestellt"]["anmeldungen"]["anzahl"] == 7
    assert all(offen(c) for c in clients)
    admin = web.app.test_client()
    anmelden(admin, "admin1")
    assert "bleiben sie noch angemeldet" in admin.get("/system").text
    assert stuendlich(ldap, bestaetigt=True)["zurueckgestellt"] == {}
    assert [offen(c) for c in clients] == [False] * 7 + [True]


def test_notfallzugang_ohne_admin_konto(client, web, ldap):
    ldap.benutzer["admin1"]["uac"] = 514
    anmelden(client, "admin1")
    assert rollen(client)["user"] is None
    client.post("/setup", data={"csrf": csrf(client), "code": setup_code()})
    stuendlich(ldap)
    assert client.get("/einstellungen/rollen").status_code == 200
    client.post("/einstellungen/rollen", data={"csrf": csrf(client), "admin_benutzer": "mueller"})
    assert kigw.lade_settings()["rollen"]["admin_benutzer"] == ["mueller"]
    neu = web.app.test_client()
    anmelden(neu, "mueller")
    assert neu.get("/system").status_code == 200


def test_abmelden_macht_das_cookie_ungueltig(client, web):
    anmelden(client, "admin1")
    cookie = client.get_cookie("kigw").value
    client.get("/logout")
    client.set_cookie("kigw", cookie)
    assert not offen(client, "/system") and json.load(open(kigw.ANMELDUNGEN)) == {}


@pytest.mark.parametrize("klassen, azubis, text", [(1, 1, "1 Klasse; 1 Azubi aus"), (2, 0, "2 Klassen; 0 Azubis aus")])
def test_systemseite_einzahl_und_mehrzahl(client, klassen, azubis, text):
    kigw.json_schreiben(kigw.VERZEICHNIS, {"klassen": {f"k{n}": {"lehrkraefte": []} for n in range(klassen)},
                                           "azubis": {f"a{n}": {"name": "A", "klasse": "k0", "ok": True} for n in range(azubis)}})
    anmelden(client, "admin1")
    t = client.get("/system").text
    assert text in t and "privaten Repository" not in t


def test_cookie_aus_aelterer_version_gilt_nicht(client):
    csrf(client)
    with client.session_transaction() as s:
        s.update(user="admin1", name="A", admin=True, lehrkraft=True, setup_ok=True)
    assert not offen(client, "/system")


def test_hoechstdauer_und_aufraeumen(client, web, ldap):
    anmelden(client, "tlehrer")
    altern = lambda h: kigw.aendere_json(kigw.ANMELDUNGEN, lambda d: [a.update(seit=a["seit"] - h * 3600) for a in d.values()])
    altern(11.9)
    assert offen(client)
    altern(0.2)
    assert not offen(client)
    ldap.benutzer["tlehrer"]["uac"] = 514
    assert len(stuendlich(ldap)["beendet"]) == 1
    for _ in range(12):
        anmelden(web.app.test_client(), "mueller")
    d = json.load(open(kigw.ANMELDUNGEN))                    # abgelaufene vergessen, höchstens 10 je Konto
    assert [a["user"] for a in d.values()] == ["mueller"] * 10
    assert set(next(iter(d.values()))) == {"user", "rolle", "gruppen", "seit"}
    assert stuendlich(ldap)["beendet"] == []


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
def test_server_skript_ist_gueltiges_bash(web, tmp_path):
    import shutil
    import subprocess
    text = web.SKRIPTE.get_template("server-skript.sh").render(
        gw="10.0.0.6", port=2222, hostkey="ssh-ed25519 AAAAC3Nza", version="0.9.1", datum="18.12.2026 12:00",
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
    assert "sophomorixRole=student" in innen and "KI-Termine" not in text


def test_verteilung_folgt_keinen_symlinks(web, tmp_path):
    """Python-Teil des Server-Skripts: eine Verknüpfung im Home-Laufwerk wird ersetzt, nicht befolgt."""
    import os
    import subprocess
    import sys
    text = web.SKRIPTE.get_template("server-skript.sh").render(gw="10.0.0.6", hostkey="k", version="1",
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
BUDGETS = {"tagesbudget": "0,50", "rpm": "10",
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
    zeilen = client.get("/abrechnung.csv?monat=2026-12").text.splitlines()
    assert zeilen[1].split(";")[:5] == ["2026-12", "'@fi23a,-1", "'=HYPERLINK(\"http://boese\")", "p_ki_x", ""]
    assert zeilen[1].endswith(";0,5000") and zeilen[2].startswith("2026-12;Summe;")


def test_abrechnung_und_csv_zeigen_freigabe_und_erhoehung(client, web, monkeypatch):
    e = {"tag": "2026-12-14", "aktion": "erhöht", "titel": "=1+1", "azubis": 3, "budget": 1.5, "anfragen": 0, "tokens": 0,
         "kosten": 0.9}
    zeile = {"projekt": "Web", "kennung": "", "lehrkraefte": "Petra Beispiel", "klassen": "fi23a", "azubis": 3, "tage": 1,
             "anfragen": 0, "tokens": 0, "kosten": 0.9, "budget": 1.5, "einzeln": [e]}
    monkeypatch.setattr(web, "monatsabrechnung", lambda monat: [zeile])
    anmelden(client, "admin1")
    text = client.get("/abrechnung?monat=2026-12").text
    assert "Petra Beispiel" in text and "14.12." in text and "3 Azubis" in text and "Budget 1,50 €" in text
    assert "verbraucht 0,9000 €" in text
    zeilen = client.get("/abrechnung.csv?monat=2026-12").text.splitlines()
    assert zeilen[1] == "2026-12-14;fi23a;Petra Beispiel;'=1+1;erhöht;3;1,5000;0;0;0,9000"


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
        self.aufrufe, self.fehler, self.gesperrt = [], fehler, None

    def __call__(self, methode, pfad, **kw):
        self.aufrufe.append((pfad, kw.get("json") or kw.get("params")))
        werte = {"/key/info": {"info": {"key_alias": "azubi-1234abcd", "team_id": "team-1", "spend": 0.3,
                                        "max_budget": 0.5, "budget_duration": "1d", "models": ["schul-modell"],
                                        "rpm_limit": 10, "metadata": {"rolle": "azubi"}, "blocked": self.gesperrt}},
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
    kigw.json_schreiben(kigw.AZUBIS, {"team_id": "team-1", "gesperrt": False, "keys": {
        "anna": {"alias": "azubi-1234abcd", "token": "a" * 64, "maske": "sk-…abcd", "gesperrt": False,
                 "models": ["schul-modell"], "max_budget": 0.5, "tage": [dt.date.today().isoformat()],
                 "heute": {"datum": dt.date.today().isoformat(), "aktiv": True, "grund": "Termin", "freigabe": "f-tl",
                           "titel": "KI bei tlehrer", "lehrkraft": "Theo Lehrer"}}}})
    keys = FakeKeys()
    monkeypatch.setattr(web, "litellm", keys)
    return keys


def test_azubi_sieht_nur_den_eigenen_zugang(client, zugang):
    anmelden(client, "anna")
    assert rollen(client) == {"user": "anna", "admin": False, "lehrkraft": False, "abrechnung": False}
    assert client.get("/").location.endswith("/zugang")
    for seite in ["/system", "/abrechnung", "/einstellungen", "/freigabe/f-tl", "/freigabe/neu", "/einstellungen/verteilung/skript"]:
        assert client.get(seite).location.endswith("/zugang"), seite
    text = client.get("/zugang").text
    assert "KI bei tlehrer" in text and "Theo Lehrer" in text and "heute freigegeben" in text and "Key anzeigen" in text
    assert "https://ki.schule.test/v1" in text and "0,30 von 0,50" in text and "sk-…abcd" not in text


def test_azubi_in_admin_gruppe_bleibt_azubi(client, zugang):
    einstellungen(lambda s: s["rollen"].update(admin_benutzer=["admin1", "anna"]))
    anmelden(client, "anna")
    assert rollen(client)["admin"] is False and client.get("/system").location.endswith("/zugang")


def test_key_wird_einmal_gezeigt_alter_gesperrt(client, zugang, web):
    anmelden(client, "anna")
    r = client.post("/zugang/neu", data={"csrf": csrf(client), "projekt": "azubis"})
    assert "sk-NEUERKEY123456wxyz" in r.text and r.headers["Cache-Control"] == "no-store"
    assert zugang.pfade() == ["/key/info", "/key/update", "/key/block", "/key/generate"]
    umbenannt, gesperrt, neu = (d for p, d in zugang.aufrufe[1:])
    assert umbenannt["key"] == gesperrt["key"] == "a" * 64 and umbenannt["key_alias"].startswith("azubi-1234abcd-ersetzt-")
    assert neu["key_alias"] == "azubi-1234abcd" and neu["spend"] == 0.3 and neu["team_id"] == "team-1"
    assert neu["max_budget"] == 0.5 and neu["budget_duration"] == "1d"
    gespeichert = open(kigw.WEBDATA).read() + open(kigw.AZUBIS).read() + open(web.LOGFILE).read()
    assert "NEUERKEY" not in gespeichert and kigw.key_token("sk-NEUERKEY123456wxyz") in gespeichert
    text = client.get("/zugang").text                 # danach nur noch maskiert
    assert "sk-…wxyz" in text and "NEUERKEY" not in text and "Neuen Key erzeugen" in text
    client.post("/zugang/neu", data={"csrf": csrf(client), "projekt": "azubis"})
    assert zugang.aufrufe[-3][1]["key"] == kigw.key_token("sk-NEUERKEY123456wxyz")   # sperrt den neuesten


def test_neuer_key_ohne_freigabe_heute_bleibt_gesperrt(client, zugang):
    zugang.gesperrt = True
    anmelden(client, "anna")
    r = client.post("/zugang/neu", data={"csrf": csrf(client), "projekt": "azubis"})
    assert "sk-NEUERKEY123456wxyz" in r.text
    assert zugang.aufrufe[-1] == ("/key/block", {"key": kigw.key_token("sk-NEUERKEY123456wxyz")})


def test_hoechstens_fuenf_keys_am_tag(client, zugang):
    anmelden(client, "anna")
    for _ in range(6):
        r = client.post("/zugang/neu", data={"csrf": csrf(client), "projekt": "azubis"}, follow_redirects=True)
    assert "Heute wurden schon 5 neue Keys erzeugt" in r.text and zugang.pfade().count("/key/generate") == 5


def test_fremdes_projekt_und_ohne_csrf(client, zugang):
    anmelden(client, "anna")
    assert client.post("/zugang/neu", data={"csrf": csrf(client), "projekt": "lehrkraefte"}).status_code == 403
    assert client.post("/zugang/neu", data={"projekt": "azubis"}).status_code == 400
    assert zugang.aufrufe == []


def test_fehler_beim_erzeugen_stellt_alten_key_wieder_her(client, zugang):
    zugang.fehler = True
    anmelden(client, "anna")
    r = client.post("/zugang/neu", data={"csrf": csrf(client), "projekt": "azubis"}, follow_redirects=True)
    assert "konnte gerade nicht erzeugt werden" in r.text
    assert zugang.pfade()[:6] == ["/key/info", "/key/update", "/key/block", "/key/generate", "/key/update", "/key/unblock"]
    assert zugang.aufrufe[4][1]["key_alias"] == "azubi-1234abcd"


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
    r = client.post("/einstellungen/verteilung", data={"csrf": csrf(client), "adresse": ""}, follow_redirects=True)
    assert "Mein KI-Zugang" in r.text and kigw.lade_settings()["verteilung"]["home"] is False
    r = client.post("/einstellungen/verteilung", data={"csrf": csrf(client), "adresse": "", "home": "1"}, follow_redirects=True)
    assert "Nicht gespeichert" in r.text


# ---------------------------------------------------------------- Freigaben
def tag(n):
    return (dt.date.today() + dt.timedelta(days=n)).isoformat()


def webdaten():
    return json.load(open(kigw.WEBDATA))


def test_neue_freigabe(client, web):
    anmelden(client, "tlehrer")
    text = client.get("/freigabe/neu").text
    assert text.index('value="fi23a"') < text.index("Weitere Klasse suchen") < text.index('value="fi23b"')
    assert 'data-name="fi23b" hidden' in text                 # fremde Klassen erst über die Suche
    r = client.post("/freigabe/neu", data={"csrf": csrf(client), "titel": " Web  Projekt ", "klasse": ["fi23b", "fi23a"],
                                           "budget": "1,50", "tag": [tag(3), tag(-2)], "von": tag(5), "bis": tag(6),
                                           "wt": list("0123456")})
    i = r.location.rsplit("/", 1)[1]
    assert i.startswith("f-") and "Web" not in i
    f = webdaten()["freigaben"][i]
    assert f["titel"] == "Web Projekt" and f["klassen"] == ["fi23a", "fi23b"] and f["budget"] == 1.5
    assert f["lehrkraefte"] == ["tlehrer"] and webdaten()["termine"][i] == [tag(3), tag(5), tag(6)]
    protokoll = open(web.LOGFILE).read()
    assert "tlehrer (" in protokoll and "Lehrer" in protokoll and "fi23a, fi23b" in protokoll
    seite = client.get(f"/freigabe/{i}").text
    assert "Web Projekt" in seite and "werden aus linuxmuster geladen" in seite


@pytest.mark.parametrize("falsch, meldung", [
    ({"titel": ""}, "Titel"), ({"titel": "x" * 61}, "Titel"), ({"klasse": "gibtsnicht"}, "gibt es in linuxmuster nicht"),
    ({"tag": []}, "mindestens einen Tag"), ({"tag": tag(-1)}, "mindestens einen Tag"), ({"tag": "x"}, "Datum"),
    ({"budget": "50"}, "Tagesbudget"), ({"budget": "0"}, "Tagesbudget"), ({"von": tag(1), "bis": tag(900)}, "ein Jahr")])
def test_neue_freigabe_prueft_eingaben(client, falsch, meldung):
    anmelden(client, "tlehrer")
    r = client.post("/freigabe/neu", data={"csrf": csrf(client), "titel": "Gut", "klasse": "fi23a", "budget": "0,5",
                                           "tag": tag(1), **falsch})
    assert "Nicht gespeichert" in r.text and meldung in r.text and len(webdaten()["freigaben"]) == 2


def test_freigaben_nur_fuer_lehrkraefte(client):
    anmelden(client, "admin1")
    assert client.get("/freigabe/neu").status_code == 403
    assert client.get("/freigabe/f-tl").status_code == 403
    assert client.get("/").location.endswith("/system")


def test_freigabe_aendern_und_beenden(client):
    anmelden(client, "tlehrer")
    d = {"csrf": csrf(client)}
    client.post("/freigabe/f-tl/aendern", data={**d, "titel": "Neu", "klasse": "fi23b", "budget": "2"})
    f = webdaten()["freigaben"]["f-tl"]
    assert (f["titel"], f["klassen"], f["budget"], f["lehrkraefte"]) == ("Neu", ["fi23b"], 2.0, ["tlehrer"])
    client.post("/freigabe/f-tl/termine", data={**d, "aktion": "tag", "tag": tag(4)})
    assert webdaten()["termine"]["f-tl"] == [tag(1), tag(4)]
    client.post("/freigabe/f-tl/termine", data={**d, "aktion": "alle_loeschen"})
    assert webdaten()["termine"]["f-tl"] == []
    assert "Beendet" in client.get("/").text and "ist beendet" in client.get("/freigabe/f-tl").text


def test_verschwundene_klasse_bleibt_und_wird_gemeldet(client):
    V = json.load(open(kigw.VERZEICHNIS))
    del V["klassen"]["fi23a"]
    kigw.json_schreiben(kigw.VERZEICHNIS, V)
    anmelden(client, "tlehrer")
    assert "gibt es in linuxmuster nicht mehr" in client.get("/freigabe/f-tl").text
    client.post("/freigabe/f-tl/aendern", data={"csrf": csrf(client), "titel": "x", "klasse": "fi23a", "budget": "1"})
    assert webdaten()["freigaben"]["f-tl"]["titel"] == "x"


def test_azubis_suchen_dazunehmen_abwaehlen(client, ldap):
    anmelden(client, "tlehrer")
    d = {"csrf": csrf(client)}
    f = lambda: webdaten()["freigaben"]["f-tl"]
    assert "mindestens zwei" in client.post("/freigabe/f-tl/suche", data={**d, "suche": "c"}).text
    assert "Çelik" in client.post("/freigabe/f-tl/suche", data={**d, "suche": "çe"}).text
    assert "Niemand gefunden" in client.post("/freigabe/f-tl/suche", data={**d, "suche": "*)(sn=*"}).text
    assert "cem" not in open(kigw.WEBDATA).read() + open(kigw.VERZEICHNIS).read()         # Suche speichert nichts
    client.post("/freigabe/f-tl/azubi", data={**d, "sam": "cem", "aktion": "dazu"})
    client.post("/freigabe/f-tl/azubi", data={**d, "sam": "tlehrer", "aktion": "dazu"})   # keine Lehrkräfte
    client.post("/freigabe/f-tl/azubi", data={**d, "sam": "anna", "aktion": "ohne"})
    assert f()["dazu"] == ["cem"] and f()["ohne"] == ["anna"]
    assert "Wieder dazu" in client.get("/freigabe/f-tl").text
    client.post("/freigabe/f-tl/azubi", data={**d, "sam": "anna", "aktion": "dazu"})
    client.post("/freigabe/f-tl/azubi", data={**d, "sam": "cem", "aktion": "ohne"})
    assert f()["dazu"] == [] and f()["ohne"] == []


# ---------------------------------------------------------------- Eine Freigabe pro Klasse und Tag, andere erhöhen
@pytest.fixture
def klasse_heute(web, monkeypatch):
    """tlehrer hat fi23a heute freigegeben (0,50 €). anna hat 0,25 € verbraucht."""
    d = webdaten()
    d["termine"] = {"f-tl": [tag(0), tag(1)], "f-mu": [tag(5)]}
    d["freigaben"]["f-tl"]["lehrkraft"], d["freigaben"]["f-tl"]["angelegt"] = "Theo Lehrer", "2026-01-01"
    kigw.json_schreiben(kigw.WEBDATA, d)
    kigw.json_schreiben(kigw.AZUBIS, {"team_id": "t1", "keys": {"anna": {"alias": "azubi-1", "token": "a" * 64}}})
    monkeypatch.setattr(kigw, "verbrauch_heute", lambda dienst, heute: {"azubi-1": 0.25})


def erhoeht():
    return [(e["name"], e["um"]) for e in webdaten().get("erhoeht", {}).get(tag(0), {}).get("anna", [])]


def test_tag_ist_vergeben(client, klasse_heute):
    anmelden(client, "mueller")
    text = client.get("/freigabe/neu").text
    assert f'"{tag(0)}": "Theo Lehrer"' in text                                          # Kalender im Formular
    d = {"csrf": csrf(client), "titel": "Zweite", "klasse": "fi23a", "budget": "1"}
    r = client.post("/freigabe/neu", data={**d, "tag": tag(1)})
    assert "Nicht gespeichert" in r.text and "fi23a von Theo Lehrer" in r.text and len(webdaten()["freigaben"]) == 2
    r = client.post("/freigabe/neu", data={**d, "tag": [tag(1), tag(2)]}, follow_redirects=True)
    assert "Schon freigegeben, daher nicht eingetragen" in r.text and "schon freigegeben von Theo Lehrer" in r.text
    (i,) = set(webdaten()["freigaben"]) - {"f-tl", "f-mu"}
    assert webdaten()["termine"][i] == [tag(2)]
    client.post(f"/freigabe/{i}/termine", data={**d, "aktion": "tag", "tag": tag(1)})
    assert webdaten()["termine"][i] == [tag(2)]
    r = client.post("/freigabe/neu", data={**d, "klasse": ["fi23a", "fi23b"], "tag": tag(1)}, follow_redirects=True)
    assert "Für einzelne Klassen schon freigegeben" in r.text                            # fi23b ist noch frei
    assert webdaten()["klassentage"]["fi23a"][tag(1)] == "f-tl" and webdaten()["klassentage"]["fi23b"][tag(1)] != "f-tl"


def test_zurueckgegebener_tag_ist_wieder_frei(client, klasse_heute):
    anmelden(client, "tlehrer")
    client.post("/freigabe/f-tl/termine", data={"csrf": csrf(client), "aktion": "tag", "tag": tag(1)})
    client.get("/logout")
    anmelden(client, "mueller")
    client.post("/freigabe/f-mu/termine", data={"csrf": csrf(client), "aktion": "tag", "tag": tag(1)})
    assert tag(1) in webdaten()["termine"]["f-mu"] and webdaten()["klassentage"]["fi23a"][tag(1)] == "f-mu"


def test_einzeln_und_alle_erhoehen(client, klasse_heute):
    anmelden(client, "tlehrer")
    d = {"csrf": csrf(client)}
    assert "0,25 von 0,50" in client.get("/freigabe/f-tl").text
    client.post("/freigabe/f-tl/budget", data={**d, "sam": "anna"})
    client.post("/freigabe/f-tl/budget", data={**d, "sam": "*alle*"})
    client.post("/freigabe/f-tl/budget", data={**d, "sam": "cem"})                       # nicht in der Freigabe
    assert [um for _, um in erhoeht()] == [0.5, 0.5] and "Lehrer" in erhoeht()[0][0]
    assert "0,25 von 1,50" in client.get("/freigabe/f-tl").text
    for _ in range(6):
        r = client.post("/freigabe/f-tl/budget", data={**d, "sam": "anna"}, follow_redirects=True)
    assert "schon an der Obergrenze" in r.text and "0,25 von 4,00" in r.text and sum(um for _, um in erhoeht()) == 3.5


def test_fremde_lehrkraft_erhoeht_nur_die_ganze_klasse(client, klasse_heute):
    anmelden(client, "mueller")                               # nicht in fi23a eingeschrieben, hat heute nicht freigegeben
    d = {"csrf": csrf(client)}
    text = client.get("/klasse/fi23a").text
    assert "Theo Lehrer" in text and "Anna" not in text and "0,25" not in text and "1 Azubis" in text
    assert client.post("/klasse/fi23a/budget", data={**d, "sam": "anna"}).status_code == 403
    assert client.post("/freigabe/f-mu/budget", data={**d, "sam": "anna"}).status_code == 403
    assert "0,25" not in client.get("/freigabe/f-mu").text
    client.post("/klasse/fi23a/budget", data={**d, "sam": "*alle*"})
    ((name, um),) = erhoeht()
    assert um == 0.5 and "Mueller" in name
    assert client.get("/klasse/gibtsnicht").status_code == 404
    assert client.get("/klasse?name=fi23a").location.endswith("/klasse/fi23a")


def test_eingeschriebene_lehrkraft_sieht_namen(client, klasse_heute):
    V = json.load(open(kigw.VERZEICHNIS))
    V["klassen"]["fi23a"]["lehrkraefte"].append("mueller")
    kigw.json_schreiben(kigw.VERZEICHNIS, V)
    anmelden(client, "mueller")
    assert "/klasse/fi23a" in client.get("/").text                                       # „Klassen heute“
    assert "Anna" in client.get("/klasse/fi23a").text
    client.post("/klasse/fi23a/budget", data={"csrf": csrf(client), "sam": "anna"})
    assert len(erhoeht()) == 1 and "€ Vor Mueller" in client.get("/klasse/fi23a").text


def test_kein_erhoehen_bei_schuldeckel_und_ohne_freigabe(client, klasse_heute):
    anmelden(client, "mueller")
    d = {"csrf": csrf(client), "sam": "*alle*"}
    assert "Heute ist niemand freigegeben" in client.post("/klasse/fi23b/budget", data=d, follow_redirects=True).text
    kigw.json_schreiben(kigw.DECKEL, {"gesperrt": "Tagesdeckel erreicht", "tag": 15, "tag_max": 15, "woche": 15, "woche_max": 75})
    assert "Schul-Deckel ist erreicht" in client.post("/klasse/fi23a/budget", data=d, follow_redirects=True).text
    assert erhoeht() == []


def test_tage_einer_gesperrten_lehrkraft_sind_frei(client, klasse_heute):
    V = json.load(open(kigw.VERZEICHNIS))
    kigw.json_schreiben(kigw.VERZEICHNIS, {**V, "lk_weg": ["tlehrer"]})
    anmelden(client, "admin1")
    assert "Ausgesetzte Freigaben" in client.get("/system").text and "KI bei tlehrer" in client.get("/system").text
    client.get("/logout")
    anmelden(client, "mueller")
    assert "nicht freigegeben" in client.get("/klasse/fi23a").text
    client.post("/freigabe/f-mu/termine", data={"csrf": csrf(client), "aktion": "tag", "tag": tag(0)})
    d = webdaten()
    assert d["klassentage"]["fi23a"][tag(0)] == "f-mu" and "lk_weg" not in json.dumps(d)
    kigw.json_schreiben(kigw.VERZEICHNIS, V)                  # Konto wieder frei: der vergebene Tag bleibt vergeben
    assert kigw.belegung(webdaten(), dt.date.today())["fi23a"] == {tag(0): "f-mu", tag(1): "f-tl", tag(5): "f-mu"}


def test_startseite_meldet_ausgesetzte_freigabe(client, klasse_heute):
    V = json.load(open(kigw.VERZEICHNIS))
    V["klassen"]["fi23a"]["lehrkraefte"] = ["mueller"]
    kigw.json_schreiben(kigw.VERZEICHNIS, V)
    anmelden(client, "mueller")
    assert "ausgesetzt" not in client.get("/").text
    kigw.json_schreiben(kigw.VERZEICHNIS, {**V, "lk_weg": ["tlehrer"]})
    t = client.get("/").text
    link = f"/freigabe/neu?klasse=fi23a&amp;tag={tag(0)}&amp;tag={tag(1)}"
    assert "Die Freigabe von Theo Lehrer ist ausgesetzt" in t and link in t
    t = client.get(link.replace("&amp;", "&") + "&klasse=erfunden").text
    assert t.count(" checked") == 8 and "erfunden" not in t                               # Klasse, 2 Tage, Mo bis Fr
    client.post("/freigabe/neu", data={"csrf": csrf(client), "titel": "Vertretung", "klasse": "fi23a", "budget": "1", "tag": tag(0)})
    t = client.get("/").text
    assert f"tag={tag(0)}" not in t and f"tag={tag(1)}" in t                              # übernommener Tag fällt weg
    kigw.json_schreiben(kigw.VERZEICHNIS, {**V, "lk_weg": ["tlehrer"], "klassen": {**V["klassen"], "fi23a": {"lehrkraefte": []}}})
    assert "Theo Lehrer ist ausgesetzt" not in client.get("/").text                       # nur für Lehrkräfte der Klasse


def test_eigene_ausgesetzte_freigabe_ist_nicht_beendet(client, klasse_heute):
    kigw.json_schreiben(kigw.VERZEICHNIS, {**json.load(open(kigw.VERZEICHNIS)), "lk_weg": ["tlehrer"]})
    anmelden(client, "tlehrer")                               # Konto wieder frei, stündliche Prüfung steht noch aus
    t = client.get("/").text
    assert "ausgesetzt</span>" in t and "<h2>Beendet</h2>" not in t
    assert "Ihr Konto war in linuxmuster gesperrt" in client.get("/freigabe/f-tl").text


def test_freigabe_nur_mit_lehrkraft_rolle(client):
    anmelden(client, "admin1")
    assert client.get("/freigabe/neu").status_code == 403
    r = client.post("/freigabe/neu", data={"csrf": csrf(client), "titel": "x", "klasse": "fi23a", "budget": "1", "tag": tag(1)})
    assert r.status_code == 403 and set(webdaten()["freigaben"]) == {"f-tl", "f-mu"}


def test_klassenseite_nur_fuer_lehrkraefte(client, klasse_heute):
    anmelden(client, "admin1")
    assert client.get("/klasse/fi23a").status_code == client.get("/klasse?name=fi23a").status_code == 403


def test_erste_aenderung_nach_dem_update_raeumt_auf(client):
    d = webdaten()
    d.update(erhoehungen={"f-tl": {}}, neue_keys={"f-tl": {"anna": {}}, "lehrkraefte": {"tlehrer": {}}})
    kigw.json_schreiben(kigw.WEBDATA, d)
    anmelden(client, "tlehrer")
    client.post("/freigabe/f-tl/termine", data={"csrf": csrf(client), "aktion": "tag", "tag": tag(3)})
    d = webdaten()
    assert "erhoehungen" not in d and set(d["neue_keys"]) == {"lehrkraefte"} and tag(3) in d["klassentage"]["fi23a"]


def test_abgleich_knopf_und_bestaetigung(client):
    anmelden(client, "tlehrer")
    client.post("/abgleich", data={"csrf": csrf(client), "bestaetigt": "1"})
    assert webdaten()["abgleich_anfordern"] and "abgleich_bestaetigt" not in webdaten()    # nur Admins bestätigen
    client.get("/logout")
    V = json.load(open(kigw.VERZEICHNIS))
    V.update(fehler={"seit": "gestern", "text": "nicht erreichbar"}, zurueckgestellt={"azubis": {"anzahl": 7, "von": 9}})
    kigw.json_schreiben(kigw.VERZEICHNIS, V)
    anmelden(client, "admin1")
    text = client.get("/system").text
    assert "nicht erreichbar" in text and "7 von 9" in text and "Fehlende Konten bestätigen" in text
    client.post("/abgleich", data={"csrf": csrf(client), "bestaetigt": "1", "zurueck": "system"})
    assert webdaten()["abgleich_bestaetigt"] == webdaten()["abgleich_anfordern"]


def test_altes_projekt_im_web_aendern(client):
    kigw.json_schreiben(kigw.ALTPROJEKTE, {"projekte": {"p_ki_x": {
        "titel": "p_ki_x", "lehrkraefte": ["tlehrer"], "lehrkraft": "Lehrer", "klassen": ["fi23a"], "dazu": [], "ohne": [],
        "tage": [tag(1), tag(2)]}}})
    anmelden(client, "tlehrer")
    assert "p_ki_x" in client.get("/").text
    client.post("/freigabe/p_ki_x/termine", data={"csrf": csrf(client), "aktion": "tag", "tag": tag(1)})
    d = webdaten()
    assert kigw.freigabe_tage(d, "p_ki_x", kigw.freigaben(d)["p_ki_x"]) == {dt.date.fromisoformat(tag(2))}
    client.post("/freigabe/p_ki_x/aendern", data={"csrf": csrf(client), "titel": "Schön", "klasse": "fi23a", "budget": "1"})
    d = webdaten()
    f = kigw.freigaben(d)["p_ki_x"]
    assert f["titel"] == "Schön" and kigw.freigabe_tage(d, "p_ki_x", f) == {dt.date.fromisoformat(tag(2))}
