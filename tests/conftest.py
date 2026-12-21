"""Gemeinsame Hilfen für die Unit-Tests.

Die Tests laufen ohne Server: Pfade zeigen in einen Temp-Ordner, linuxmuster (LDAP) und LiteLLM
werden nachgebildet. Benötigt (wie auf dem Gateway, Ubuntu 24.04):
  apt install python3-pytest python3-flask python3-ldap3 python3-psycopg2 python3-requests
Aufruf:  python3 -m pytest -q tests
"""
import datetime as dt
import json
import os
import re
import sys

import pytest

# im Image: KIGW_APP=/app (Tests laufen gegen den Code im Image)
APP = os.environ.get("KIGW_APP") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app")
sys.path.insert(0, APP)

import kigw  # noqa: E402

BASEDN = "DC=schule,DC=test"
PFADE = ["WEBDIR", "STATEDIR", "AUFTRAEGE", "JOBS", "JOBS_NEU", "UPLOADS", "RESULTS", "BACKUPS", "PUBLIC",
         "SECRETS", "KEYDIR", "TERMINEDIR"]


# ---------------------------------------------------------------- nachgebildetes linuxmuster
class Attr:
    def __init__(self, wert):
        self.value = wert
        self.values = wert if isinstance(wert, list) else ([] if wert is None else [wert])

    def __str__(self):
        return "" if self.value is None else str(self.value)


class Eintrag:
    def __init__(self, dn, **attrs):
        self.entry_dn = dn
        for k, v in attrs.items():
            setattr(self, k, Attr(v))


