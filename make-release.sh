#!/bin/bash
# Update-Paket bauen: ki-gateway-<VERSION>.tar.gz (für „System“ → „Update installieren“ oder die Erstinstallation)
#   bash make-release.sh [ZIELORDNER]
# Zeilenenden werden auf Linux (LF) umgestellt, falls die Dateien unter Windows bearbeitet wurden.
set -euo pipefail
QUELLE=$(cd "$(dirname "$0")" && pwd)
V=$(tr -d '[:space:]' < "$QUELLE/VERSION")
ZIEL=$(cd "${1:-.}" && pwd)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
mkdir "$TMP/ki-gateway"
( cd "$QUELLE" && tar --force-local --exclude=./vm-tests --exclude=./tests --exclude=./.github --exclude=./.git --exclude=__pycache__ --exclude='*.pyc' -cf - . ) \
  | ( cd "$TMP/ki-gateway" && tar --force-local -xf - )
find "$TMP/ki-gateway" -type f \( -name '*.sh' -o -name '*.py' -o -name '*.html' -o -name '*.yml' -o -name '*.md' \
  -o -name 'VERSION' -o -name 'ki-gateway' -o -name '*.service' -o -name '*.timer' -o -name '*.path' \) \
  -exec sed -i 's/\r$//' {} +
chmod 755 "$TMP/ki-gateway/install.sh" "$TMP/ki-gateway/ki-gateway"
( cd "$TMP" && tar --force-local --owner=0 --group=0 -czf "$ZIEL/ki-gateway-$V.tar.gz" ki-gateway )
( cd "$ZIEL" && sha256sum "ki-gateway-$V.tar.gz" > "ki-gateway-$V.tar.gz.sha256" )
echo "$ZIEL/ki-gateway-$V.tar.gz"
