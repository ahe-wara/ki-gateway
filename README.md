# KI-Gateway – Anleitung für Admins

KI-Zugänge für Azubis und Lehrkräfte über einen oder mehrere KI-Anbieter (z. B. DeutschlandGPT, Mistral, eigener Ollama-Server), von den Lehrkräften pro Klasse freigegeben. Konten und Klassen kommen aus linuxmuster.
Alles Einstellbare geht im Browser. Nur die Erstinstallation ist ein Befehl.

> **Vorabversion (1.0.0-rc).** Entwickelt und getestet an einer Berufsschule in Baden-Württemberg mit linuxmuster.net 7.x
> (eine Schule, ein Server). Rückmeldungen über die Issues sind willkommen.

**Was es macht:** Eine Lehrkraft legt im Gateway eine Freigabe an: Klassen wählen, Titel, Tage im Kalender, Tagesbudget.
Jeder Azubi hat einen eigenen API-Key, der nur an freigegebenen Tagen und nur bis zum Tagesbudget funktioniert. Die
Azubis holen ihn einmal selbst im Gateway ab (Anmeldung mit dem linuxmuster-Konto, Seite „Mein KI-Zugang“) und nutzen ihn in jedem Werkzeug,
das die OpenAI-API spricht. Pro Klasse und Tag gibt es eine Freigabe: Mehrere Lehrkräfte können das Budget nicht versehentlich vervielfachen.
Schul-Deckel pro Tag/Woche, Lehrkräfte-Keys mit Monatsbudget und eine Abrechnung nach Klasse und Lehrkraft sind dabei.

