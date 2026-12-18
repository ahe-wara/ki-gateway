#!/bin/bash
# KI-Gateway installieren oder aktualisieren - Ubuntu 24.04, als root.
#
#   sudo bash install.sh              Erstinstallation (oder Reparatur, beliebig oft ausführbar)
#   sudo bash install.sh --neuer-code neuen Einrichtungscode ausgeben (Notfallzugang)
#   install.sh --update [--litellm]   wird vom Update im Web aufgerufen
#
# Danach geht alles im Browser: Die Adresse und der einmalige Einrichtungscode stehen am Ende.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8

QUELLE=$(cd "$(dirname "$0")" && pwd)
KGW_VERSION=$(tr -d '[:space:]' < "$QUELLE/VERSION")
UPDATE=0; PULL=0; NUR_CODE=0
for a in "$@"; do
  case "$a" in
    --update) UPDATE=1 ;;
    --litellm) PULL=1 ;;
    --neuer-code) NUR_CODE=1 ;;
    *) echo "Unbekannte Option: $a"; exit 2 ;;
  esac
done
[ "$(id -u)" = 0 ] || { echo "Bitte mit sudo aufrufen: sudo bash install.sh"; exit 1; }
schritt() { echo "==> $*"; }

OPT=/opt/ki-gateway
BASIS=/var/lib/ki-gateway
SECRETS=/etc/ki-gateway/secrets
APP=$OPT/current/app

if [ "$NUR_CODE" = 1 ]; then
  echo "Einrichtungscode (einmalig gültig): $(python3 $APP/helper.py neuer-code)"
  exit 0
fi

OS=$(. /etc/os-release && echo "${ID:-?} ${VERSION_ID:-?}")
case "$OS" in "ubuntu 24.04") ;; *) echo "Hinweis: getestet mit Ubuntu 24.04 (gefunden: $OS)" ;; esac

# ---------------------------------------------------------------- 1. Pakete
PAKETE="docker.io docker-compose-v2 caddy python3-flask python3-waitress python3-ldap3 python3-requests
        python3-psycopg2 openssh-server rsync openssl curl"
fehlend=""
for p in $PAKETE; do
  dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q "ok installed" || fehlend="$fehlend $p"
done
if [ -n "$fehlend" ]; then
  schritt "Pakete installieren:$fehlend"
  apt-get update -q
  apt-get install -y -q $fehlend
fi
RRSYNC=$(command -v rrsync || true)
[ -n "$RRSYNC" ] || { echo "rrsync fehlt (Paket rsync)"; exit 1; }

# ---------------------------------------------------------------- 2. Benutzer
schritt "Systembenutzer"
getent group kigw >/dev/null || groupadd --system kigw
for u in kisync kiweb; do
  id "$u" &>/dev/null || useradd --system --user-group --home-dir /nonexistent --no-create-home \
                                 --shell /usr/sbin/nologin "$u"
  usermod -aG kigw "$u"
done
# Abholkonto für den Schulserver: darf per SSH-Schlüssel nur rrsync in zwei Ordnern
id kisyncpull &>/dev/null || useradd --system --user-group --home-dir /var/lib/kisyncpull --create-home \
                                     --shell /bin/sh kisyncpull
usermod -p '*' kisyncpull

