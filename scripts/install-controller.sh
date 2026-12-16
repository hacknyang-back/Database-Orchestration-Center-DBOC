#!/usr/bin/env bash
set -euo pipefail
umask 022

# HackNyang DBOC Maestro — install or upgrade the Controller as a systemd service on a NEW Ubuntu 22.04 host.
# Service layout: /opt/dboc/releases/* (code + venv), /etc/dboc/controller.env (settings), /var/lib/dboc (SQLite, TLS),
# /var/lib/dboc-key (master key), user `dboc`, unit dboc.service. A source-checkout Controller (scripts/run-dboc.sh, data in
# <checkout>/var, key in ~/.config/dboc) is a different installation: this script never reads, moves or deletes that data.
usage() {
  echo 'Usage: sudo bash scripts/install-controller.sh [--allow-dev-data] [CONTROLLER_IPV4]'
  echo 'Supply the IPv4 address seen by DB nodes on the first install.'
  echo 'On reinstall or upgrade, omit the address to keep /etc/dboc/controller.env.'
  echo '--allow-dev-data  install even though this checkout holds source-run Controller data (var/dboc.sqlite3).'
  echo '                  The service starts EMPTY in /var/lib/dboc; nothing is migrated. Never let two Controllers'
  echo '                  manage the same MariaDB cluster.'
}
allow_dev=0
args=()
for a in "$@"; do
  case $a in
    --help|-h) usage; exit 0 ;;
    --allow-dev-data) allow_dev=1 ;;
    -*) usage >&2; exit 2 ;;
    *) args+=("$a") ;;
  esac
