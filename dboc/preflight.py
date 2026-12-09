"""Preflight (design §7.1): read-only checks before any change. Never installs or restarts anything."""
from __future__ import annotations

import time
from pathlib import Path

from .db import jdumps, jloads
from .inventory import set_host_state
from .jobs import JobContext, JobDefinition, Step, StepFailed
from .mariadb import adapter

# Fixed script (no user-provided parameters). Prints KEY=VALUE lines.
FACTS_SCRIPT = r"""
set +e
. /etc/os-release
echo "os_id=$ID"; echo "os_version=$VERSION_ID"; echo "os_codename=$VERSION_CODENAME"; echo "os_pretty=$PRETTY_NAME"
echo "arch=$(uname -m)"; echo "kernel=$(uname -r)"
echo "hostname=$(hostname)"; echo "fqdn=$(hostname -f 2>/dev/null)"
echo "machine_id=$(cat /etc/machine-id 2>/dev/null)"
echo "ips=$(hostname -I 2>/dev/null)"
echo "cpus=$(nproc)"
echo "mem_kb=$(awk '/^MemTotal/{print $2}' /proc/meminfo)"
echo "swap_kb=$(awk '/^SwapTotal/{print $2}' /proc/meminfo)"
echo "ntp_synced=$(timedatectl show -p NTPSynchronized --value 2>/dev/null)"
echo "time_epoch=$(date +%s.%N)"
echo "disk_root_avail_kb=$(df -Pk / | awk 'NR==2{print $4}')"
echo "disk_varlib_avail_kb=$(df -Pk /var/lib | awk 'NR==2{print $4}')"
echo "sudo_nopasswd=$(sudo -n true 2>/dev/null && echo yes || echo no)"
echo "db_packages=$(dpkg-query -W -f='${Package} ${db:Status-Abbrev}\n' 'mariadb-*' 'mysql-*' 'percona-*' 'galera-*' 2>/dev/null | awk '$2 ~ /^.i/ {print $1}' | tr '\n' ' ')"
echo "datadir_exists=$([ -e /var/lib/mysql ] && echo yes || echo no)"
echo "datadir_nonempty=$([ -n "$(sudo -n ls -A /var/lib/mysql 2>/dev/null)" ] && echo yes || echo no)"
echo "etc_mysql_exists=$([ -e /etc/mysql ] && echo yes || echo no)"
echo "dboc_cnf_exists=$([ -e /etc/mysql/mariadb.conf.d/60-dboc.cnf ] && echo yes || echo no)"
echo "service_mariadb=$(systemctl is-active mariadb 2>/dev/null)"
echo "service_mysql=$(systemctl is-active mysql 2>/dev/null)"
echo "port3306_listen=$(ss -Htln 'sport = :3306' 2>/dev/null | wc -l)"
echo "dpkg_lock=$(sudo -n fuser /var/lib/dpkg/lock-frontend /var/lib/dpkg/lock /var/lib/apt/lists/lock >/dev/null 2>&1 && echo busy || echo free)"
echo "unattended_upgrades=$(apt-config dump 2>/dev/null | awk -F'"' '/APT::Periodic::Unattended-Upgrade /{print $2}')"
echo "ufw=$(sudo -n env LC_ALL=C ufw status 2>/dev/null | head -1 | awk '{print $2}')"
echo "apparmor=$(systemctl is-active apparmor 2>/dev/null)"
echo "has_curl=$(command -v curl >/dev/null && echo yes || echo no)"
echo "nofile_soft=$(ulimit -n)"
"""


def parse_facts(text: str) -> dict:
    facts = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            facts[k.strip()] = v.strip()
    for k in ("cpus", "mem_kb", "swap_kb", "disk_root_avail_kb", "disk_varlib_avail_kb", "port3306_listen", "nofile_soft"):
        try:
            facts[k] = int(facts.get(k, ""))
        except ValueError:
            facts[k] = None
    facts["db_packages"] = facts.get("db_packages", "").split()
    return facts


def _c(cid, category, title, status, detail):
    return {"id": cid, "category": category, "title": title, "status": status, "detail": detail}


