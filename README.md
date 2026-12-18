# KI-Gateway – Anleitung für Admins

KI-Zugänge für Azubis und Lehrkräfte über einen oder mehrere KI-Anbieter (z. B. DeutschlandGPT, Mistral, eigener Ollama-Server), gesteuert über linuxmuster-Projekte.
Alles Einstellbare geht im Browser. Nur die Erstinstallation ist ein Befehl.

> **Vorabversion (0.x).** Entwickelt und getestet an einer Berufsschule in Baden-Württemberg mit linuxmuster.net 7.x
> (eine Schule, ein Server). Version 1.0 folgt nach dem ersten Schuljahr im Echtbetrieb. Rückmeldungen über die Issues sind willkommen.

**Was es macht:** Eine Lehrkraft legt in linuxmuster ein Projekt mit dem Präfix `p_ki_` an und trägt Klassen oder Azubis ein.
Das Gateway erzeugt für jede Person einen eigenen API-Key mit Tagesbudget, gültig nur an den Projekttagen, und der
linuxmuster-Server legt ihn als Textdatei ins Home-Laufwerk. Die Azubis nutzen ihn in jedem Werkzeug, das die OpenAI-API spricht.
Schul-Deckel pro Tag/Woche, Lehrkräfte-Keys mit Monatsbudget und eine Abrechnung nach Projekt sind dabei.

**Voraussetzungen:** linuxmuster.net 7.x (LDAPS, sophomorix-Projekte), ein Ubuntu-24.04-Server im Schulnetz,
ein Vertrag mit einem KI-Anbieter (oder ein eigener Ollama/vLLM-Server).

**Datenschutz in Kürze:** Der KI-Anbieter sieht nur Pseudonyme (Key-Namen), keine Klarnamen. Auf dem Gateway speichert LiteLLM pro Anfrage
Zeitpunkt, Key, Modell, Tokens und Kosten, aber keine Inhalte der Anfragen. Klarnamen zeigt nur die Web-Oberfläche (aus linuxmuster).
Vor dem Einsatz: Auftragsverarbeitungsvertrag mit dem Anbieter, Eintrag ins Verarbeitungsverzeichnis, Löschfrist festlegen (siehe unten).

## 1. Installieren

Voraussetzung: frischer Server oder VM mit **Ubuntu 24.04**, 2 CPUs, 3 GB RAM, 20 GB Platte, Internetzugang, im Schulnetz erreichbar.

```bash
# Paket und Prüfsumme von der Release-Seite laden, dann:
sha256sum -c ki-gateway-0.9.0.tar.gz.sha256
tar xzf ki-gateway-0.9.0.tar.gz
sudo bash ki-gateway/install.sh
```

Das dauert beim ersten Mal 5–10 Minuten. Am Ende stehen die Adresse (`https://<IP>`) und ein **Einrichtungscode**.
`install.sh` darf jederzeit erneut laufen (repariert Rechte und Dienste, ändert keine Einstellungen).

## 2. Einrichten im Browser

Adresse öffnen, die Zertifikatswarnung einmal bestätigen, Einrichtungscode eingeben. Der Assistent hat sechs Schritte:

| Schritt | Was | Hinweis |
|---|---|---|
| linuxmuster | Server-Adresse, „Zertifikat holen“, Fingerabdruck vergleichen, Lese-Benutzer | Fingerabdruck auf dem Server: `openssl x509 -in /etc/linuxmuster/ssl/server.cert.pem -noout -fingerprint -sha256`. Lese-Benutzer: `global-binduser`, Passwort in `/etc/linuxmuster/.secret/global-binduser`. Verbindung nur per LDAPS (636). |
| Anbieter und Modelle | Anbieter aus Vorlage hinzufügen (DeutschlandGPT, OpenAI-kompatibel, Mistral, OpenAI, Anthropic, Gemini, Azure, lokaler Server), Adresse und Key eintragen, „Testen und speichern“. Danach in der Tabelle Modelle für Azubis/Lehrkräfte freigeben, Standard- und optional Ausweichmodell wählen | Keys liegen nur in `/opt/ki-gateway/litellm/.env` (nur root). Freigabe erst nach Haken „Datenschutz geprüft“. Meldet der Anbieter die Kosten in Euro (DeutschlandGPT: `usage.cost`), Haken „meldet Kosten“ setzen; sonst pro Modell Euro je 1 Mio. Tokens eintragen (0 bei eigenem Server). „schul-modell“ zeigt immer auf das Standardmodell; fällt es aus, antwortet das Ausweichmodell. „Testanfrage senden“ prüft den ganzen Weg. |
| HTTPS | Hostname, Zertifikat: selbst signiert, Let's Encrypt, eigenes hochladen oder hinter Reverse Proxy | Hostname im linuxmuster-DNS eintragen. Bei „selbst signiert“ das CA-Zertifikat (Link auf der Seite) auf die Schulrechner verteilen. Reverse Proxy: siehe unten. |
| Budgets und Deckel | Projekt-Präfix, Laufzeit, Tagesbudget, Erhöhung, Schul-Deckel, Lehrkräfte-Keys | Werte wie in der Präsentation vorbelegt (0,50 €/Tag, 15 €/Tag und 75 €/Woche Schule, 10 €/Monat Lehrkraft). |
| Rollen | Admins und Abrechnung (linuxmuster-Gruppe und/oder Benutzer), Schulname, Logo | Mindestens ein Admin ist Pflicht. |
| Verteilung | Adresse des Gateways für den Server, Pfad der Terminliste, Skript für den Server | Skript herunterladen, auf den linuxmuster-Server kopieren, dort `bash ki-gateway-server.sh` als root, danach löschen. |

