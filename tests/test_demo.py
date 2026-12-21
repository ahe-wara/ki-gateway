"""Klick-Demo (demo/bauen.py): läuft mit den aktuellen Vorlagen durch, alle Links zeigen auf gebaute Seiten."""
import datetime as dt
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "demo"))

import bauen  # noqa: E402


def test_demo_baut_alle_seiten(tmp_path, monkeypatch):
    ziel = tmp_path / "site"
    erg = bauen.bauen(str(ziel), tmp_path / "arbeit", monkeypatch, heute=dt.date.today())
    assert {"/", "/freigabe/neu", "/freigabe/f-demo-web1", "/klasse/fi23a", "/zugang"} <= set(erg["lehrkraft"])
    assert erg["azubi"] == ["/zugang"]
    assert {"/abrechnung", "/system", "/einstellungen/linuxmuster", "/einstellungen/rollen"} <= set(erg["admin"])

    seiten = {p.relative_to(ziel).as_posix(): p.read_text(encoding="utf-8") for p in ziel.rglob("*.html")}
    for name, text in seiten.items():
        ordner = os.path.dirname(name)
        for link in re.findall(r'href="([^"#:]+\.html)', text):
            assert os.path.normpath(os.path.join(ordner, link)).replace("\\", "/") in seiten, f"{name}: {link}"
        assert not re.search(r'href="/(?!/)', text), f"{name}: Link auf den Server"
        if name != "index.html":
            assert "Demo mit Beispieldaten" in text and "demoHinweis" in text, name
        assert not re.search(r"sk-demo-[0-9a-f]{8}", text), f"{name}: ganzer Key sichtbar"
    zugang = seiten["azubi/zugang.html"]
    assert "Webprojekt Lernfeld 10" in zugang and "https://ki.schule.example/v1" in zugang
    assert "Fatma" not in zugang                                  # Azubis sehen nur sich selbst
    assert "Petra Beispiel" in seiten["admin/abrechnung.html"]