def evaluate(facts: dict, *, others: list[dict], controller: dict, repo_http: str | None,
             managed_service: bool) -> list[dict]:
    """Turn raw facts into checks with pass | warn | block | info. Pure function (unit-tested)."""
    c = []
    key = (facts.get("os_id"), facts.get("os_version"))
    support = adapter.OS_SUPPORT.get(key)
    if support and support["verified"]:
        c.append(_c("os", "OS", "배포판·버전", "pass", f"{facts.get('os_pretty')} — 이 빌드의 실노드 검증 기준"))
    elif support:
        c.append(_c("os", "OS", "배포판·버전", "warn", f"{facts.get('os_pretty')} — 설계상 지원 대상이나 이 빌드에서 실노드 미검증"))
    else:
        c.append(_c("os", "OS", "배포판·버전", "block", f"{facts.get('os_pretty')} — 지원하지 않는 OS"))
    arch = facts.get("arch")
    c.append(_c("arch", "OS", "CPU 아키텍처", "pass" if arch == "x86_64" else ("warn" if arch == "aarch64" else "block"), arch))

    c.append(_c("sudo", "접속", "비대화형 sudo", "pass" if facts.get("sudo_nopasswd") == "yes" else "block",
                "sudo -n 사용 가능 (주의: 실습용 NOPASSWD 전체 sudo는 운영 보안 모델이 아님 — 범위 축소 권장)"
                if facts.get("sudo_nopasswd") == "yes" else "sudo -n 실패: 자동화에는 비대화형 sudo가 필요"))

    hn, mid = facts.get("hostname"), facts.get("machine_id")
    dup_hn = [o["name"] for o in others if o["facts"].get("hostname") == hn]
    dup_mid = [o["name"] for o in others if o["facts"].get("machine_id") == mid]
    if controller.get("hostname") == hn:
        dup_hn.append("Controller")
    if controller.get("machine_id") == mid:
        dup_mid.append("Controller")
    c.append(_c("hostname_unique", "OS", "호스트명 고유성", "warn" if dup_hn else "pass",
                f"'{hn}' — 중복: {', '.join(dup_hn)} (report_host·노드 식별 혼동 위험, 2차 복제 전 변경 권장)" if dup_hn else f"'{hn}'"))
    c.append(_c("machine_id_unique", "OS", "machine-id 고유성", "warn" if dup_mid else "pass",
                f"{mid[:12]}… — 중복: {', '.join(dup_mid)} (VM 복제 흔적, systemd-machine-id-setup으로 재생성 권장)" if dup_mid else f"{(mid or '')[:12]}…"))

    ntp = facts.get("ntp_synced")
    c.append(_c("time_sync", "OS", "시간 동기화", "pass" if ntp == "yes" else "warn",
                "NTP 동기화됨" if ntp == "yes" else "NTP 미동기화 — 지연·타임라인 해석이 틀어질 수 있음"))
    try:
        skew = float(facts.get("time_epoch", "nan")) - float(facts.get("_controller_epoch", "nan"))
        skew -= float(facts.get("_rtt", 0)) / 2
        c.append(_c("time_skew", "OS", "Controller 대비 시간 오차", "pass" if abs(skew) < 2 else "warn", f"{skew:+.2f}s"))
    except ValueError:
        pass

    mem = (facts.get("mem_kb") or 0) / 1024 / 1024
    c.append(_c("memory", "자원", "메모리", "block" if mem < 1 else ("warn" if mem < 2 else "pass"), f"{mem:.1f} GiB"))
    c.append(_c("cpu", "자원", "CPU", "pass" if (facts.get("cpus") or 0) >= 2 else "warn", f"{facts.get('cpus')} vCPU"))
    swap = (facts.get("swap_kb") or 0) / 1024 / 1024
    c.append(_c("swap", "자원", "스왑", "info", f"{swap:.1f} GiB"))
    disk = (facts.get("disk_varlib_avail_kb") or 0) / 1024 / 1024
    c.append(_c("disk", "자원", "/var/lib 여유 공간", "block" if disk < 2 else ("warn" if disk < 10 else "pass"), f"{disk:.1f} GiB 사용 가능"))

    pk = facts.get("db_packages") or []
    conflicting = [p for p in pk if p.startswith(("mysql-server", "mysql-client", "percona-", "mysql-common")) and not p.startswith("mysql-common")]
    mariadb_server = [p for p in pk if p.startswith("mariadb-server")]
    existing = bool(mariadb_server) or facts.get("datadir_nonempty") == "yes" or facts.get("service_mariadb") == "active" \
        or facts.get("service_mysql") == "active" or (facts.get("port3306_listen") or 0) > 0
    if managed_service:
        c.append(_c("existing_db", "기존 DB", "기존 MariaDB", "info", "DBOC가 관리 중인 서비스가 이미 등록됨"))
    elif existing:
        c.append(_c("existing_db", "기존 DB", "기존 MariaDB/MySQL", "block",
                    f"기존 DB 감지 (패키지: {' '.join(pk) or '-'}, datadir 비어있지 않음: {facts.get('datadir_nonempty')}, "
                    f"서비스: mariadb={facts.get('service_mariadb')}, 3306 LISTEN: {facts.get('port3306_listen')}) "
                    "→ 신규 배포 차단. '기존 DB 가져오기(Import)'를 사용하세요."))
    else:
        c.append(_c("existing_db", "기존 DB", "기존 MariaDB/MySQL", "pass", "설치된 DB 패키지·데이터 디렉터리·3306 리스너 없음"))
    if conflicting:
        c.append(_c("pkg_conflict", "패키지", "MySQL/Percona 패키지 충돌", "block", " ".join(conflicting)))
    c.append(_c("dpkg_lock", "패키지", "패키지 관리자 잠금", "pass" if facts.get("dpkg_lock") == "free" else "warn",
                "잠금 없음" if facts.get("dpkg_lock") == "free" else "다른 apt/dpkg 작업이 실행 중 — 설치 시 최대 10분 대기"))
    if facts.get("unattended_upgrades") == "1":
        c.append(_c("unattended", "패키지", "자동 업데이트", "info", "unattended-upgrades 활성 — 설치 중 잠금 경합 가능(대기 처리)"))
    if repo_http is not None:
        c.append(_c("repo", "패키지", "MariaDB 공식 저장소 접근", "pass" if repo_http == "200" else "block",
                    f"{adapter.SUPPORTED_SERIES[adapter.DEFAULT_SERIES]} → HTTP {repo_http}"))
    c.append(_c("ufw", "보안 정책", "ufw 방화벽", "info", f"{facts.get('ufw') or '알 수 없음'} — 활성 시 3306을 Controller IP에만 허용하는 규칙을 계획에 포함"))
    c.append(_c("apparmor", "보안 정책", "AppArmor", "info", f"{facts.get('apparmor')} — 기본 데이터 경로(/var/lib/mysql) 사용 시 영향 없음"))
    return c


