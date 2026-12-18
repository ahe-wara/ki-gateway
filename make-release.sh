#!/bin/bash
# Paket bauen: ki-gateway-<VERSION>.tar.gz mit install.sh, docker-compose.yml und dem Image (für Installation
# ohne Zugriff auf ghcr.io und für „System“ → „Paket installieren“).
#   docker build --build-arg VERSION=$(cat VERSION) -t ghcr.io/ahe-wara/ki-gateway:$(cat VERSION) .
#   bash make-release.sh [ZIELORDNER]
set -euo pipefail
QUELLE=$(cd "$(dirname "$0")" && pwd)
V=$(tr -d '[:space:]' < "$QUELLE/VERSION")
IMAGE=${KIGW_IMAGE:-ghcr.io/ahe-wara/ki-gateway}:$V
ZIEL=$(cd "${1:-.}" && pwd)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
P="$TMP/ki-gateway"
mkdir -p "$P/images"
for f in install.sh ki-gateway docker-compose.yml VERSION README.md CHANGELOG.md LICENSE SECURITY.md; do
  sed 's/\r$//' "$QUELLE/$f" > "$P/$f"
done
chmod 755 "$P/install.sh" "$P/ki-gateway"
[ "$(docker image inspect "$IMAGE" --format '{{ index .Config.Labels "org.opencontainers.image.version" }}')" = "$V" ] \
  || { echo "Image $IMAGE fehlt oder trägt eine andere Version"; exit 1; }
docker save "$IMAGE" -o "$P/images/ki-gateway.tar"
( cd "$TMP" && tar --owner=0 --group=0 -czf "$ZIEL/ki-gateway-$V.tar.gz" ki-gateway )
( cd "$ZIEL" && sha256sum "ki-gateway-$V.tar.gz" > "ki-gateway-$V.tar.gz.sha256" )
echo "$ZIEL/ki-gateway-$V.tar.gz"
