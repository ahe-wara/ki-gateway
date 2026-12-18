# Mitmachen

Rückmeldungen aus anderen Schulen sind das Wichtigste: Fehler und Wünsche bitte als Issue.
Sicherheitslücken nicht öffentlich, sondern wie in [SECURITY.md](SECURITY.md) beschrieben.

## Entwickeln

- Ziel ist Ubuntu 24.04 mit den Paketen der Distribution (keine pip-Abhängigkeiten auf dem Gateway).
- Tests: `apt install python3-pytest python3-flask python3-ldap3 python3-psycopg2 python3-requests shellcheck`,
  dann `python3 -m pytest -q tests`. Codeprüfung: `pipx run ruff check .`
- Alles, was Lehrkräfte oder Admins einstellen, gehört in die Web-Oberfläche, nicht in Konfigurationsdateien.
- Die Web-Oberfläche läuft ohne Root-Rechte; Schritte mit Root-Rechten nur über Aufträge an `helper.py`.
- Eingaben, die in Konfigurationen, Shell-Skripte oder LDAP-Filter gelangen, immer prüfen (siehe `kigw.py`) und dafür einen Test schreiben.
- Texte in der Oberfläche: kurz, Deutsch, ohne Fachjargon.

## Neue Version

1. `VERSION` erhöhen und Abschnitt `## X.Y.Z` in `CHANGELOG.md` schreiben
2. Pull Request, Prüfung muss grün sein
3. Nach dem Mergen Tag setzen: `git tag vX.Y.Z && git push origin vX.Y.Z` – die Pipeline baut das Release