def summarize(checks: list[dict]) -> dict:
    blocks = [x for x in checks if x["status"] == "block"]
    warns = [x for x in checks if x["status"] == "warn"]
    existing = any(x["id"] == "existing_db" and x["status"] == "block" for x in checks)
    return {
        "verdict": "block" if blocks else ("warn" if warns else "pass"),
        "blocks": len(blocks), "warnings": len(warns),
        "deploy_allowed": not blocks,
        "import_suggested": existing,
    }


def controller_identity() -> dict:
    import socket
    try:
        mid = Path("/etc/machine-id").read_text().strip()
    except OSError:
        mid = None
    return {"hostname": socket.gethostname(), "machine_id": mid}


async def gather_facts(ctx: JobContext) -> dict:
    ssh = await ctx.ssh()
    t0 = time.time()
    r = await ssh.run("bash -s", input=FACTS_SCRIPT, timeout=60, log_input=False)
    t1 = time.time()
    if not r.ok:
        raise StepFailed(f"사실 수집 스크립트 실패 (exit {r.exit_status})", r.stderr[-500:])
    facts = parse_facts(r.stdout)
    facts["_controller_epoch"] = str((t0 + t1) / 2)
    facts["_rtt"] = "0"
    return facts


# ---- Job definition ---------------------------------------------------------

async def _plan(ctx: JobContext) -> dict:
    if not ctx.host["hostkey_public"]:
        from .jobs import PlanBlocked
        raise PlanBlocked("호스트 키 지문을 먼저 확인(신뢰)해야 합니다.")
    return {"summary": "읽기 전용 점검: 원격 서버를 변경하지 않습니다.", "changes": []}


