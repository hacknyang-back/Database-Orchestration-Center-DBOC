#!/usr/bin/env bash
# HackNyang DBOC Maestro — run the Controller from this source checkout (development / lab).
# A system service install is a different path: sudo bash scripts/install-controller.sh (see docs/INSTALL.md).
#
#   scripts/run-dboc.sh                 run in the foreground (Ctrl+C stops it)
#   scripts/run-dboc.sh start           run in the background (log: <data>/dboc.log, pid: <data>/dboc.pid)
#   scripts/run-dboc.sh stop [--force]  stop this checkout's Controller (refuses while a job runs unless --force)
#   scripts/run-dboc.sh restart [--force]
#   scripts/run-dboc.sh status          process, listener, paths and an HTTPS check
#   scripts/run-dboc.sh check           validate venv, paths, key/data pairing and the port; starts nothing
#   scripts/run-dboc.sh config [IPv4]   write the Controller IPv4 seen by DB nodes to the run config
#
# Settings: environment variables > run config (~/.config/dboc/run.env, or $DBOC_RUN_ENV) > defaults.
#   DBOC_CONTROLLER_IP  required; the address DB nodes see (MariaDB account host restriction, firewall rule, TLS SAN)
#   DBOC_DATA_DIR       default <checkout>/var          (SQLite, TLS, logs, Controller-side backups)
#   DBOC_MASTER_KEY     default ~/.config/dboc/master.key  (kept apart from the data; both are needed to decrypt secrets)
#   DBOC_LISTEN         default 127.0.0.1               DBOC_PORT default 8004
# Nothing here deletes, moves or re-initialises data, keys or certificates.
set -euo pipefail
umask 077

REPO=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
RUN_ENV=${DBOC_RUN_ENV:-$HOME/.config/dboc/run.env}
PY="$REPO/.venv/bin/python"
KEYS=(DBOC_CONTROLLER_IP DBOC_LISTEN DBOC_PORT DBOC_DATA_DIR DBOC_MASTER_KEY)
ACTIVE_JOB_STATES="'queued','running','verifying'"

