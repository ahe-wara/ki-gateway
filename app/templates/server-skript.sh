#!/bin/bash
# KI-Gateway {{ version }}: Verteilung der Zugangsdateien auf dem linuxmuster-Server einrichten.
# Erzeugt am {{ datum }} für das Gateway {{ gw }}.
# Aufruf auf dem linuxmuster-Server als root:  bash ki-gateway-server.sh
# Danach diese Datei löschen (sie enthält die SSH-Schlüssel für das Abholen).
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Bitte als root ausführen."; exit 1; }

install -d -m 0700 /root/.ssh
( umask 077
cat > /root/.ssh/ki-gateway_keys <<'SCHLUESSEL'
{{ key_keys }}
SCHLUESSEL
cat > /root/.ssh/ki-gateway_termine <<'SCHLUESSEL'
{{ key_termine }}
SCHLUESSEL
echo '{% if port == 22 %}{{ gw }}{% else %}[{{ gw }}]:{{ port }}{% endif %} {{ hostkey }}' > /root/.ssh/ki-gateway_known_hosts )

cat > /usr/local/sbin/ki-gateway-verteilen.sh <<'SKRIPT'
#!/bin/bash
# ki-gateway-verteilen.sh - läuft auf dem linuxmuster-Server (root, alle 5 Minuten per cron)
#  1. bringt die Terminliste der Lehrkräfte zum Gateway
#  2. holt die Zugangsdateien vom Gateway ab
#  3. legt sie als KI-Zugang-<projekt>.txt ins Home-Laufwerk (nur für den Besitzer lesbar)
#     und entfernt Dateien von Personen, die nicht mehr dabei sind
# Das Gateway hat keine Rechte auf dem Server: der Server holt ab.
set -u
GW=abholen@{{ gw }}
TERMINE={{ csv }}
ABLAGE=/var/lib/ki-gateway-verteilung
LISTE=$ABLAGE/.verteilt
SSH="ssh -p {{ port }} -o BatchMode=yes -o ConnectTimeout=10 -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=/root/.ssh/ki-gateway_known_hosts"

mkdir -p "$ABLAGE/keys" && chmod 700 "$ABLAGE"

# 1. Terminliste zum Gateway (Schlüssel darf dort nur in den Termine-Ordner schreiben)
if [ -f "$TERMINE" ]; then
  rsync -t -e "$SSH -i /root/.ssh/ki-gateway_termine" "$TERMINE" "$GW:KI-Termine.csv" \
    || echo "Terminliste konnte nicht übertragen werden"
fi

# 2. Zugangsdateien abholen (Schlüssel darf dort nur den keys-Ordner lesen)
rsync -rt --delete -e "$SSH -i /root/.ssh/ki-gateway_keys" "$GW:" "$ABLAGE/keys/" \
  || { echo "Abholen fehlgeschlagen - keine Änderungen an den Home-Laufwerken"; exit 1; }
date '+%Y-%m-%d %H:%M:%S' > "$ABLAGE/letzter-abruf"
rsync -t -e "$SSH -i /root/.ssh/ki-gateway_termine" "$ABLAGE/letzter-abruf" "$GW:letzter-abruf" 2>/dev/null || true

# 3. in die Home-Laufwerke verteilen
# Sicherheit: Was vom Gateway kommt, wird geprüft (Namen, Größe, nur Azubis und Lehrkräfte). Ins Home-Laufwerk
# schreibt root so, dass keine Verknüpfung (Symlink) darin befolgt wird: Datei neu anlegen, dann umbenennen.
neu=$(mktemp)
for datei in "$ABLAGE"/keys/*/*.txt; do
  [ -f "$datei" ] && [ ! -L "$datei" ] || continue
  projekt=$(basename "$(dirname "$datei")")
  sam=$(basename "$datei" .txt)
  if ! [[ $sam =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ && $projekt =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] \
     || [ "$(stat -c %s "$datei")" -gt 20000 ]; then
    echo "übersprungen (Name oder Größe ungültig): $projekt/$sam"; continue
  fi
  home=$(ldbsearch -H /var/lib/samba/private/sam.ldb \
         "(&(sAMAccountName=$sam)(|(sophomorixRole=student)(sophomorixRole=teacher)))" unixHomeDirectory 2>/dev/null \
         | sed -n 's/^unixHomeDirectory: //p')
  uid=$(getent passwd -- "$sam" | cut -d: -f3)   # Unix-ID kommt von winbind
  [ -n "$home" ] && [ "$(printf '%s\n' "$home" | wc -l)" = 1 ] && [ -d "$home" ] && [[ $uid =~ ^[0-9]+$ ]] \
    && [ "$uid" -ge 1000 ] || { echo "kein Home für $sam"; continue; }
  ziel="$home/KI-Zugang-$projekt.txt"
  python3 - "$datei" "$ziel" "$uid" <<'PY'
import os, sys
quelle, ziel, uid = sys.argv[1], sys.argv[2], int(sys.argv[3])
with open(quelle, "rb") as f:
    daten = f.read().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")     # Windows-Zeilenenden für den Editor
ordner, name = os.path.split(ziel)
d = os.open(ordner, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
try:
    try:
        with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=d), "rb") as alt:
            if alt.read(len(daten) + 1) == daten:
                sys.exit(3)                                  # unverändert
    except OSError:
        pass
    tmp = f".{name}.{os.getpid()}.neu"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=d), "wb") as f:
        os.fchown(f.fileno(), uid, 100)
        os.fchmod(f.fileno(), 0o600)
        f.write(daten)
    os.rename(tmp, name, src_dir_fd=d, dst_dir_fd=d)        # ersetzt auch eine Verknüpfung, ohne ihr zu folgen
finally:
    os.close(d)
PY
  case $? in
    0) echo "$(date '+%F %T') verteilt: $sam ($projekt)" ;;
    3) ;;
    *) echo "$(date '+%F %T') nicht geschrieben: $sam ($projekt)" ;;
  esac
  echo "$ziel" >> "$neu"
done

# Dateien entfernen, deren Besitzer nicht mehr dabei ist
if [ -f "$LISTE" ]; then
  grep -vxF -f "$neu" "$LISTE" | while read -r alt; do
    rm -f "$alt" && echo "$(date '+%F %T') entfernt: $alt"
  done
fi
sort -u "$neu" > "$LISTE"; rm -f "$neu"
SKRIPT
chmod 755 /usr/local/sbin/ki-gateway-verteilen.sh
echo '*/5 * * * * root /usr/local/sbin/ki-gateway-verteilen.sh >> /var/log/ki-gateway-verteilen.log 2>&1' \
  > /etc/cron.d/ki-gateway-verteilen

echo "Erster Lauf:"
if /usr/local/sbin/ki-gateway-verteilen.sh; then
  echo "Fertig. Der Server holt ab jetzt alle 5 Minuten ab (Protokoll: /var/log/ki-gateway-verteilen.log)."
  echo "Bitte diese Datei jetzt löschen: rm -f $0"
else
  echo "Das Gateway {{ gw }} war nicht erreichbar. Netz und Adresse prüfen, dann erneut ausführen."
  exit 1
fi