class FakeLDAP:
    """Versteht genau die Suchfilter, die das Gateway verwendet."""

    def __init__(self):
        self.benutzer = {}    # sam -> {rolle, vorname, nachname, klasse, status, gruppen: set}
        self.gruppen = {}     # cn -> {projekt: bool, admins: [], angelegt: date|None, mitglieder: set, untergruppen: set}
        self.klassen = {}     # cn -> eingeschriebene Lehrkräfte
        self.entries = []
        self.filter = []      # alle Suchen, zum Zählen
        self.kaputt = None    # "weg": nicht erreichbar, "leer": leere Antworten, "fehler": Suchfehler
        self.result = {"result": 0}

    # Daten anlegen
    def person(self, sam, rolle="student", klasse="", status="U", vorname="Vor", nachname=None):
        self.benutzer[sam] = {"rolle": rolle, "vorname": vorname, "nachname": nachname or sam.capitalize(),
                              "klasse": klasse, "status": status}
        if klasse:
            self.gruppe(klasse).setdefault("mitglieder", set()).add(sam)

    def gruppe(self, cn, projekt=False, admins=(), angelegt=None, mitglieder=(), untergruppen=()):
        g = self.gruppen.setdefault(cn, {"projekt": False, "admins": [], "angelegt": None, "mitglieder": set(),
                                         "untergruppen": set()})
        if projekt:
            g.update(projekt=True, admins=list(admins), angelegt=angelegt)
        g["mitglieder"] |= set(mitglieder)
        g["untergruppen"] |= set(untergruppen)
        return g

    @staticmethod
    def dn(cn):
        return f"CN={cn},OU=Gruppen,{BASEDN}"

    @staticmethod
    def udn(sam):
        return f"CN={sam},OU=Benutzer,{BASEDN}"

    def alle_mitglieder(self, cn, gesehen=None):
        gesehen = gesehen or set()
        if cn in gesehen or cn not in self.gruppen:
            return set()
        gesehen.add(cn)
        g = self.gruppen[cn]
        erg = set(g["mitglieder"])
        for u in g["untergruppen"] | {m for m in g["mitglieder"] if m in self.gruppen}:
            erg |= self.alle_mitglieder(u, gesehen)
        return {m for m in erg if m in self.benutzer}

    def _projekt(self, cn):
        g = self.gruppen[cn]
        klassen = sorted(m for m in g["mitglieder"] | g["untergruppen"] if m in self.gruppen)
        return Eintrag(self.dn(cn), cn=cn, sophomorixAdmins=g["admins"], sophomorixMemberGroups=klassen)

    def _user(self, sam):
        b = self.benutzer[sam]
        return Eintrag(self.udn(sam), cn=sam, sAMAccountName=sam, sophomorixRole=b["rolle"], givenName=b["vorname"],
                       sn=b["nachname"], sophomorixAdminClass=b["klasse"], sophomorixStatus=b["status"],
                       userAccountControl=b.get("uac", 512))

    def _klassen(self):
        return sorted(set(self.klassen) | {b["klasse"] for b in self.benutzer.values() if b["klasse"]})

    def search(self, base, filt, attributes=None):
        cn_aus_dn = lambda dn: re.match(r"CN=([^,]+)", dn).group(1)  # noqa: E731
        self.filter.append(filt)
        self.result = {"result": 1 if self.kaputt == "fehler" else 0}
        if self.kaputt:
            self.entries = []
            return False
        studenten = {s for s, b in self.benutzer.items() if b["rolle"] == "student"}
        if filt == "(&(objectClass=group)(sophomorixType=adminclass))":
            self.entries = [Eintrag(self.dn(k), cn=k, sophomorixAdmins=self.klassen.get(k, [])) for k in self._klassen()]
        elif m := re.fullmatch(r"\(&\(objectClass=user\)\(sophomorixRole=student\)\(sophomorixAdminClass=([^)]+)\)\)", filt):
            self.entries = [self._user(s) for s in sorted(studenten) if self.benutzer[s]["klasse"] == m.group(1)]
        elif m := re.fullmatch(r"\(&\(objectClass=user\)\(sophomorixRole=student\)\(\|((\(sAMAccountName=[^)*]+\))+)\)\)", filt):
            self.entries = [self._user(s) for s in sorted(studenten & set(re.findall(r"=([^)]+)\)", m.group(1))))]
        elif m := re.fullmatch(r"\(&\(objectClass=user\)\(sophomorixRole=student\)\(\|\(sn=([^*)]+)\*\).*\)\)", filt):
            b, t = self.benutzer, m.group(1).lower()
            self.entries = [self._user(s) for s in sorted(studenten)
                            if any(x.lower().startswith(t) for x in (s, b[s]["vorname"], b[s]["nachname"]))]
        elif filt == "(&(objectClass=group)(sophomorixType=project))":
            self.entries = [self._projekt(cn) for cn, g in sorted(self.gruppen.items()) if g["projekt"]]
        elif m := re.fullmatch(r"\(&\(objectClass=user\)\(\|((\(sAMAccountName=[^)*]+\))+)\)"
                               r"(\(memberOf:1\.2\.840\.113556\.1\.4\.1941:=([^)]+)\))?\)", filt):
            wer = self.alle_mitglieder(cn_aus_dn(m.group(4))) if m.group(4) else set(self.benutzer)
            self.entries = [self._user(s) for s in sorted(wer & set(re.findall(r"=([^)]+)\)", m.group(1))))]
        elif m := re.fullmatch(r"\(&\(objectClass=user\)\(sAMAccountName=([^)]+)\)\)", filt):
            self.entries = [self._user(m.group(1))] if m.group(1) in self.benutzer else []
        elif filt.startswith("(&(objectClass=user)(sophomorixRole=teacher)"):
            m = re.search(r"memberOf:1\.2\.840\.113556\.1\.4\.1941:=([^)]+)\)", filt)
            kandidaten = self.alle_mitglieder(cn_aus_dn(m.group(1))) if m else set(self.benutzer)
            if "(cn=gibt-es-nicht)" in filt:
                kandidaten = set()
            self.entries = [self._user(s) for s in sorted(kandidaten) if self.benutzer[s]["rolle"] == "teacher"]
        elif m := re.fullmatch(r"\(&\(objectClass=group\)\(cn=([^)]+)\)\)", filt):
            self.entries = [Eintrag(self.dn(m.group(1)), cn=m.group(1))] if m.group(1) in self.gruppen else []
        elif m := re.fullmatch(r"\(&\(distinguishedName=([^)]+)\)\(memberOf:1\.2\.840\.113556\.1\.4\.1941:=([^)]+)\)\)",
                               filt):
            sam, cn = cn_aus_dn(m.group(1)), cn_aus_dn(m.group(2))
            self.entries = [self._user(sam)] if sam in self.alle_mitglieder(cn) else []
        else:
            raise AssertionError(f"unbekannter LDAP-Filter im Test: {filt}")
        return bool(self.entries)

    def unbind(self):
        pass


# ---------------------------------------------------------------- nachgebildetes LiteLLM
class FakeLiteLLM:
    def __init__(self, master_key="", probelauf=False):
        self.aufrufe = []
        self.n = 0

    def post(self, pfad, daten):
        self.aufrufe.append((pfad, daten))
        if pfad == "/team/new":
            self.n += 1
            return {"team_id": f"team-{self.n}"}
        if pfad == "/key/generate":
            return {"key": "sk-" + daten["key_alias"]}
        return {}

    def pfade(self, pfad):
        return [d for p, d in self.aufrufe if p == pfad]