# ---------------------------------------------------------------- 3. Ordner und Rechte
install -d -m 0755 $OPT $OPT/releases $OPT/litellm /etc/ki-gateway /srv/kisync
install -d -m 0750 -o root -g kigw $BASIS
install -d -m 2750 -o kiweb -g kigw $BASIS/web
install -d -m 2750 -o kisync -g kigw $BASIS/state
chgrp -R kigw $BASIS/state; chmod g+r $BASIS/state/*.json 2>/dev/null || true
install -d -m 0700 -o kiweb -g kiweb $BASIS/auftraege
for d in jobs neu uploads; do install -d -m 0700 -o kiweb -g kiweb $BASIS/auftraege/$d; done
install -d -m 0750 -o root -g kigw $BASIS/results $BASIS/archiv
install -d -m 0750 -o root -g kiweb $BASIS/backups
install -d -m 0755 -o root -g root $BASIS/public
install -d -m 2750 -o kisync -g kisyncpull /srv/kisync/keys
install -d -m 2750 -o kisyncpull -g kigw /srv/kisync/termine
install -d -m 0750 -o kiweb -g kiweb /var/log/ki-gateway
install -d -m 0755 $SECRETS
install -d -m 0700 -o kisync -g kisync $SECRETS/kisync
install -d -m 0700 -o kiweb -g kiweb $SECRETS/kiweb
# Dateien, die kisync bereits angelegt hat, dürfen nicht zu offen sein
find /srv/kisync/keys -type f -exec chmod 0640 {} + 2>/dev/null || true

# ---------------------------------------------------------------- 4. Programm
schritt "KI-Gateway $KGW_VERSION nach $OPT/releases/$KGW_VERSION"
ZIEL=$OPT/releases/$KGW_VERSION
if [ "$QUELLE" != "$ZIEL" ]; then
  rm -rf "$ZIEL.neu"
  cp -a "$QUELLE" "$ZIEL.neu"
  rm -rf "$ZIEL"
  mv "$ZIEL.neu" "$ZIEL"
fi
chown -R root:root "$ZIEL"
chmod -R go-w,a+rX "$ZIEL"
ln -sfn "$ZIEL" $OPT/current.neu
mv -T $OPT/current.neu $OPT/current
install -m 0755 "$ZIEL/ki-gateway" /usr/local/sbin/ki-gateway

# ---------------------------------------------------------------- 5. Geheimnisse (nur beim ersten Mal erzeugt)
schritt "Geheimnisse"
zufall() { openssl rand -hex "${1:-24}"; }
ENV=$OPT/litellm/.env
if [ ! -s $ENV ]; then
  ( umask 077
    { echo "LITELLM_MASTER_KEY=sk-$(zufall)"; echo "LITELLM_SALT_KEY=sk-$(zufall)"; echo "POSTGRES_PASSWORD=$(zufall 16)"; } > $ENV )
fi
chown root:root $ENV; chmod 600 $ENV
MASTER=$(sed -n 's/^LITELLM_MASTER_KEY=//p' $ENV)
DBREAD=$(cat $SECRETS/kisync/db-read 2>/dev/null || zufall 16)
geheim() {  # geheim DIENST NAME WERT
  ( umask 077; printf '%s\n' "$3" > "$SECRETS/$1/$2.neu" )
  chown "$1:$1" "$SECRETS/$1/$2.neu"; chmod 600 "$SECRETS/$1/$2.neu"; mv "$SECRETS/$1/$2.neu" "$SECRETS/$1/$2"
}
for d in kisync kiweb; do
  geheim $d master-key "$MASTER"
  geheim $d db-read "$DBREAD"
done
[ -s $SECRETS/kiweb/web-secret ] || geheim kiweb web-secret "$(zufall 32)"
for s in keys termine; do
  k=$SECRETS/kiweb/verteilung_$s
  [ -f $k ] || ssh-keygen -q -t ed25519 -N '' -C "ki-gateway-$s" -f $k
  chown kiweb:kiweb $k $k.pub; chmod 600 $k; chmod 644 $k.pub
done
install -d -m 0755 -o root -g root /var/lib/kisyncpull/.ssh
{ echo "command=\"$RRSYNC -ro /srv/kisync/keys\",restrict $(cat $SECRETS/kiweb/verteilung_keys.pub)"
  echo "command=\"$RRSYNC -wo /srv/kisync/termine\",restrict $(cat $SECRETS/kiweb/verteilung_termine.pub)"
} > /var/lib/kisyncpull/.ssh/authorized_keys
chmod 644 /var/lib/kisyncpull/.ssh/authorized_keys

# ---------------------------------------------------------------- 6. Dienste
schritt "systemd-Dienste"
install -m 0644 "$ZIEL"/systemd/* /etc/systemd/system/
install -m 0644 "$ZIEL/litellm/docker-compose.yml" $OPT/litellm/docker-compose.yml
[ -f $OPT/litellm/config.yaml ] || echo '{"model_list": []}' > $OPT/litellm/config.yaml
systemctl daemon-reload
systemctl enable --now docker.service ssh.service >/dev/null 2>&1 || systemctl enable --now docker.service
systemctl enable caddy.service >/dev/null 2>&1
systemctl enable --now kisync.timer kisync.path ki-gateway-jobs.path ki-gateway-aufraeumen.timer >/dev/null 2>&1
systemctl enable ki-gateway-web.service >/dev/null 2>&1
systemctl restart ki-gateway-web.service

if [ "$PULL" = 1 ]; then
  schritt "LiteLLM-Image aktualisieren"
  docker compose --project-directory $OPT/litellm -p kigw pull -q
fi
schritt "LiteLLM, Datenbank und HTTPS starten (beim ersten Mal werden ca. 2 GB geladen)"
python3 $APP/helper.py apply --warten

# ---------------------------------------------------------------- 7. Ausgabe
if [ "$UPDATE" = 1 ]; then
  echo "Version $KGW_VERSION installiert."
  exit 0
fi
FERTIG=$(python3 -c "import sys; sys.path.insert(0,'$APP'); import kigw; print(kigw.lade_settings()['einrichtung_fertig'])")
IPS=$(ip -4 -o addr show scope global | awk '$2 !~ /^(docker|br-|veth)/ {split($4,a,"/"); print a[1]}')
echo
echo "================================================================"
echo " KI-Gateway $KGW_VERSION ist installiert."
echo
echo " Im Browser öffnen (die Zertifikatswarnung beim ersten Aufruf bestätigen):"
for ip in $IPS; do echo "   https://$ip"; done
if [ "$FERTIG" = "False" ]; then
  echo
  echo " Einrichtungscode (einmalig): $(python3 $APP/helper.py neuer-code)"
  echo " Der Assistent führt durch linuxmuster, Anbieter und Modelle, HTTPS, Budgets und Rollen."
else
  echo " Die Einrichtung ist abgeschlossen. Notfallzugang: sudo ki-gateway neuer-code"
fi
echo "================================================================"
