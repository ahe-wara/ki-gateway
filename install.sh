#!/bin/bash
# KI-Gateway installieren, reparieren oder eine Installation 0.9.x übernehmen - Ubuntu 24.04, als root.
#
#   sudo bash install.sh              Installation (beliebig oft ausführbar; auch Update von der Kommandozeile)
#   sudo bash install.sh --neuer-code neuen Einrichtungscode ausgeben (Notfallzugang)
#
# Auf dem Rechner bleiben nur Docker, /opt/ki-gateway (docker-compose.yml, .env) und die Daten unter
# /var/lib/ki-gateway, /etc/ki-gateway und /srv/kisync. Alles andere läuft in Containern.
set -euo pipefail
export LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive

QUELLE=$(cd "$(dirname "$0")" && pwd)
VERSION=$(tr -d '[:space:]' < "$QUELLE/VERSION")
OPT=/opt/ki-gateway
ENV=$OPT/.env
NUR_CODE=0
for a in "$@"; do
  case "$a" in
    --neuer-code) NUR_CODE=1 ;;
    --update) ;;                                    # Aufruf durch das Web-Update von 0.9.x
    *) echo "Unbekannte Option: $a"; exit 2 ;;
  esac
done
[ "$(id -u)" = 0 ] || { echo "Bitte mit sudo aufrufen: sudo bash install.sh"; exit 1; }
schritt() { echo "==> $*"; }
dc() { docker compose --project-directory $OPT -p kigw "$@"; }
steuerung() { dc exec -T steuerung python3 /app/helper.py "$@"; }

if [ "$NUR_CODE" = 1 ]; then
  echo "Einrichtungscode (einmalig gültig): $(steuerung neuer-code)"
  exit 0
fi

OS=$(. /etc/os-release && echo "${ID:-?} ${VERSION_ID:-?}")
case "$OS" in "ubuntu 24.04") ;; *) echo "Hinweis: getestet mit Ubuntu 24.04 (gefunden: $OS)" ;; esac

# ---------------------------------------------------------------- 1. Docker
if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1; then
  schritt "Docker installieren"
  apt-get update -q
  apt-get install -y -q docker.io docker-compose-v2
fi
systemctl enable --now docker.service >/dev/null 2>&1 || true
docker info >/dev/null 2>&1 || { echo "Docker läuft nicht (systemctl status docker)."; exit 1; }

# ---------------------------------------------------------------- 2. Installation 0.9.x übernehmen
ALT=0
if [ -e /etc/systemd/system/ki-gateway-web.service ] || [ -d $OPT/releases ]; then
  ALT=1
  schritt "Installation $(cat $OPT/current/VERSION 2>/dev/null || echo 0.9) übernehmen (Daten und Keys bleiben)"
  if [ -f $OPT/current/app/helper.py ] && ! systemctl is-active --quiet ki-gateway-jobs.service; then
    python3 $OPT/current/app/helper.py backup || { echo "Sicherung fehlgeschlagen - Abbruch"; exit 1; }
  fi
  # alte Dienste anhalten; ki-gateway-jobs.service nicht, falls er uns gerade aufruft (Web-Update)
  systemctl disable --now kisync.timer kisync.path ki-gateway-jobs.path ki-gateway-aufraeumen.timer \
    ki-gateway-web.service caddy.service >/dev/null 2>&1 || true
  systemctl stop kisync.service ki-gateway-aufraeumen.service >/dev/null 2>&1 || true
  rm -f /etc/systemd/system/kisync.{service,timer,path} /etc/systemd/system/ki-gateway-*.{service,timer,path}
  systemctl daemon-reload
  if [ -f $OPT/litellm/.env ] && [ ! -f $ENV ]; then mv $OPT/litellm/.env $ENV; fi
  rm -f $OPT/litellm/docker-compose.yml
  # eigene Zertifizierungsstelle und Zertifikate von Caddy mitnehmen (Geräte, die ihr vertrauen, bleiben gültig)
  if [ -d /var/lib/caddy/.local/share/caddy ] && [ ! -d /var/lib/ki-gateway/caddy/data/caddy ]; then
    install -d -m 0700 /var/lib/ki-gateway/caddy/data
    cp -a /var/lib/caddy/.local/share/caddy /var/lib/ki-gateway/caddy/data/caddy
  fi
  # Host-Schlüssel des Rechners für die Abholung übernehmen (Fingerabdruck bleibt gleich)
  if [ ! -f /etc/ki-gateway/ssh/ssh_host_ed25519_key ] && [ -f /etc/ssh/ssh_host_ed25519_key ]; then
    install -d -m 0755 /etc/ki-gateway/ssh
    install -m 0600 /etc/ssh/ssh_host_ed25519_key /etc/ki-gateway/ssh/
    install -m 0644 /etc/ssh/ssh_host_ed25519_key.pub /etc/ki-gateway/ssh/
  fi
  # altes Abholkonto stilllegen: die Abholung läuft jetzt über den Container (Port KIGW_SSH_PORT)
  if [ -f /var/lib/kisyncpull/.ssh/authorized_keys ]; then
    mv /var/lib/kisyncpull/.ssh/authorized_keys /var/lib/kisyncpull/.ssh/authorized_keys.bis-0.9
  fi