„Einrichtung abschließen“ verbraucht den Code. Danach Anmeldung mit dem linuxmuster-Konto.
Alle Formulare gibt es später unter **Einstellungen** (nur Admins).

### Hinter OPNsense/HAProxy

1. OPNsense: Zertifikat für z. B. `ki.schule.de` per ACME-Plugin (Let's Encrypt, bei internem Namen per DNS-Prüfung).
2. HAProxy: Frontend 443 mit diesem Zertifikat, Backend `GATEWAY-IP:443` mit SSL (Zertifikatsprüfung aus oder CA-Zertifikat des Gateways hinterlegen), Option „X-Forwarded-For“, `timeout server` mindestens 300 s.
3. Im Assistenten unter HTTPS: Hostname `ki.schule.de`, „hinter einem Reverse Proxy“, Adresse der OPNsense eintragen. Das Gateway übernimmt dann die echte Adresse der Rechner nur von dieser Adresse.
4. Schul-DNS: `ki.schule.de` zeigt auf die OPNsense. Kein CA-Zertifikat auf den Schulrechnern nötig.
5. Zugriff aus dem Internet: nur `/v1` freigeben, die Verwaltungsseiten nur im Schulnetz.

## 3. Im Alltag

- **Lehrkräfte** legen in der linuxmuster-Oberfläche ein Projekt `p_ki_…` an und fügen Azubis oder Klassen hinzu. Nach wenigen Minuten liegt `KI-Zugang-p_ki_….txt` im Home der Azubis. Projekt löschen = alles gesperrt.
  Laufzeit: 1 Tag ab Anlage, `p_ki_hausmesse-3` = 3 Tage, oder Tage im Kalender auf der Seite des Gateways.
- **Seite „Meine Projekte“** (Lehrkräfte): Kalender, Verbrauch mit Klarnamen, Budget für heute erhöhen.
- **Abrechnung** (Admins und Abrechnung-Konten): Kosten pro Monat und Projekt, CSV für Excel.
- **Lehrkräfte-Keys**: `KI-Zugang-lehrkraefte.txt` im Lehrer-Home, gilt jeden Tag, Monatsbudget.
- **Terminliste** (optional): `KI-Termine.csv` im Lehrer-Tauschordner (`Projekt;Von;Bis;Lehrkraft;Bemerkung`).

API für Azubis: `https://<hostname>/v1`, Modell `schul-modell`, Key aus der Datei. Nur `/v1` ist von außen erreichbar.

## 4. Update und Sicherung

**System** → „Update installieren“: Paket `ki-gateway-<version>.tar.gz` hochladen. Vorher sichert das Gateway automatisch
(Datenbank-Dump, Einstellungen, Zustand, Geheimnisse). Startet die neue Version nicht, ist die alte sofort wieder aktiv.
Optional wird das LiteLLM-Image mit aktualisiert.

**System** → „Sicherung jetzt erstellen“ und Download. Die letzten 10 Sicherungen bleiben auf dem Gateway.
Sicherungen enthalten alle Keys und Geheimnisse: vertraulich aufbewahren.

Das Update-Protokoll zeigt die SHA-256-Prüfsumme des hochgeladenen Pakets: mit der Datei `.sha256` des Releases vergleichen.
Eine ältere oder gleiche Version wird nur installiert, wenn „auch ältere Version installieren“ angekreuzt ist.
Die LiteLLM-Version ist fest im Paket hinterlegt und wechselt nur mit einem Gateway-Update.

Tests (Entwicklung, auf Ubuntu 24.04): `apt install python3-pytest python3-flask python3-ldap3 python3-psycopg2 python3-requests shellcheck`,
dann `python3 -m pytest -q tests`. Die Unit-Tests bilden linuxmuster und LiteLLM nach und laufen auch auf GitHub bei jedem Push.
Die Skripte in `vm-tests/` prüfen ein echtes Gateway auf einer Test-VM (Einrichtung, Anbieter, Update).

Herkunft prüfen (sobald das Repo öffentlich ist): `gh attestation verify ki-gateway-X.Y.Z.tar.gz --repo ahe-wara/ki-gateway`
zeigt, dass das Paket von der GitHub-Pipeline aus diesem Repo gebaut wurde.

Neue Version (Entwicklung): `VERSION` erhöhen, Abschnitt in `CHANGELOG.md` schreiben, Tag `vX.Y.Z` pushen.
Die Pipeline prüft, baut Paket und `.sha256` und legt das Release an. Lokal zum Testen: `bash make-release.sh ZIELORDNER`.
Versionen: `0.x` Vorabversionen, ab `1.0.0` stabil; Vorabstände wie `1.0.0-rc1` sind möglich.

## 5. Befehle für den Notfall (auf dem Gateway)

| Befehl | Zweck |
|---|---|
| `sudo ki-gateway status` | Version, Dienste, Container |
| `sudo ki-gateway log` | letzte Meldungen (kisync, Web, Aufträge, Caddy) |
| `sudo ki-gateway kisync --probelauf` | Abgleich anzeigen, ohne etwas zu ändern (`--heute 2027-01-12` für ein anderes Datum) |
| `sudo ki-gateway neuer-code` | Notfallzugang, wenn sich kein Admin mehr anmelden kann (danach unter „Rollen“ korrigieren) |
| `sudo ki-gateway backup` / `restore DATEI` | Sicherung erstellen / zurückspielen |
| `sudo ki-gateway aufraeumen` | Löschfrist sofort anwenden (läuft sonst jede Nacht) |
| `sudo ki-gateway update PAKET [--aelter]` | Update ohne Browser (`--aelter`: auch zurückgehen) |

## 6. Aufbau und Sicherheit

| Teil | Wie |
|---|---|
| HTTPS | Caddy auf 443 (80 leitet um): `/v1/*` → LiteLLM, alles andere → Web-Oberfläche |
| LiteLLM + PostgreSQL | Docker Compose in `/opt/ki-gateway/litellm`, beide nur auf 127.0.0.1 |
| Web-Oberfläche | Benutzer `kiweb`, nur 127.0.0.1:8080, liest die Datenbank mit eigenem Lesezugang (`kigw_read`, nur Abrechnungstabellen) |
| kisync | Benutzer `kisync`; jede Minute per Timer und sofort nach Änderungen im Web (Path-Unit auf `web.json`/`settings.json`) |
| Root-Schritte | `ki-gateway-jobs.service` (root) arbeitet Aufträge aus `/var/lib/ki-gateway/auftraege/jobs` ab: Geheimnisse, LiteLLM-Konfiguration, Caddy, Sicherung, Update. Die Web-App selbst hat keine Root-Rechte. |
| Einstellungen | `/var/lib/ki-gateway/web/settings.json` (keine Geheimnisse) |
| Geheimnisse | `/etc/ki-gateway/secrets/<dienst>/` und `/opt/ki-gateway/litellm/.env`, jeweils 600 |
| linuxmuster | LDAPS mit festem Zertifikats-Fingerabdruck; Klarnamen nur in der Web-Oberfläche, LiteLLM kennt nur Pseudonyme |
| Verteilung | Server holt per rsync/SSH ab; Konto `kisyncpull` darf nur `/srv/kisync/keys` lesen und `/srv/kisync/termine` schreiben (`rrsync`) |

Programmdateien: `/opt/ki-gateway/releases/<version>`, aktiv ist `/opt/ki-gateway/current`.

## Offen für den Echtbetrieb

- Update-Pakete sind nicht signiert (nur Prüfsumme): nur Pakete von der Release-Seite hochladen (Admins können damit Code als root ausführen).
- Logo: Die Adresse unter „Rollen“ lädt der Browser direkt; am besten ein Logo von der eigenen Schul-Webseite.
- Löschfrist für Einzelbuchungen mit dem Datenschutzbeauftragten festlegen und unter „Budgets und Deckel → Datenschutz“ eintragen
  (nachts werden ältere Einzelbuchungen gelöscht, die Monatssummen bleiben für die Abrechnung).
- Netto oder brutto bei den DeutschlandGPT-Beträgen mit dem Support klären; eigene Preise einheitlich netto oder brutto eintragen.
- Optional: Gateway per Firewall nur von der OPNsense erreichbar machen, wenn es hinter dem Reverse Proxy steht.

## Lizenz und Sicherheit

Lizenz: [EUPL-1.2](LICENSE). Sicherheitslücken bitte nicht öffentlich melden, sondern wie in [SECURITY.md](SECURITY.md) beschrieben.
