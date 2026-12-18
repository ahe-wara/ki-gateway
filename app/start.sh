#!/bin/sh
# Startet den Teil des KI-Gateways, den docker-compose.yml als Befehl angibt.
set -e
case "${1:-web}" in
  web)       exec python3 /app/web.py ;;
  kisync)    exec python3 /app/kisync.py --schleife ;;
  steuerung) exec python3 /app/helper.py dienst ;;
  abholung)  mkdir -p /run/sshd && exec /usr/sbin/sshd -D -e -f /app/sshd_config ;;
  *)         exec "$@" ;;
esac
