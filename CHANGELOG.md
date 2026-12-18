# Änderungen

Versionen `0.x` sind Vorabversionen. Ab `1.0.0` gilt: neue Hauptversion nur bei Änderungen, die Handarbeit beim Update brauchen.

## 0.9.4

Sicherheit (Ergebnis des Sicherheits-Reviews):

- **Server-Skript neu herunterladen und auf dem linuxmuster-Server erneut ausführen**
  (Einstellungen → Verteilung → „Skript herunterladen“). Das bisherige Verteil-Skript schrieb als root in die
  Home-Laufwerke und folgte dabei Verknüpfungen (Symlinks): Wer im eigenen Home-Laufwerk eine Verknüpfung anlegen
  kann, hätte damit beliebige Dateien auf dem linuxmuster-Server überschreiben und übernehmen können. Jetzt wird
  keiner Verknüpfung mehr gefolgt, Namen und Größe der abgeholten Dateien werden geprüft, und Dateien gehen nur an
  Azubis und Lehrkräfte.
- CSV-Export der Abrechnung: Texte aus linuxmuster werden nicht mehr als Excel-Formeln ausgeführt.

## 0.9.3

- Anmeldung gebremst: nach 5 Fehlversuchen pro Konto oder 20 pro Adresse 15 Minuten Pause; linuxmuster wird dann nicht
  mehr gefragt (schützt Passwörter und verhindert Kontosperren)
- Löschfrist für Einzelbuchungen (Einstellungen → Budgets und Deckel → Datenschutz): nachts werden ältere Buchungen gelöscht,
  die Monatssummen der Abrechnung bleiben im Archiv
- Die Verwaltung von Caddy ist nur noch für root erreichbar (Socket statt TCP-Port 2019)

## 0.9.2

- Release-Pipeline: Pakete und Prüfsummen baut nur noch GitHub (Tag `vX.Y.Z`), mit Herkunftsnachweis bei öffentlichem Repo
- Codeprüfung mit ruff in der Pipeline; Dependabot meldet neue Versionen von LiteLLM und GitHub-Actions
- CHANGELOG, Vorlagen für Fehlermeldungen und Wünsche, Hinweise zum Mitmachen

## 0.9.1

- 140 Unit-Tests ohne Server und automatische Prüfung bei jedem Push
- Behoben: `schul-modell` konnte auf einen Anbieter mit unsicherer Adresse zeigen

## 0.9.0

Erste Vorabversion: Einrichtung und Einstellungen im Browser, mehrere KI-Anbieter mit Euro-Preisen und Ausweichmodell,
Projekte mit Laufzeit und Kalender, Budgets und Deckel, Lehrkräfte-Keys, Abrechnung, Verteilung in die Home-Laufwerke,
HTTPS (selbst signiert, Let's Encrypt, eigenes Zertifikat, hinter Reverse Proxy), Update und Sicherung über die Web-Oberfläche.