# ---------------------------------------------------------------- Umgebung
def grundeinstellungen():
    s = json.loads(json.dumps(kigw.STANDARD))
    s.update(einrichtung_fertig=True, standardmodell="dgpt/qwen-test", erledigt=["linuxmuster", "modelle", "rollen"],
             anbieter=[{"id": "dgpt", "name": "DeutschlandGPT", "art": "openai",
                        "api_base": "https://api.deutschlandgpt.de/v2", "api_version": "", "key_gesetzt": True,
                        "kosten_vom_anbieter": True, "avv": True, "verfuegbar": ["qwen-test", "gross"],
                        "von_hand": []}],
             modelle=[{"anbieter": "dgpt", "modell": "qwen-test", "azubis": True, "lehrkraefte": True,
                       "preis_ein": None, "preis_aus": None},
                      {"anbieter": "dgpt", "modell": "gross", "azubis": False, "lehrkraefte": True,
                       "preis_ein": None, "preis_aus": None}])
    s["ldap"].update(server="10.0.0.1", fingerprint="AA" * 32, basedn=BASEDN, binddn=f"CN=bind,{BASEDN}")
    s["https"].update(hostname="ki.schule.test")
    s["rollen"].update(admin_benutzer=["admin1"])
    s["lehrkraefte"].update(aktiv=False)
    s["verteilung"].update(home=True)            # Tests der Zugangsdateien; ohne: test_kisync, „ohne Home“
    return s


@pytest.fixture
def umgebung(tmp_path, monkeypatch):
    """Alle Pfade des Gateways im Temp-Ordner, Einrichtung abgeschlossen, ein Anbieter mit zwei Modellen."""
    return umgebung_anlegen(tmp_path, monkeypatch)


def umgebung_anlegen(tmp_path, monkeypatch):
    """wie die Vorlage „umgebung“, auch für die Klick-Demo (demo/bauen.py)"""
    basis = tmp_path / "ki-gateway"
    monkeypatch.setattr(kigw, "BASIS", str(basis))
    werte = {
        "WEBDIR": basis / "web", "STATEDIR": basis / "state", "AUFTRAEGE": basis / "auftraege",
        "JOBS": basis / "auftraege/jobs", "JOBS_NEU": basis / "auftraege/neu", "UPLOADS": basis / "auftraege/uploads",
        "RESULTS": basis / "results", "BACKUPS": basis / "backups", "PUBLIC": basis / "public",
        "ARCHIVDIR": basis / "archiv",
        "SECRETS": tmp_path / "etc/secrets", "KEYDIR": tmp_path / "srv/keys", "TERMINEDIR": tmp_path / "srv/termine",
        "SSHDIR": tmp_path / "etc/ssh", "LOGDIR": tmp_path / "log",
    }
    for name, pfad in werte.items():
        pfad.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(kigw, name, str(pfad))
    w, st = werte["WEBDIR"], werte["STATEDIR"]
    for name, pfad in {"SETTINGS": w / "settings.json", "WEBDATA": w / "web.json", "ANMELDUNGEN": w / "anmeldungen.json",
                       "SETUPCODE": w / "setup-code.sha256",
                       "STATE": st / "state.json", "AZUBIS": st / "azubis.json",
                       "LEHRKRAEFTE": st / "lehrkraefte.json", "DECKEL": st / "deckel.json",
                       "VERZEICHNIS": st / "verzeichnis.json", "ALTPROJEKTE": st / "altprojekte.json",
                       "SALTFILE": st / "salt", "ARCHIV": basis / "archiv/abrechnung.json",
                       "STATUS": basis / "results/status.json", "LETZTER_LAUF": st / "letzter-lauf.json"}.items():
        monkeypatch.setattr(kigw, name, str(pfad))
    kigw.json_schreiben(kigw.SETTINGS, grundeinstellungen())
    monkeypatch.setenv("RUNTIME_DIRECTORY", str(tmp_path))
    return tmp_path


@pytest.fixture
def ldap():
    return FakeLDAP()


def einstellungen(fn):
    """Einstellungen im Test ändern: einstellungen(lambda s: s["azubis"].update(tagesbudget=1.0))"""
    kigw.aendere_settings(fn)


@pytest.fixture
def heute():
    return dt.date(2026, 12, 14)     # ein Montag