done
set -- "${args[@]}"
if (( EUID != 0 || $# > 1 )); then
  usage >&2
  exit 2
fi

source /etc/os-release
if [[ $ID != ubuntu || $VERSION_ID != 22.04 || $(uname -m) != x86_64 ]]; then
  echo 'This installer targets Ubuntu 22.04 LTS (amd64).' >&2
  exit 1
fi
if [[ $(ps -p 1 -o comm=) != systemd ]]; then
  echo 'A systemd host is required. See docs/INSTALL.md for foreground mode.' >&2
  exit 1
fi

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
config=/etc/dboc/controller.env
base=/opt/dboc
unit=/etc/systemd/system/dboc.service

exec 9>/run/lock/dboc-install.lock
flock -n 9 || { echo 'Another DBOC installer is running.' >&2; exit 1; }

# ---- guards: checked before anything is installed or changed ----
if [[ -e $repo/var/dboc.sqlite3 ]] && (( ! allow_dev )); then
  cat >&2 <<MSG
This checkout holds data of a source-run Controller ($repo/var/dboc.sqlite3).
The system service would be a second, EMPTY Controller in /var/lib/dboc (nothing is migrated), and two Controllers
must not manage the same MariaDB cluster. To keep using the existing data, run: scripts/run-dboc.sh
To install the service anyway (for example after retiring the source-run Controller), add --allow-dev-data.
MSG
  exit 1
fi
conf_get() { if [[ -r $config ]]; then sed -n "s/^$1=//p" "$config" | tail -1; fi; }
port=$(conf_get DBOC_PORT); port=${port:-8004}
busy=0 listener="" service_pid=0
if ss -Hltn "sport = :$port" 2>/dev/null | grep -q .; then
  busy=1
  listener=$(ss -Hltnp "sport = :$port" 2>/dev/null | grep -o 'pid=[0-9]*' | head -1 | cut -d= -f2 || true)
  service_pid=$(systemctl show -p MainPID --value dboc.service 2>/dev/null || echo 0)
fi
# refuse when the port is taken and dboc.service is not the one holding it (an upgrade restarts the running service itself)
if (( busy )) && [[ ${service_pid:-0} == 0 || ( -n $listener && $listener != "$service_pid" ) ]]; then
  echo "Port $port is already in use${listener:+ by PID $listener ($(ps -o args= -p "$listener" | cut -c1-80))}, not by dboc.service." >&2
  echo 'Stop it first (a source-run Controller stops with scripts/run-dboc.sh stop) or set DBOC_PORT in the config.' >&2
  exit 1
fi

if [[ -e $config ]]; then
  if (( $# )); then
    echo 'Controller config already exists. Omit the IP to preserve it.' >&2
    exit 2
  fi
else
  if (( $# != 1 )); then
    usage >&2
    exit 2
  fi
  /usr/bin/python3 -I - "$1" <<'PY'
import sys
from ipaddress import IPv4Address

try:
    ip = IPv4Address(sys.argv[1])
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
        raise ValueError
except ValueError:
    sys.exit("Supply the Controller's DB-facing IPv4 address.")
PY
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends ca-certificates curl openssl python3 python3-venv

if ! getent passwd dboc >/dev/null; then
  useradd --system --user-group --home-dir /var/lib/dboc --shell /usr/sbin/nologin dboc
fi
if [[ $(id -gn dboc) != dboc || $(id -u dboc) == 0 || $(getent passwd dboc | cut -d: -f6,7) != /var/lib/dboc:/usr/sbin/nologin ]]; then
  echo 'The existing dboc account conflicts with the dedicated service account.' >&2
  exit 1
fi

install -d -m 0755 "$base" "$base/releases"
install -d -m 0700 /etc/dboc
install -d -m 0700 -o dboc -g dboc /var/lib/dboc /var/lib/dboc-key
if [[ ! -e $config ]]; then
  config_tmp=$(mktemp /etc/dboc/.controller.XXXXXXXX)
  cat > "$config_tmp" <<CONFIG
DBOC_CONTROLLER_IP=$1
DBOC_LISTEN=127.0.0.1
DBOC_PORT=8004
DBOC_DATA_DIR=/var/lib/dboc
DBOC_MASTER_KEY=/var/lib/dboc-key/master.key
CONFIG
  mv -T "$config_tmp" "$config"
fi

release=$(mktemp -d "$base/releases/release.XXXXXXXX")
chmod 0755 "$release"
# Copy only the runtime and required assets. The checkout stays outside the service tree.
tar -C "$repo" --exclude='__pycache__' --exclude='*.pyc' -cf - dboc | tar --no-same-owner -C "$release" -xf -
install -m 0644 "$repo/requirements.txt" "$repo/VERSION" "$release/"
install -D -m 0644 "$repo/scripts/controller_backup.py" "$release/scripts/controller_backup.py"
/usr/bin/python3 -I -m venv "$release/.venv"
# The venv starts with Ubuntu's pip 22.0.2 (advisories in archive and index handling): replace it with the pinned pip
# before it downloads or unpacks anything else.
pip_pin=$(grep -m1 -E '^pip==[0-9.]+$' "$release/requirements.txt") || { echo 'requirements.txt must pin pip.' >&2; exit 1; }
"$release/.venv/bin/python" -I -m pip --isolated --disable-pip-version-check install "$pip_pin"
"$release/.venv/bin/python" -I -m pip --isolated --disable-pip-version-check install -r "$release/requirements.txt"
"$release/.venv/bin/python" -I -m pip check
(cd "$release" && runuser -u dboc -- .venv/bin/python -E -s -B -c 'import dboc.main')

previous=$(readlink "$base/current" || true)
switch_release() {
  ln -s "$1" "$base/.current.$$"
  mv -Tf "$base/.current.$$" "$base/current"
}
install -m 0644 "$repo/deploy/dboc.service" "$unit"
systemctl daemon-reload
switch_release "$release"
if ! systemctl restart dboc.service; then
  if [[ -n $previous ]]; then
    switch_release "$previous"
    systemctl restart dboc.service || true
  fi
  echo 'DBOC failed to start. Inspect: journalctl -u dboc.service -n 100 --no-pager' >&2
  exit 1
fi
systemctl enable dboc.service
echo "Installed release $(cat "$release/VERSION") at $release"

# ---- post-install check: HTTPS answers with the service's own certificate ----
port=$(conf_get DBOC_PORT); port=${port:-8004}
listen=$(conf_get DBOC_LISTEN); listen=${listen:-127.0.0.1}
cert=/var/lib/dboc/tls/cert.pem
case $listen in 0.0.0.0|127.0.0.1) target=127.0.0.1 ;; *) target=$listen ;; esac
answer=""
for _ in $(seq 1 60); do
  if [[ -r $cert ]] && answer=$(curl --silent --show-error --max-time 3 --cacert "$cert" \
       --resolve "localhost:$port:$target" "https://localhost:$port/api/setup" 2>/dev/null); then
    break
  fi
  answer=""
  sleep 0.5
done
if [[ -z $answer ]]; then
  echo "The service started but HTTPS on $target:$port did not answer within 30 s." >&2
  echo 'Inspect: systemctl status dboc.service --no-pager; journalctl -u dboc.service -n 100 --no-pager' >&2
  exit 1
fi
echo "HTTPS check: https://localhost:$port/api/setup -> $answer"
echo "Certificate: $(openssl x509 -in "$cert" -noout -fingerprint -sha256)"
if [[ $answer == *'"needs_setup":true'* ]]; then
  echo 'Next: create the first administrator in the browser. Until then, reach the page only locally or through an SSH tunnel:'
  echo "  ssh -N -L $port:127.0.0.1:$port <user>@<this-controller>   then open https://localhost:$port"
else
  echo "Existing data kept: sign in at https://localhost:$port (through your SSH tunnel or management network)."
fi
echo 'Service control: systemctl status|stop|start|restart dboc.service · logs: journalctl -u dboc.service'
