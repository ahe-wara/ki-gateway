# Änderungen

Versionen `0.x` sind Vorabversionen. Ab `1.0.0` gilt: neue Hauptversion nur bei Änderungen, die Handarbeit beim Update brauchen.

## 1.0.0-rc8

**Sicherheitsupdate:** Bisher prüfte das Gateway Konto und Rollen nur beim Anmelden. Wer schon angemeldet war, konnte nach einer
Sperre weiterarbeiten, solange er alle 8 Stunden etwas anklickte. Nach dem Update müssen sich alle einmal neu anmelden, auch der
Admin, der das Update im Browser startet.

- **Gesperrtes oder gelöschtes Konto:** Laufende Anmeldungen enden mit der stündlichen Prüfung, sofort mit „Jetzt aktualisieren“.
  Das gilt für Lehrkräfte, Azubis, Admins und Abrechnung. Nach dem Entsperren ist eine neue Anmeldung nötig.
- **Entzogene Rollen:** Wer unter „Rollen“ herausgenommen wird, verliert die Rechte sofort. Wer eine eingetragene Gruppe in linuxmuster
  verlässt, wird mit der stündlichen Prüfung abgemeldet.
- **Höchstens 12 Stunden** je Anmeldung, egal wie oft geklickt wird. „Abmelden“ macht die Anmeldung auch auf dem Server ungültig.
- Ist linuxmuster gestört, wird niemand abgemeldet. Fehlen viele angemeldete Konten auf einmal, bestätigt erst ein Admin.
  Der Einrichtungscode funktioniert weiter als Notfallzugang, auch wenn alle Admin-Konten gesperrt sind.

## 1.0.0-rc7

- **Ausgesetzte Freigaben:** Ist das Konto einer Lehrkraft gesperrt oder gelöscht, heißen ihre Freigaben jetzt „ausgesetzt“ statt „beendet“.
  Wer in der Klasse eingeschrieben ist, sieht das auf der Startseite mit den betroffenen Tagen und kann sie mit einem Klick selbst freigeben.
- Liefert linuxmuster keine einzige Lehrkraft, gilt das als Störung: Der letzte Stand gilt weiter, keine Freigabe wird ausgesetzt.

## 1.0.0-rc6

- **Freigaben enden mit dem Konto der Lehrkraft:** Ist es in linuxmuster gesperrt oder gelöscht, enden ihre Freigaben bei der nächsten
  stündlichen Prüfung oder sofort mit „Jetzt aktualisieren“. Die Tage sind für andere frei, „System“ nennt die beendeten Freigaben.
  Wird das Konto wieder freigegeben, gelten die restlichen Tage wieder, soweit sie niemand übernommen hat. Fehlen viele Konten auf
  einmal, bestätigt erst ein Admin.

## 1.0.0-rc5

**Beim Update bekommt jeder Azubi einmal einen neuen Key** und holt ihn unter „Mein KI-Zugang“ ab; die bisherigen Keys (einer je Freigabe)
werden gesperrt. Laufende Freigaben, Buchungen und die Abrechnung bleiben. Budget-Erhöhungen vom Tag des Updates entfallen.

- **Ein Key pro Azubi**, derselbe für alle Freigaben. Mehrere Freigaben vervielfachen das Tagesbudget nicht mehr.
- **Eine Freigabe pro Klasse und Tag:** Wer zuerst freigibt, legt das Budget fest. Andere Lehrkräfte sehen im Kalender „schon freigegeben von …“.
  Wird der Tag zurückgegeben, ist er wieder frei.
- **Erhöhen durch andere Lehrkräfte:** Startseite → „Klassen heute“. Einzelne Azubis oder die ganze Klasse, nur für heute, zusammen höchstens
  bis zur Obergrenze. Namen und Verbrauch sieht nur, wer in der Klasse eingeschrieben ist oder sie heute freigegeben hat.
- **Abrechnung nach Klasse und Lehrkraft:** Wer hat wie viel freigegeben oder erhöht, und was wurde davon verbraucht; einzelne Tage zum Aufklappen.
  Die CSV hat eine Zeile je Tag, Klasse, Lehrkraft und Aktion (neue Spalten). Monate vor dem Update erscheinen wie bisher.
- Gruppen ohne Klasse (AG): Wer an dem Tag schon über die eigene Klasse frei ist, läuft über diese Freigabe; die AG gibt die übrigen frei.
- Option Home-Laufwerk: Die Datei heißt jetzt `KI-Zugang-azubis.txt`. Das Server-Skript bleibt unverändert und räumt die alten Dateien weg.
- Keys ohne Freigabe seit über einem Jahr werden gelöscht, samt Zuordnung zum Anmeldenamen.

## 1.0.0-rc4

- **Freigaben statt linuxmuster-Projekte:** Lehrkräfte wählen unter „Neue Freigabe“ Klassen, Titel, Tage und Tagesbudget
  direkt im Gateway. Mehrere Klassen, einzelne Azubis dazunehmen oder abwählen, Gruppen ganz ohne Klasse. Eigene Klassen
  stehen zuerst, die übrigen findet die Suche. Änderungen stehen mit dem Namen der Lehrkraft im Protokoll.