def _steps(ctx: JobContext) -> list[Step]:
    async def connect(ctx: JobContext):
        prev = ctx.host["state"]
        ctx.data["prev_state"] = prev
        if prev in ("registered", "ready", "blocked", "unreachable"):
            set_host_state(ctx.db, ctx.host["id"], "checking", f"Preflight 작업 #{ctx.job_id}")
        ssh = await ctx.ssh()
        r = await ssh.run("id -un && hostname")
        if not r.ok:
            raise StepFailed("SSH 명령 실행 실패")
        return "SSH 인증·호스트 키 검증 통과"

    async def facts(ctx: JobContext):
        ctx.data["facts"] = await gather_facts(ctx)
        f = ctx.data["facts"]
        return f"{f.get('os_pretty')} / {f.get('arch')} / {f.get('cpus')} vCPU / {round((f.get('mem_kb') or 0)/1048576,1)} GiB"

    async def repo(ctx: JobContext):
        f = ctx.data["facts"]
        support = adapter.OS_SUPPORT.get((f.get("os_id"), f.get("os_version")))
        codename = (support or {}).get("codename") or f.get("os_codename")
        url = f"{adapter.SUPPORTED_SERIES[adapter.DEFAULT_SERIES]}/dists/{codename}/Release"
        ssh = await ctx.ssh()
        from .ssh import q
        r = await ssh.run(f"curl -fsSL -o /dev/null -w '%{{http_code}}' --max-time 15 {q(url)} || true", timeout=30)
        ctx.data["repo_http"] = (r.stdout.strip() or "fail")[-3:]
        return f"HTTP {ctx.data['repo_http']}"

    async def evaluate_step(ctx: JobContext):
        f = ctx.data["facts"]
        others = [{"name": h["name"], "facts": jloads(h["facts_json"], {})}
                  for h in ctx.db.all("SELECT name, facts_json FROM hosts WHERE id<>?", (ctx.host["id"],))]
        managed = ctx.db.one("SELECT 1 AS x FROM services WHERE host_id=? AND kind='mariadb'", (ctx.host["id"],)) is not None
        checks = evaluate(f, others=others, controller=controller_identity(), repo_http=ctx.data.get("repo_http"),
                          managed_service=managed)
        summ = summarize(checks)
        for x in checks:
            ctx.log({"pass": "ok", "warn": "warn", "block": "error", "info": "info"}[x["status"]],
                    f"[{x['status'].upper():5}] {x['category']} · {x['title']}: {x['detail']}")
        result = {"checks": checks, "summary": summ, "at": time.time(), "job_id": ctx.job_id}
        public_facts = {k: v for k, v in f.items() if not k.startswith("_")}
        ctx.db.execute("UPDATE hosts SET facts_json=?, preflight_json=?, preflight_at=? WHERE id=?",
                       (jdumps(public_facts), jdumps(result), time.time(), ctx.host["id"]))
        ctx.result.update(summ)
        if not managed:
            if summ["blocks"]:
                reasons = "; ".join(x["title"] for x in checks if x["status"] == "block")
                set_host_state(ctx.db, ctx.host["id"], "blocked", f"Preflight 차단: {reasons}")
            else:
                set_host_state(ctx.db, ctx.host["id"], "ready", f"Preflight 통과 (경고 {summ['warnings']}건)")
        return f"판정 {summ['verdict']} — 차단 {summ['blocks']}, 경고 {summ['warnings']}"

    return [Step("connect", "SSH 연결·인증·호스트 키 검증", connect),
            Step("facts", "OS·자원·패키지·서비스 사실 수집", facts),
            Step("repo", "MariaDB 공식 저장소 도달성 (노드에서)", repo),
            Step("evaluate", "점검 판정 및 결과 기록", evaluate_step, verify=True)]


async def _on_failure(ctx: JobContext):
    from .ssh import SSHError  # noqa
    ctx.refresh_host()
    if ctx.host["state"] == "checking":
        set_host_state(ctx.db, ctx.host["id"], "unreachable" if ctx.result.get("stopped_at", {}).get("step") == "connect" else "registered",
                       f"Preflight 작업 #{ctx.job_id} 실패")


PREFLIGHT = JobDefinition(
    type="preflight", plan=_plan, steps=_steps,
    title=lambda ctx: f"Preflight: {ctx.host['name']}",
    risk="low", requires_approval=False, changes_remote=False, on_failure=_on_failure,
)