fi

# ---------------------------------------------------------------- 3. Konfiguration
schritt "KI-Gateway $VERSION nach $OPT"
install -d -m 0755 $OPT $OPT/litellm
install -m 0644 "$QUELLE/docker-compose.yml" $OPT/docker-compose.yml
install -m 0755 "$QUELLE/ki-gateway" /usr/local/sbin/ki-gateway
zufall() { openssl rand -hex "${1:-24}"; }
( umask 077; touch $ENV )
setze() {  # setze NAME WERT [leer]: mit "leer" nur, wenn noch nicht gesetzt
  if grep -q "^$1=" $ENV; then
    [ "${3:-}" = leer ] || sed -i "s|^$1=.*|$1=$2|" $ENV
  else
    echo "$1=$2" >> $ENV
  fi
}
setze LITELLM_MASTER_KEY "sk-$(zufall)" leer
setze LITELLM_SALT_KEY "sk-$(zufall)" leer
setze POSTGRES_PASSWORD "$(zufall 16)" leer
setze KIGW_SSH_PORT 2222 leer
setze TZ "$(timedatectl show -p Timezone --value 2>/dev/null || echo Europe/Berlin)" leer
setze KIGW_VERSION "$VERSION"
chown root:root $ENV; chmod 600 $ENV

# ---------------------------------------------------------------- 4. Images
IMAGE=$(sed -n 's/^KIGW_IMAGE=//p' $ENV); IMAGE=${IMAGE:-ghcr.io/ahe-wara/ki-gateway}
if ls "$QUELLE"/images/*.tar >/dev/null 2>&1; then
  schritt "Image aus dem Paket laden"
  for i in "$QUELLE"/images/*.tar; do docker load -q -i "$i"; done
elif ! docker image inspect "$IMAGE:$VERSION" >/dev/null 2>&1; then
  schritt "Image $IMAGE:$VERSION holen"
  docker pull -q "$IMAGE:$VERSION"
fi
schritt "Datenbank, LiteLLM und Caddy holen (beim ersten Mal ca. 2 GB)"
dc pull -q db litellm caddy

# ---------------------------------------------------------------- 5. Start
schritt "Ordner, Rechte und Geheimnisse"
dc run --rm --no-deps steuerung python3 /app/helper.py vorbereiten
schritt "Container starten"
dc up -d --remove-orphans
schritt "Einstellungen anwenden"
steuerung apply --warten

if [ "$ALT" = 1 ]; then
  if systemctl is-active --quiet ki-gateway-jobs.service; then
    # Aufruf durch das Web-Update von 0.9.x: dessen Ergebnisdateien danach noch richten und Reste entfernen
    systemd-run --quiet --on-active=180 --unit "ki-gateway-uebernahme-$$" /bin/sh -c \
      "docker compose --project-directory $OPT -p kigw run --rm --no-deps steuerung python3 /app/helper.py vorbereiten; rm -rf $OPT/releases $OPT/current $OPT/update-*" || true
  else
    rm -rf $OPT/releases $OPT/current    # Programmdateien von 0.9.x (Daten bleiben)
  fi
fi

# ---------------------------------------------------------------- 6. Ausgabe
FERTIG=$(curl -fsS -m 10 http://127.0.0.1:8080/health 2>/dev/null | grep -o '"einrichtung_fertig": *true' || true)
IPS=$(ip -4 -o addr show scope global | awk '$2 !~ /^(docker|br-|veth)/ {split($4,a,"/"); print a[1]}')
echo
echo "================================================================"
echo " KI-Gateway $VERSION läuft."
echo
echo " Im Browser öffnen (die Zertifikatswarnung beim ersten Aufruf bestätigen):"
for ip in $IPS; do echo "   https://$ip"; done
if [ -z "$FERTIG" ]; then
  echo
  echo " Einrichtungscode (einmalig): $(steuerung neuer-code)"
  echo " Der Assistent führt durch linuxmuster, Anbieter und Modelle, HTTPS, Budgets und Rollen."
else
  echo " Die Einrichtung ist abgeschlossen. Notfallzugang: sudo ki-gateway neuer-code"
fi
if [ "$ALT" = 1 ]; then
  echo
  echo " Übernommen von 0.9: Bitte unter Einstellungen → Verteilung das Server-Skript neu laden und auf dem"
  echo " linuxmuster-Server ausführen (die Abholung läuft jetzt über Port $(sed -n 's/^KIGW_SSH_PORT=//p' $ENV))."
fi
echo "================================================================"