- **Übergang:** Laufende `p_ki_`-Projekte gehen beim Update als Freigabe bis zu ihrem letzten Tag weiter, Keys, Buchungen und
  Abrechnung bleiben. Neue `p_ki_`-Projekte und die Terminliste `KI-Termine.csv` werden nicht mehr ausgewertet.
- **Weniger Last auf linuxmuster:** Klassen und Azubis nachts oder per „Jetzt aktualisieren“, gesperrte Konten stündlich. Tage,
  Budgets und Deckel steuert das Gateway weiter jede Minute, jetzt ohne LDAP. Gespeichert werden nur Azubis laufender Freigaben.
- **Keine Massensperrung:** Ist linuxmuster nicht erreichbar oder die Antwort leer, gilt der letzte Stand. Fehlen viele Konten
  auf einmal, bestätigt erst ein Admin. Beides steht auf der Seite „System“.
- Abrechnung mit Titel der Freigabe; die CSV hat am Ende eine Spalte „Kennung“.
- Einstellungen: Projekt-Präfix, Laufzeiten und Pfad der Terminliste entfallen. Das Server-Skript für das Home-Laufwerk
  überträgt keine Terminliste mehr; ein schon installiertes Skript funktioniert weiter.
- Behoben: Brach ein Lauf ab (z. B. LiteLLM startet gerade), konnten schon angelegte Keys vergessen werden und der nächste
  Lauf ausfallen. Leere Felder in der Abrechnungs-CSV enthalten kein einzelnes Anführungszeichen mehr.

## 1.0.0-rc3

- **Key-Abholung im Web:** Azubis melden sich mit ihrem linuxmuster-Konto an und holen ihren Key unter
  „Mein KI-Zugang“ selbst ab, Lehrkräfte dort ihren Lehrkräfte-Key. Pro Projekt: freigegebene Tage, Budget heute,
  API-Adresse, Modell und Beispiele (curl, Python, VS Code/OpenClaw). Auf dem linuxmuster-Server läuft dafür nichts.
- Key im Stil der KI-Anbieter: sonst nur maskiert, vollständig genau einmal beim Erzeugen (Kopieren, .txt). „Neuen Key
  erzeugen“ sperrt den alten sofort; Pseudonym, Projekt, Budget und der Verbrauch von heute gehen über. Höchstens 5 pro Tag.
- Ohne Home-Laufwerk speichert das Gateway keine Keys mehr im Klartext (nur Prüfsumme und letzte 4 Zeichen).
- Keys als Datei ins Home-Laufwerk (Server-Skript) sind jetzt optional, für neue Installationen aus. Bestehende
  Installationen mit Skript behalten sie, bis der Admin unter Einstellungen → Verteilung den Haken entfernt.
  Der Schritt „Verteilung“ im Assistenten ist optional.
- Abrechnung: ersetzte Keys zählen nicht doppelt als Azubi.

## 1.0.0-rc2

**Sicherheitsupdate:** Das Image enthält jetzt die aktuellen Sicherheitskorrekturen von Debian (u. a. libc, zstd).

- Seite „System“ zeigt, wenn auf der Release-Seite eine neuere Version liegt, und hebt Sicherheitsupdates hervor
  (Abfrage bei GitHub höchstens alle 6 Stunden; geht erst, wenn das Repository öffentlich ist).
- Wöchentlicher Sicherheitsscan (Trivy) von PostgreSQL, LiteLLM, Caddy und dem eigenen Image; Funde landen in
  einem Issue mit Label „sicherheit“.

## 1.0.0-rc1

Umbau auf Container (Schritt zu 1.0). Funktionen wie in 0.9.4.

- Alle Teile laufen als Container mit Docker Compose: Web-Oberfläche, kisync, Caddy, LiteLLM, PostgreSQL 17,
  Abholung (SSH) und Steuerung. Auf dem Rechner bleiben nur Docker und `install.sh`.
- Ein Image für alle eigenen Teile (`ghcr.io/ahe-wara/ki-gateway:<version>`), gebaut von der GitHub-Pipeline;
  die Unit-Tests laufen im selben Image. PostgreSQL, LiteLLM und Caddy mit festem Digest.
- Update im Web online (Versionsnummer, Image von ghcr.io) oder als Paket mit Image. Nur der Container
  „steuerung“ darf Docker steuern, die Web-Oberfläche nicht. Vor jedem Update automatische Sicherung; startet die
  neue Version nicht, laufen sofort wieder die vorigen Images.
- Übernahme von 0.9.x per Web-Update oder `install.sh`: Einstellungen, Keys, Datenbank, Zertifizierungsstelle und
  SSH-Host-Schlüssel bleiben. **Danach das Server-Skript neu laden und auf dem linuxmuster-Server ausführen**
  (Abholung jetzt über Port 2222, Benutzer `abholen`).
- Seite „System“ zeigt den Zustand der Container und wieder die LiteLLM-Version (vorher „Version ?“).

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
