#!/bin/bash
# Prüft die Images des Gateways auf bekannte Sicherheitslücken (hoch/kritisch, für die es eine Korrektur gibt):
# PostgreSQL, LiteLLM und Caddy aus docker-compose.yml und das eigene Image (Argument).
# Schreibt bericht.md; Rückgabe 3, wenn etwas gefunden wurde (andere Werte: Scan fehlgeschlagen).
#   bash .github/sicherheitsscan.sh ghcr.io/ahe-wara/ki-gateway:1.0.0
set -euo pipefail
TRIVY="aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36"
IMAGES=$(sed -n 's/^ *image: *\([^$ ][^ ]*@sha256:[0-9a-f]\{64\}\).*/\1/p' docker-compose.yml)
ERGEBNIS=$(mktemp -d)
mkdir -p "$HOME/.cache/trivy"
for i in $IMAGES "$@"; do
  echo "Prüfe $i"
  docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v "$HOME/.cache/trivy:/root/.cache/trivy" \
    "$TRIVY" image --quiet --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed --format json "$i" \
    > "$ERGEBNIS/$(echo "${i%@*}" | tr '/:' '__').json"
done
python3 - "$ERGEBNIS" > bericht.md <<'PY'
import glob, json, os, sys
funde, zeilen = 0, []
for datei in sorted(glob.glob(os.path.join(sys.argv[1], "*.json"))):
    d = json.load(open(datei))
    image = d.get("ArtifactName", os.path.basename(datei))
    v = [x for r in d.get("Results") or [] for x in r.get("Vulnerabilities") or []]
    kritisch = sum(1 for x in v if x["Severity"] == "CRITICAL")
    zeilen.append(f"| `{image}` | {kritisch} | {len(v) - kritisch} |")
    funde += len(v)
    for x in sorted(v, key=lambda x: (x["Severity"] != "CRITICAL", x["VulnerabilityID"]))[:15]:
        zeilen.append(f"| &nbsp;&nbsp;{x['VulnerabilityID']} | {x['Severity'].lower()} | {x['PkgName']} {x.get('InstalledVersion', '')}"
                      f" → {x.get('FixedVersion', '')} |")
print("Wochenscan der Images (Trivy, nur hoch/kritisch mit verfügbarer Korrektur).\n")
print("| Image / Lücke | kritisch | hoch / Paket |\n|---|---|---|")
print("\n".join(zeilen))
print("\nVorgehen: Dependabot-PR für das betroffene Image abwarten oder Digest in `docker-compose.yml` bzw. `Dockerfile` "
      "von Hand erhöhen, Prüfung abwarten, neues Release taggen. Die Schulen sehen das Update unter „System“.")
sys.exit(3 if funde else 0)
PY