say() { printf '%s\n' "$*"; }
warn() { printf '주의: %s\n' "$*" >&2; }
die() { printf '오류: %s\n' "$*" >&2; exit 1; }
usage() { sed -n '2,19p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

# ---- settings -------------------------------------------------------------------------------
declare -A FROM
load_settings() {
  local k line key val
  for k in "${KEYS[@]}"; do if [[ -n ${!k:-} ]]; then FROM[$k]="env"; fi; done
  if [[ -f $RUN_ENV ]]; then
    # KEY=VALUE lines only; the file is parsed, never sourced, and only the keys above are accepted
    while IFS= read -r line || [[ -n $line ]]; do
      [[ $line =~ ^[[:space:]]*(#|$) ]] && continue
      [[ $line =~ ^[[:space:]]*(DBOC_[A-Z_]+)=(.*)$ ]] || { warn "$RUN_ENV: 무시한 줄: $line"; continue; }
      key=${BASH_REMATCH[1]} val=${BASH_REMATCH[2]}
      val=${val%\"}; val=${val#\"}; val=${val%\'}; val=${val#\'}
      if [[ " ${KEYS[*]} " != *" $key "* ]]; then warn "$RUN_ENV: 알 수 없는 키 $key"; continue; fi
      if [[ -z ${!key:-} ]]; then printf -v "$key" '%s' "$val"; FROM[$key]="file"; fi
    done < "$RUN_ENV"
  fi
  : "${DBOC_DATA_DIR:=$REPO/var}" "${DBOC_MASTER_KEY:=$HOME/.config/dboc/master.key}" "${DBOC_LISTEN:=127.0.0.1}" "${DBOC_PORT:=8004}"
  for k in "${KEYS[@]}"; do if [[ -z ${FROM[$k]:-} ]]; then FROM[$k]="default"; fi; done
  if [[ -z ${DBOC_CONTROLLER_IP:-} ]]; then FROM[DBOC_CONTROLLER_IP]="unset"; fi
  [[ $DBOC_PORT =~ ^[0-9]+$ ]] && (( DBOC_PORT > 0 && DBOC_PORT < 65536 )) || die "DBOC_PORT 값이 올바르지 않습니다: $DBOC_PORT"
  export "${KEYS[@]}"
}

valid_ipv4() {  # usable unicast IPv4 (not loopback / unspecified / multicast)
  /usr/bin/python3 -I -c 'import sys, ipaddress
try:
    ip = ipaddress.IPv4Address(sys.argv[1]); sys.exit(1 if ip.is_loopback or ip.is_unspecified or ip.is_multicast else 0)
except ValueError:
    sys.exit(1)' "$1"
}

candidates() { ip -4 -o addr show scope global 2>/dev/null | awk '{split($4, a, "/"); print a[1] "  (" $2 ")"}'; }

write_run_env() {  # $1 = controller ip; keeps the other keys already in the file
  local ip=$1 tmp
  [[ -d $(dirname "$RUN_ENV") ]] || install -d -m 0700 "$(dirname "$RUN_ENV")"
  tmp=$(mktemp "$(dirname "$RUN_ENV")/.run.env.XXXXXX")
  {
    echo "# DBOC Maestro source-checkout run settings (scripts/run-dboc.sh). KEY=VALUE, no shell syntax."
    echo "DBOC_CONTROLLER_IP=$ip"
    [[ -f $RUN_ENV ]] && grep -E '^(DBOC_LISTEN|DBOC_PORT|DBOC_DATA_DIR|DBOC_MASTER_KEY)=' "$RUN_ENV" || true
  } > "$tmp"
  chmod 0600 "$tmp"; mv -f "$tmp" "$RUN_ENV"
  say "저장했습니다: $RUN_ENV (DBOC_CONTROLLER_IP=$ip)"
}

ensure_controller_ip() {
  if [[ -n ${DBOC_CONTROLLER_IP:-} ]]; then
    valid_ipv4 "$DBOC_CONTROLLER_IP" || die "DBOC_CONTROLLER_IP=$DBOC_CONTROLLER_IP 는 DB 노드가 볼 수 있는 IPv4가 아닙니다 (루프백 불가)."
    return
  fi
  if [[ ! -t 0 ]]; then
    die "DB 노드에서 보이는 Controller IPv4가 설정되지 않았습니다. 먼저 'scripts/run-dboc.sh config <IPv4>'를 실행하세요."
  fi
  say "DB 노드에서 보이는 Controller의 IPv4 주소가 필요합니다 (MariaDB 계정의 접속 원본 제한·방화벽 규칙에 쓰임)."
  say "이 서버의 주소:"; candidates | sed 's/^/  /'
  local ip; read -rp 'Controller IPv4: ' ip
  valid_ipv4 "$ip" || die "올바른 IPv4가 아닙니다: $ip"
  write_run_env "$ip"; DBOC_CONTROLLER_IP=$ip; FROM[DBOC_CONTROLLER_IP]="file"; export DBOC_CONTROLLER_IP
}

# ---- checks ---------------------------------------------------------------------------------
ensure_venv() {
  if [[ ! -x $PY ]]; then
    [[ -t 0 ]] || die ".venv가 없습니다. docs/INSTALL.md의 '소스 체크아웃에서 실행' 순서대로 가상환경을 만드세요."
    local a; read -rp '.venv가 없습니다. 지금 만들고 requirements.txt를 설치할까요? [Y/n] ' a
    [[ -z $a || $a =~ ^[Yy] ]] || die "가상환경 없이 실행할 수 없습니다."
    local pin; pin=$(grep -m1 -E '^pip==[0-9.]+$' "$REPO/requirements.txt") || die "requirements.txt에 pip 고정 버전이 없습니다."
    /usr/bin/python3 -I -m venv "$REPO/.venv"
    # Ubuntu's venv starts with pip 22.0.2 (published advisories): replace it first, then install with the new pip
    "$PY" -I -m pip --disable-pip-version-check install "$pin"
    "$PY" -I -m pip --disable-pip-version-check install -r "$REPO/requirements.txt"
  fi
  "$PY" -I -c 'import fastapi, uvicorn, asyncssh, pymysql, cryptography' 2>/dev/null \
    || die "필요한 패키지가 없습니다. '$PY -m pip install -r requirements.txt'를 실행하세요."
}

check_data_key() {
  local db="$DBOC_DATA_DIR/dboc.sqlite3"
  if [[ -f $db && ! -f $DBOC_MASTER_KEY ]]; then
    die "데이터($db)는 있는데 마스터 키($DBOC_MASTER_KEY)가 없습니다. 새 키를 만들면 저장된 SSH·DB 자격 증명을 복호화할 수 없으므로 시작하지 않습니다. 키 백업을 같은 경로에 복원하거나 DBOC_MASTER_KEY를 올바른 파일로 지정하세요."
  fi
  if [[ -f $DBOC_MASTER_KEY ]]; then
    local mode; mode=$(stat -c %a "$DBOC_MASTER_KEY")
    [[ $mode == 600 || $mode == 400 ]] || warn "마스터 키 권한이 $mode 입니다 (권장 0600): chmod 600 '$DBOC_MASTER_KEY'"
  fi
  if [[ ! -f $db ]]; then
    say "새 데이터 디렉터리입니다: $DBOC_DATA_DIR — 시작 후 브라우저에서 최초 관리자를 만듭니다."
    [[ -f $DBOC_MASTER_KEY ]] && warn "기존 마스터 키를 새 데이터와 함께 사용합니다: $DBOC_MASTER_KEY"
  fi
}

listener_pid() { ss -Hltnp "sport = :$DBOC_PORT" 2>/dev/null | grep -o 'pid=[0-9]*' | head -1 | cut -d= -f2 || true; }
port_busy() { ss -Hltn "sport = :$DBOC_PORT" 2>/dev/null | grep -q .; }

proc_env() {  # $1 pid, $2 key, $3 default when the process did not set it
  local v; v=$(tr '\0' '\n' < "/proc/$1/environ" 2>/dev/null | sed -n "s/^$2=//p" | head -1)
  echo "${v:-$3}"
}

is_our_controller() {  # pid runs `python -m dboc.main` from this checkout, as this user, for these data dir and port
  local pid=$1
  [[ -n $pid && -r /proc/$pid/cmdline ]] || return 1
  [[ $(stat -c %u "/proc/$pid") == "$(id -u)" ]] || return 1
  tr '\0' ' ' < "/proc/$pid/cmdline" | grep -q -- '-m dboc.main' || return 1
  [[ $(readlink "/proc/$pid/cwd" 2>/dev/null) == "$REPO" ]] || return 1
  [[ $(proc_env "$pid" DBOC_PORT 8004) == "$DBOC_PORT" ]] || return 1
  [[ $(realpath -m "$(proc_env "$pid" DBOC_DATA_DIR "$REPO/var")") == "$(realpath -m "$DBOC_DATA_DIR")" ]]
}

running_pid() {
  local pid=""
  [[ -f $DBOC_DATA_DIR/dboc.pid ]] && pid=$(<"$DBOC_DATA_DIR/dboc.pid")
  if is_our_controller "$pid"; then echo "$pid"; return; fi
  pid=$(listener_pid)
  if is_our_controller "$pid"; then echo "$pid"; return; fi
  # started by hand without the pid file and the port not visible to ss: look for this checkout's process
  for pid in $(pgrep -u "$(id -u)" -f -- '-m dboc.main' || true); do
    if is_our_controller "$pid"; then echo "$pid"; return; fi
  done
}

active_jobs() {  # read-only look at the job table: "id:status:title" per line
  local db="$DBOC_DATA_DIR/dboc.sqlite3"
  [[ -f $db ]] || return 0
  "$PY" -I - "$db" <<PYEOF 2>/dev/null || true
import sqlite3, sys
c = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=5)
for r in c.execute("SELECT id, status, title FROM jobs WHERE status IN ($ACTIVE_JOB_STATES) ORDER BY id"):
    print(f"{r[0]}:{r[1]}:{r[2]}")
PYEOF
}

url_host() { case $DBOC_LISTEN in 0.0.0.0|127.0.0.1|localhost) echo localhost ;; *) echo "$DBOC_LISTEN" ;; esac; }

https_check() {  # prints the /api/setup answer; verifies against the Controller's own certificate when the name matches
  local host; host=$(url_host)
  local cert="$DBOC_DATA_DIR/tls/cert.pem" opts=(--silent --show-error --max-time 5)
  if [[ -f $cert && $host == localhost ]]; then opts+=(--cacert "$cert"); else opts+=(--insecure); fi
  curl "${opts[@]}" "https://$host:$DBOC_PORT/api/setup"
}

show_settings() {
  say "설정 (우선순위: 환경 변수 > $RUN_ENV > 기본값)"
  local k
  for k in "${KEYS[@]}"; do printf '  %-19s %-44s [%s]\n' "$k" "${!k:-(없음)}" "${FROM[$k]}"; done
}

# ---- commands -------------------------------------------------------------------------------
preflight() {  # common to run/start/check
  ensure_venv
  ensure_controller_ip
  check_data_key
  local pid; pid=$(running_pid)
  if [[ -n $pid ]]; then
    say "이 체크아웃의 Controller가 이미 실행 중입니다 (PID $pid). 상태: scripts/run-dboc.sh status · 중지: scripts/run-dboc.sh stop"
    return 3
  fi
  if port_busy; then
    die "포트 $DBOC_PORT 를 다른 프로세스가 사용 중입니다 (PID $(listener_pid || echo '?')). systemd 설치본(dboc.service)이나 다른 체크아웃이 같은 포트를 쓰는지 확인하세요."
  fi
  [[ -d $DBOC_DATA_DIR ]] || install -d -m 0700 "$DBOC_DATA_DIR"   # never re-mode an existing data directory
}

cmd_run() {
  local rc=0; preflight || rc=$?
  (( rc == 3 )) && exit 1
  say "HackNyang DBOC Maestro — 포그라운드 실행 (중지: Ctrl+C)"
  show_settings
  say "브라우저: https://$(url_host):$DBOC_PORT"
  cd "$REPO"
  exec "$PY" -W ignore -m dboc.main
}

cmd_start() {
  local rc=0; preflight || rc=$?
  (( rc == 3 )) && return 0
  local log="$DBOC_DATA_DIR/dboc.log" pid
  cd "$REPO"
  printf '\n==== %s scripts/run-dboc.sh start ====\n' "$(date '+%F %T')" >> "$log"
  nohup setsid "$PY" -W ignore -m dboc.main >> "$log" 2>&1 < /dev/null &
  pid=$!
  echo "$pid" > "$DBOC_DATA_DIR/dboc.pid"
  for _ in $(seq 1 60); do
    if ! kill -0 "$pid" 2>/dev/null; then
      warn "Controller가 시작 중에 종료되었습니다. 로그:"; tail -n 20 "$log" >&2; rm -f "$DBOC_DATA_DIR/dboc.pid"; exit 1
    fi
    if https_check >/dev/null 2>&1; then
      say "시작했습니다: PID $pid · https://$(url_host):$DBOC_PORT · 로그 $log"; return 0
    fi
    sleep 0.5
  done
  warn "PID $pid 는 실행 중이지만 30초 안에 HTTPS 응답이 없습니다. 로그를 확인하세요: $log"
  return 1
}

cmd_stop() {
  local force=${1:-} pid jobs
  pid=$(running_pid)
  if [[ -z $pid ]]; then
    say "이 체크아웃의 Controller는 실행 중이 아닙니다."
    port_busy && say "  (포트 $DBOC_PORT 는 다른 프로세스가 사용 중: PID $(listener_pid || echo '?') — 건드리지 않습니다)"
    rm -f "$DBOC_DATA_DIR/dboc.pid"; return 0
  fi
  jobs=$(active_jobs)
  if [[ -n $jobs && $force != --force ]]; then
    warn "진행 중인 작업이 있어 중지하지 않습니다 (중지하면 '중단됨'으로 기록되고 노드 상태를 다시 확인해야 합니다):"
    sed 's/^/  #/' <<<"$jobs" >&2
    die "작업이 끝난 뒤 다시 실행하거나, 영향을 이해했다면 --force를 붙이세요."
  fi
  kill -TERM "$pid"
  for _ in $(seq 1 40); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
  if kill -0 "$pid" 2>/dev/null; then die "PID $pid 가 20초 안에 끝나지 않았습니다. 상태를 확인한 뒤 직접 종료하세요."; fi
  rm -f "$DBOC_DATA_DIR/dboc.pid"
  say "중지했습니다 (PID $pid)."
}

cmd_status() {
  local pid; pid=$(running_pid)
  show_settings
  say "경로"
  printf "  %s: %s\n" "SQLite" "$DBOC_DATA_DIR/dboc.sqlite3 $([[ -f $DBOC_DATA_DIR/dboc.sqlite3 ]] && echo '(있음)' || echo '(없음)')"
  printf '  %s: %s\n' "마스터 키" "$DBOC_MASTER_KEY $([[ -f $DBOC_MASTER_KEY ]] && echo "(있음, $(stat -c %a "$DBOC_MASTER_KEY"))" || echo '(없음)')"
  printf '  %s: %s\n' "TLS 인증서" "$DBOC_DATA_DIR/tls/cert.pem $([[ -f $DBOC_DATA_DIR/tls/cert.pem ]] && echo '(있음)' || echo '(없음 — 첫 시작에 자체 서명 생성)')"
  if [[ -n $pid ]]; then
    say "프로세스: 실행 중 PID $pid (시작 $(ps -o lstart= -p "$pid"))"
    local pip; pip=$(proc_env "$pid" DBOC_CONTROLLER_IP "")
    if [[ -z $pip ]]; then
      warn "실행 중인 프로세스에 DBOC_CONTROLLER_IP가 없습니다 (기본값 127.0.0.1로 동작 중). 'scripts/run-dboc.sh restart'로 설정을 적용하세요."
    elif [[ $pip != "${DBOC_CONTROLLER_IP:-}" ]]; then
      warn "실행 중인 프로세스의 DBOC_CONTROLLER_IP는 $pip 입니다 (현재 설정과 다름)."
    fi
    printf '  HTTPS /api/setup: '; https_check || true; echo
    say "브라우저: https://$(url_host):$DBOC_PORT"
    local jobs; jobs=$(active_jobs); [[ -n $jobs ]] && { say "진행 중인 작업:"; sed 's/^/  #/' <<<"$jobs"; }
  else
    say "프로세스: 실행 중이 아님"
    port_busy && say "  포트 $DBOC_PORT 사용 중: PID $(listener_pid || echo '?') (이 체크아웃의 Controller 아님)"
  fi
  return 0
}

cmd_check() {
  local rc=0; preflight || rc=$?
  show_settings
  (( rc == 3 )) && say "결과: 설정 정상 · 이미 실행 중" || say "결과: 시작 가능 (아무것도 시작하지 않았습니다)"
}

cmd_config() {
  if [[ -n ${1:-} ]]; then
    valid_ipv4 "$1" || die "DB 노드가 볼 수 있는 IPv4가 아닙니다: $1"
    write_run_env "$1"
  else
    unset DBOC_CONTROLLER_IP; FROM[DBOC_CONTROLLER_IP]="unset"
    [[ -t 0 ]] || die "사용법: scripts/run-dboc.sh config <IPv4>"
    ensure_controller_ip
  fi
}

load_settings
case ${1:-run} in
  run) cmd_run ;;
  start) cmd_start ;;
  stop) cmd_stop "${2:-}" ;;
  restart) cmd_stop "${2:-}"; cmd_start ;;
  status) cmd_status ;;
  check) cmd_check ;;
  config) cmd_config "${2:-}" ;;
  -h|--help|help) usage ;;
  *) usage >&2; exit 2 ;;
esac
