#!/usr/bin/env bash
set -euo pipefail
umask 022

usage() {
  echo 'Usage: sudo bash scripts/install-controller.sh [CONTROLLER_IPV4]'
  echo 'Supply the IPv4 address seen by DB nodes on the first install.'
  echo 'On reinstall or upgrade, omit the address to keep /etc/dboc/controller.env.'
}
if [[ ${1:-} == --help ]]; then
  usage
  exit 0
fi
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
  /usr/bin/python3 - "$1" <<'PY'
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
apt-get install -y --no-install-recommends ca-certificates curl python3 python3-venv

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
/usr/bin/python3 -m venv "$release/.venv"
"$release/.venv/bin/python" -m pip --isolated --disable-pip-version-check install -r "$release/requirements.txt"
"$release/.venv/bin/python" -m pip check
(cd "$release" && runuser -u dboc -- .venv/bin/python -B -c 'import dboc.main')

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
echo 'Check HTTPS and complete first-admin setup using docs/INSTALL.md.'