**[Demo ansehen](https://ahe-wara.github.io/ki-gateway/):** die Oberfläche zum Durchklicken als Lehrkraft, Azubi oder Admin,
mit erfundenen Beispieldaten und ohne Installation (Eingaben haben dort keine Wirkung).

**Voraussetzungen:** linuxmuster.net 7.x (LDAPS, sophomorix), ein Ubuntu-24.04-Server im Schulnetz,
ein Vertrag mit einem KI-Anbieter (oder ein eigener Ollama/vLLM-Server).

**Datenschutz in Kürze:** Der KI-Anbieter sieht nur Pseudonyme (Key-Namen), keine Klarnamen. Auf dem Gateway speichert LiteLLM pro Anfrage
Zeitpunkt, Key, Modell, Tokens und Kosten, aber keine Inhalte der Anfragen. Klarnamen zeigt nur die Web-Oberfläche (aus linuxmuster).
Vor dem Einsatz: Auftragsverarbeitungsvertrag mit dem Anbieter, Eintrag ins Verarbeitungsverzeichnis, Löschfrist festlegen (siehe unten).

## 1. Installieren

Voraussetzung: frischer Server oder VM mit **Ubuntu 24.04**, 2 CPUs, 3 GB RAM, 20 GB Platte, Internetzugang, im Schulnetz erreichbar.
Frei sein müssen die Ports 80, 443 und 2222 (Abholung durch den linuxmuster-Server).

```bash
# Paket und Prüfsumme von der Release-Seite laden, dann:
sha256sum -c ki-gateway-1.0.0-rc1.tar.gz.sha256
tar xzf ki-gateway-1.0.0-rc1.tar.gz
sudo bash ki-gateway/install.sh
```

`install.sh` installiert bei Bedarf Docker, legt Geheimnisse und `/opt/ki-gateway/.env` an und startet alle Teile als Container.
Das dauert beim ersten Mal 5–10 Minuten (ca. 2 GB Images). Am Ende stehen die Adresse (`https://<IP>`) und ein **Einrichtungscode**.
`install.sh` darf jederzeit erneut laufen (richtet Rechte und Container, ändert keine Einstellungen und keine Geheimnisse).

### Von 0.9.x übernehmen

Entweder im Web unter **System** das Paket `ki-gateway-1.0.0-rc1.tar.gz` hochladen (wie jedes Update) oder auf dem Gateway
`sudo bash ki-gateway/install.sh` aus dem entpackten Paket. Einstellungen, Keys, Datenbank, Abrechnung, Zertifizierungsstelle
und SSH-Schlüssel bleiben; vorher wird gesichert. Die alten Dienste (systemd, Caddy auf dem Rechner) werden abgeschaltet.
**Danach einmal** unter Einstellungen → Verteilung das Server-Skript neu laden und auf dem linuxmuster-Server ausführen:
die Abholung läuft jetzt über Port 2222 statt 22.

## 2. Einrichten im Browser

Bilder der Oberfläche: [Einstellungen](docs/einstellungen.png), [System](docs/system.png), [Mein KI-Zugang (Azubis)](docs/mein-ki-zugang.png),
[Neue Freigabe](docs/freigabe-neu.png), [Freigabe mit Kalender](docs/freigabe.png), [Verbrauch und Budget](docs/freigabe-budget.png),
[Klasse heute](docs/klasse.png),
[Abrechnung](docs/abrechnung.png).

Adresse öffnen, die Zertifikatswarnung einmal bestätigen, Einrichtungscode eingeben. Der Assistent hat sechs Schritte:

| Schritt | Was | Hinweis |
|---|---|---|
| linuxmuster | Server-Adresse, „Zertifikat holen“, Fingerabdruck vergleichen, Lese-Benutzer | Fingerabdruck auf dem Server: `openssl x509 -in /etc/linuxmuster/ssl/server.cert.pem -noout -fingerprint -sha256`. Lese-Benutzer: `global-binduser`, Passwort in `/etc/linuxmuster/.secret/global-binduser`. Verbindung nur per LDAPS (636). |
| Anbieter und Modelle | Anbieter aus Vorlage hinzufügen (DeutschlandGPT, OpenAI-kompatibel, Mistral, OpenAI, Anthropic, Gemini, Azure, lokaler Server), Adresse und Key eintragen, „Testen und speichern“. Danach in der Tabelle Modelle für Azubis/Lehrkräfte freigeben, Standard- und optional Ausweichmodell wählen | Keys liegen nur in `/opt/ki-gateway/.env` (nur root). Freigabe erst nach Haken „Datenschutz geprüft“. Meldet der Anbieter die Kosten in Euro (DeutschlandGPT: `usage.cost`), Haken „meldet Kosten“ setzen; sonst pro Modell Euro je 1 Mio. Tokens eintragen (0 bei eigenem Server). „schul-modell“ zeigt immer auf das Standardmodell; fällt es aus, antwortet das Ausweichmodell. „Testanfrage senden“ prüft den ganzen Weg. |
| HTTPS | Hostname, Zertifikat: selbst signiert, Let's Encrypt, eigenes hochladen oder hinter Reverse Proxy | Hostname im linuxmuster-DNS eintragen. Bei „selbst signiert“ das CA-Zertifikat (Link auf der Seite) auf die Schulrechner verteilen. Reverse Proxy: siehe unten. |
| Budgets und Deckel | Tagesbudget (Vorschlag für neue Freigaben), Obergrenze, Erhöhung, Schul-Deckel, Lehrkräfte-Keys | Werte wie in der Präsentation vorbelegt (0,50 €/Tag, 15 €/Tag und 75 €/Woche Schule, 10 €/Monat Lehrkraft). |
| Rollen | Admins und Abrechnung (linuxmuster-Gruppe und/oder Benutzer), Schulname, Logo | Mindestens ein Admin ist Pflicht. |
| Verteilung (optional) | Keys zusätzlich als Datei ins Home-Laufwerk: Adresse des Gateways für den Server, Skript für den Server | Nur wenn gewünscht: Haken „Key zusätzlich ins Home-Laufwerk legen“, Skript herunterladen, auf den linuxmuster-Server kopieren, dort `bash ki-gateway-server.sh` als root, danach löschen. Ohne Haken speichert das Gateway keine Keys im Klartext. |

„Einrichtung abschließen“ verbraucht den Code. Danach Anmeldung mit dem linuxmuster-Konto.
Alle Formulare gibt es später unter **Einstellungen** (nur Admins).

### Hinter OPNsense/HAProxy

1. OPNsense: Zertifikat für z. B. `ki.schule.de` per ACME-Plugin (Let's Encrypt, bei internem Namen per DNS-Prüfung).
2. HAProxy: Frontend 443 mit diesem Zertifikat, Backend `GATEWAY-IP:443` mit SSL (Zertifikatsprüfung aus oder CA-Zertifikat des Gateways hinterlegen), Option „X-Forwarded-For“, `timeout server` mindestens 300 s.
3. Im Assistenten unter HTTPS: Hostname `ki.schule.de`, „hinter einem Reverse Proxy“, Adresse der OPNsense eintragen. Das Gateway übernimmt dann die echte Adresse der Rechner nur von dieser Adresse.
4. Schul-DNS: `ki.schule.de` zeigt auf die OPNsense. Kein CA-Zertifikat auf den Schulrechnern nötig.
5. Zugriff aus dem Internet: nur `/v1` freigeben, die Verwaltungsseiten nur im Schulnetz.

## 3. Im Alltag

- **Lehrkräfte** melden sich mit ihrem linuxmuster-Konto an → **„Neue Freigabe“**: Titel, Klassen, Tage, Tagesbudget.
  Zuerst stehen die Klassen da, in die die Lehrkraft in linuxmuster eingeschrieben ist, alle übrigen findet die Suche.
  Mehrere Klassen sind möglich; einzelne Azubis lassen sich dazunehmen oder abwählen. Für eine AG keine Klasse wählen.
  Auf der Seite der Freigabe: Kalender, Verbrauch mit Klarnamen, Budget für heute erhöhen, Titel/Klassen/Budget ändern, beenden.
  Jede Lehrkraft sieht nur ihre eigenen Freigaben; jede Änderung steht mit ihrem Namen im Protokoll.
- **Eine Freigabe pro Klasse und Tag:** Wer zuerst freigibt, legt das Tagesbudget fest. Im Kalender der anderen ist der Tag schraffiert
  („schon freigegeben von …“); die Keys funktionieren an dem Tag ja schon. Entfernt die erste Lehrkraft den Tag, ist er wieder frei.
- **Budget erhöhen:** für einzelne Azubis oder die ganze Klasse, gilt nur heute, zusammen höchstens bis zur Obergrenze (Vorgabe 4 € pro
  Azubi und Tag). Das können auch Lehrkräfte, die nicht selbst freigegeben haben: Startseite → „Klassen heute“. Namen und Verbrauch
  einzelner Azubis sieht nur, wer die Klasse heute freigegeben hat oder in linuxmuster in der Klasse eingeschrieben ist; alle anderen
  können nur für die ganze Klasse erhöhen.
- **Azubis** melden sich wenige Sekunden später unter `https://<hostname>/` mit ihrem linuxmuster-Konto an und sehen unter
  **„Mein KI-Zugang“** ihren Key (einer für alle Freigaben, er bleibt gleich), freigegebene Tage, Budget heute, API-Adresse, Modell und Beispiele (curl, Python, VS Code).
  „Key anzeigen“ zeigt den Key genau einmal (Kopieren, als .txt herunterladen); danach erscheint er nur noch maskiert (`sk-…abcd`).
  Verloren: „Neuen Key erzeugen“, der alte ist sofort gesperrt, Budget und Verbrauch von heute bleiben (höchstens 5 neue Keys pro Tag).
  Mit der Option „Home-Laufwerk“ liegt zusätzlich `KI-Zugang-azubis.txt` im Home.
- **Abrechnung** (Admins und Abrechnung-Konten): pro Monat nach Klasse und Lehrkraft, aufklappbar nach Tagen: Wer hat
  wie viel freigegeben oder erhöht, und was davon wurde verbraucht. Bis zum Budget der Freigabe zählt der Verbrauch zur freigebenden
  Lehrkraft, darüber zu der, die erhöht hat. Keine Namen von Azubis, CSV für Excel.
- **Lehrkräfte-Keys**: unter „Mein KI-Zugang“ (mit Option Home-Laufwerk auch als `KI-Zugang-lehrkraefte.txt`), gilt jeden Tag, Monatsbudget.

### Abgleich mit linuxmuster

| Wann | Was |
|---|---|
| nachts ab 2 Uhr, Knopf „Jetzt aktualisieren“ | Klassennamen mit eingeschriebenen Lehrkräften, Azubis der Klassen in laufenden Freigaben |
| stündlich | gesperrte und gelöschte Konten: Keys von Azubis und Lehrkräften sperren, Freigaben dieser Lehrkräfte aussetzen, laufende Anmeldungen im Gateway beenden |
| sofort | Azubis einer Klasse, die neu in einer Freigabe steckt |

Tage, Budgets und Deckel steuert das Gateway jede Minute ohne linuxmuster. Namen und Klassen speichert das Gateway nur
von Azubis laufender Freigaben. Anmeldename und Pseudonym des Keys bleiben, damit der Key derselbe bleibt; nach einem Jahr ohne Freigabe werden
Key und Zuordnung gelöscht.

- **Klassenwechsel:** Ab dem nächsten Abgleich gelten für den Azubi die Freigaben der neuen Klasse, der Key bleibt. Einzeln dazugenommene Azubis bleiben.
- **Klasse gelöscht, umbenannt oder leer:** Die bisherigen Azubis bleiben in der Freigabe, die Lehrkraft sieht einen Hinweis
  und wählt bei Bedarf die neue Klasse.
- **linuxmuster nicht erreichbar oder Antwort leer:** Der letzte Stand gilt weiter, niemand wird gesperrt. Die Seite „System“
  zeigt die Störung, neuer Versuch alle 5 Minuten.
- **Konto der Lehrkraft gesperrt oder gelöscht:** Ihre Freigaben sind ab der nächsten stündlichen Prüfung ausgesetzt (sofort mit
  „Jetzt aktualisieren“), auch für den laufenden Tag. Die Tage sind für andere Lehrkräfte frei; wer in der Klasse eingeschrieben ist,
  sieht das auf der Startseite. „System“ nennt die ausgesetzten Freigaben. Wird das Konto wieder freigegeben, gelten die restlichen
  Tage wieder, soweit sie niemand übernommen hat. Keys und Buchungen bleiben erhalten. Hat die Lehrkraft am selben Tag ein Budget
  erhöht, gilt das bis zum Tagesende weiter und steht in der Abrechnung bei ihr.
- **Viele Konten fehlen auf einmal** (mehr als 5 und mehr als 20 %): Sperren, Aussetzen und Abmelden warten, bis ein Admin sie unter „System“ bestätigt.

### Anmeldungen

Eine Anmeldung endet nach 8 Stunden ohne Klick, spätestens nach 12 Stunden. Außerdem:

- **Konto gesperrt oder gelöscht:** mit der stündlichen Prüfung, sofort mit „Jetzt aktualisieren“. Nach dem Entsperren neu anmelden.
- **Rolle entzogen:** Änderungen an den Benutzern unter „Rollen“ gelten sofort. Wer eine dort eingetragene Gruppe in linuxmuster verlässt,
  wird mit der stündlichen Prüfung abgemeldet. Nach der Aufnahme in eine Gruppe einmal neu anmelden.
- **linuxmuster gestört:** Niemand wird abgemeldet.
- **Alle Admin-Konten gesperrt:** auf dem Gateway `sudo ki-gateway neuer-code`, dann `https://<hostname>/setup` (Notfallzugang).

Gespeichert werden je Anmeldung nur Kennung, Anmeldename, Rolle, Gruppe und Beginn, höchstens 12 Stunden lang
(abgelaufene Einträge verschwinden mit der nächsten An- oder Abmeldung).

Laufende `p_ki_`-Projekte aus Versionen bis 1.0.0-rc3 laufen nach dem Update als Freigabe bis zu ihrem letzten Tag weiter.
**Beim Update auf 1.0.0-rc5 bekommt jeder Azubi einmal einen neuen Key** (bisher einer je Freigabe), abzuholen unter „Mein KI-Zugang“. Neue `p_ki_`-Projekte und die Terminliste `KI-Termine.csv` wertet das Gateway nicht mehr aus.

API für Azubis: `https://<hostname>/v1`, Modell `schul-modell`, Key aus „Mein KI-Zugang“. Nur `/v1` ist von außen erreichbar.

## 4. Update und Sicherung

**System** → „Online aktualisieren“ mit der Versionsnummer (holt das Image von ghcr.io) oder „Paket installieren“ mit
`ki-gateway-<version>.tar.gz` von der Release-Seite (enthält das Image, geht auch ohne Zugriff auf ghcr.io).
Vorher sichert das Gateway automatisch (Datenbank-Dump, Einstellungen, Zustand, Geheimnisse). Meldet die neue Version
sich nicht, laufen sofort wieder die vorigen Images.

**System** → „Sicherung jetzt erstellen“ und Download. Die letzten 10 Sicherungen bleiben auf dem Gateway.
Sicherungen enthalten alle Keys und Geheimnisse: vertraulich aufbewahren.

Das Update-Protokoll zeigt die SHA-256-Prüfsumme des hochgeladenen Pakets: mit der Datei `.sha256` des Releases vergleichen.
Eine ältere oder gleiche Version wird nur installiert, wenn „auch zurückgehen“ angekreuzt ist.
Die Versionen von LiteLLM, PostgreSQL und Caddy sind in `docker-compose.yml` fest (mit Digest) und wechseln nur mit einem Gateway-Update.

Tests (Entwicklung): `docker build --target test .` baut das Image und lässt die Unit-Tests darin laufen (so auch auf GitHub
bei jedem Push). Die Tests bilden linuxmuster und LiteLLM nach. Die Skripte in `vm-tests/` prüfen ein echtes Gateway auf einer Test-VM.

Herkunft prüfen (ab der Version nach 1.0.0-rc7): `gh attestation verify ki-gateway-X.Y.Z.tar.gz --repo ahe-wara/ki-gateway`
bzw. `gh attestation verify oci://ghcr.io/ahe-wara/ki-gateway:X.Y.Z --repo ahe-wara/ki-gateway`.

**Woher man von Updates erfährt:** Die Seite **System** zeigt neue Versionen an; schließt eine Version Sicherheitslücken,
steht dort „Sicherheitsupdate“ (rot). Wer das Repository auf GitHub beobachtet („Watch → Custom → Releases“), bekommt eine Mail.

Wartung (Entwicklung): Dependabot meldet jede Woche neue Versionen von PostgreSQL, LiteLLM, Caddy und dem Debian-Basis-Image
als Pull Request, die Prüfung läuft darauf automatisch. Der Workflow „Sicherheit“ scannt jeden Montag alle Images
(Trivy, hoch/kritisch) und legt bei Funden ein Issue mit Label `sicherheit` an (schließt es, wenn nichts mehr gefunden wird).
Zusätzlich lohnt „Watch → Custom → Security advisories“ auf github.com/BerriAI/litellm.
Behebt ein Release Sicherheitslücken, gehört das Wort **Sicherheitsupdate** in seinen CHANGELOG-Abschnitt: daran erkennen
die Gateways den Hinweis.

Neue Version (Entwicklung): `VERSION` erhöhen, Abschnitt in `CHANGELOG.md` schreiben, Tag `vX.Y.Z` pushen.
Die Pipeline prüft, baut das Image (ghcr.io, Digest in den Release-Notizen), das Paket mit `.sha256` und legt das Release an.
Lokal: `docker build --build-arg VERSION=$(cat VERSION) -t ghcr.io/ahe-wara/ki-gateway:$(cat VERSION) .` und `bash make-release.sh ZIEL`.
Versionen: `0.x` Vorabversionen, ab `1.0.0` stabil; Vorabstände wie `1.0.0-rc1` sind möglich.

## 5. Befehle für den Notfall (auf dem Gateway)

| Befehl | Zweck |
|---|---|
| `sudo ki-gateway status` | Version und Zustand der Container |
| `sudo ki-gateway log [N]` | letzte Meldungen aller Container |
| `sudo ki-gateway kisync --probelauf` | Abgleich anzeigen, ohne etwas zu ändern (`--heute 2027-01-12` für ein anderes Datum) |
| `sudo ki-gateway neuer-code` | Notfallzugang, wenn sich kein Admin mehr anmelden kann (danach unter „Rollen“ korrigieren) |
| `sudo ki-gateway backup` / `restore DATEI` | Sicherung erstellen / zurückspielen |
| `sudo ki-gateway aufraeumen` | Löschfrist sofort anwenden (läuft sonst jede Nacht) |
| `sudo ki-gateway update PAKET` / `update --version V` | Update ohne Browser (`--aelter`: auch zurückgehen) |
| `sudo bash install.sh` (aus dem Paket) | Reparatur oder Update von der Kommandozeile |

## 6. Aufbau und Sicherheit

| Teil | Wie |
|---|---|
| Container | `docker compose` mit Projekt `kigw` in `/opt/ki-gateway` (`docker-compose.yml`, `.env`); auf dem Rechner sonst nur Docker |
| HTTPS | `caddy` auf 443 (80 leitet um): `/v1/*` → LiteLLM, alles andere → Web-Oberfläche. Seine Verwaltung ist nur im eigenen Container erreichbar. |
| LiteLLM + PostgreSQL | `litellm`, `db`, nur auf 127.0.0.1 und im internen Netz der Container |
| Web-Oberfläche | `web` (Benutzer `kiweb`, nur lesbares Dateisystem, keine Docker-Rechte); liest die Datenbank mit eigenem Lesezugang (`kigw_read`, nur Abrechnungstabellen) |
| kisync | `kisync` (Benutzer `kisync`); jede Minute und sofort nach Änderungen im Web |
| Steuerung | `steuerung` (root) ist der einzige Teil mit Zugriff auf Docker: Aufträge aus dem Web (Geheimnisse, LiteLLM-Konfiguration, Caddy, Sicherung, Update), nachts die Löschfrist. Nur feste Aufträge, jede Angabe wird geprüft; keine offenen Ports. |
| Keys | Die Web-Oberfläche zeigt einen Key nur in dem Moment, in dem er erzeugt wird; gespeichert werden nur SHA-256-Prüfsumme und die letzten 4 Zeichen. Klartext nur mit Option „Home-Laufwerk“ (für die Dateien). Jede Erzeugung steht im Protokoll (ohne Key). Azubi-Konten sehen nur „Mein KI-Zugang“, auch wenn sie unter „Rollen“ eingetragen sind. |
| Abholung (optional) | `abholung`: SSH auf Port 2222, nur Benutzer `abholen` mit Schlüssel, nur `rrsync` (`/srv/kisync/keys` lesen, `/srv/kisync/termine` schreiben), fester Host-Schlüssel |
| Einstellungen | `/var/lib/ki-gateway/web/settings.json` (keine Geheimnisse) |
| Geheimnisse | `/etc/ki-gateway/secrets/<dienst>/` und `/opt/ki-gateway/.env`, jeweils 600 |
| linuxmuster | LDAPS mit festem Zertifikats-Fingerabdruck; Klarnamen nur in der Web-Oberfläche, LiteLLM kennt nur Pseudonyme |
| Images | `ghcr.io/ahe-wara/ki-gateway:<version>` aus der GitHub-Pipeline; Datenbank, LiteLLM und Caddy mit festem Digest |

## Offen für den Echtbetrieb

- Update-Pakete sind nicht signiert (nur Prüfsumme und Herkunftsnachweis von GitHub, den das Gateway nicht selbst prüft): nur Pakete von der Release-Seite
  hochladen. Wer Admin im Gateway ist, kann über ein Update beliebigen Code mit Docker-Rechten ausführen: Admin-Gruppe klein halten.
- Logo: Die Adresse unter „Rollen“ lädt der Browser direkt; am besten ein Logo von der eigenen Schul-Webseite.
- Löschfrist für Einzelbuchungen mit dem Datenschutzbeauftragten festlegen und unter „Budgets und Deckel → Datenschutz“ eintragen
  (nachts werden ältere Einzelbuchungen gelöscht, die Monatssummen bleiben für die Abrechnung).
- Netto oder brutto bei den DeutschlandGPT-Beträgen mit dem Support klären; eigene Preise einheitlich netto oder brutto eintragen.
- Optional: Gateway per Firewall nur von der OPNsense erreichbar machen, wenn es hinter dem Reverse Proxy steht.

## Lizenz und Sicherheit

Lizenz: [EUPL-1.2](LICENSE). Sicherheitslücken bitte nicht öffentlich melden, sondern wie in [SECURITY.md](SECURITY.md) beschrieben.
