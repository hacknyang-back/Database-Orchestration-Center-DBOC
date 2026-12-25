"""Deploy a Standalone MariaDB on a registered host (design §7.2).

Each step: check current state → change only if needed → verify. A retry of the same deployment
(same deployment_uuid) skips completed work. A node with MariaDB that DBOC did not install is
never touched: a marker file (/etc/dboc/deployment.json) proves which deployment owns it.
"""
from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import secrets as pysecrets
import time
import uuid

from ..db import jdumps, jloads
from ..inventory import set_host_state
from ..jobs import JobContext, JobDefinition, PlanBlocked, Step, StepFailed
from ..preflight import controller_identity, evaluate, gather_facts, summarize
from ..secrets import generate_password
from ..sqlexec import SQLError, query
from ..ssh import q
from ..topology import SUPPORT_TIERS, next_gtid_domain, next_server_id, valid_name
from . import adapter

MARKER = "/etc/dboc/deployment.json"


async def read_marker(ssh) -> dict | None:
    r = await ssh.run(f"cat {MARKER} 2>/dev/null || true", sudo=True, log=False)
    try:
        return json.loads(r.stdout) if r.stdout.strip() else None
    except ValueError:
        return None


async def local_sql(ctx: JobContext, sql: str, *, log_sql: bool = True) -> str:
    """Run SQL on the node through the local unix_socket root account (sudo mariadb), SQL via stdin. Only on the DB of this deploy: a socket= in the server's
    option files can lead to another one."""
    ssh = await ctx.ssh()
    if log_sql:
        ctx.log("cmd", "SQL (unix_socket, stdin):\n" + sql.strip())
    r = await ssh.run(f"{adapter.own_server(ctx.params['port'])}mariadb --batch --skip-column-names {adapter.OWN_SOCKET} $t {adapter.ONLY_SQL}",
                      sudo=True, input=adapter.own_id(ctx.params["server_id"]) + sql, log=False, timeout=60)
    if r.stdout.strip():
        ctx.log("out", r.stdout.rstrip())
    if not r.ok:
        raise StepFailed(*(adapter.socket_reason(r.stderr, ctx.params["port"]) or (f"로컬 SQL 실행 실패: {r.stderr.strip()[-400:]}",)))
    return r.stdout


def unfinished(svc: dict | None) -> None:
    """A retry only continues a deployment that did not finish: replaying a finished one would rewrite the role and configuration of a server in use."""
    status = (jloads(svc["desired_json"], {}) or {}).get("status") if svc else "deploying"
    if status not in ("deploying", "deploy-failed"):
        raise PlanBlocked("이미 끝난 구축은 다시 실행하지 않습니다 — 서버의 현재 역할과 설정을 되돌리게 됩니다.")


# ---- planning ----------------------------------------------------------------

async def _plan(ctx: JobContext) -> dict:
    p, host = ctx.params, ctx.host
    if not host["hostkey_public"]:
        raise PlanBlocked("호스트 키 지문을 먼저 확인(신뢰)해야 합니다.")
    if p.get("series", adapter.DEFAULT_SERIES) not in adapter.SUPPORTED_SERIES:
        raise PlanBlocked(f"지원하지 않는 MariaDB 시리즈: {p.get('series')}")
    p.setdefault("series", adapter.DEFAULT_SERIES)
    p.setdefault("port", 3306)
    p["port"] = int(p["port"])
    if not (1 <= p["port"] <= 65535):
        raise PlanBlocked("포트 범위 오류")
    name = p.get("cluster_name") or f"{host['name']}-standalone"
    if not valid_name(name):
        raise PlanBlocked("클러스터 이름은 영문/숫자/./- 만 사용할 수 있습니다.")
    p["cluster_name"] = name
    existing_cluster = ctx.db.one("SELECT * FROM clusters WHERE name=?", (name,))
    retry = bool(p.get("deployment_uuid"))
    if existing_cluster and jloads(existing_cluster["desired_json"], {}).get("deployment_uuid") != p.get("deployment_uuid"):
        raise PlanBlocked(f"이미 존재하는 클러스터 이름입니다: {name}")
    svc = ctx.db.one("SELECT * FROM services WHERE host_id=? AND kind='mariadb'", (host["id"],))
    if svc and not retry:
        raise PlanBlocked("이 호스트에는 이미 DBOC에 등록된 MariaDB 서비스가 있습니다.")
    unfinished(svc)

    # Live, read-only re-check right before planning (Preflight results may be stale).
    facts = await gather_facts(ctx)
    ssh = await ctx.ssh()
    marker = await read_marker(ssh)
    others = [{"name": h["name"], "facts": jloads(h["facts_json"], {})}
              for h in ctx.db.all("SELECT name, facts_json FROM hosts WHERE id<>?", (host["id"],))]
    checks = evaluate(facts, others=others, controller=controller_identity(), repo_http=None, managed_service=False)
    owned = marker is not None and marker.get("deployment_uuid") == p.get("deployment_uuid")
    blocks = [c for c in checks if c["status"] == "block" and not (c["id"] == "existing_db" and owned)]
    if marker and not owned:
        blocks.append({"title": "다른 DBOC 배포의 마커", "detail": f"{MARKER}: {marker}"})
    if blocks:
        raise PlanBlocked("Preflight 차단 항목이 있어 배포 계획을 만들 수 없습니다.",
                          [f"{b['title']}: {b['detail']}" for b in blocks])
    support = adapter.OS_SUPPORT.get((facts["os_id"], facts["os_version"]))
    codename = (support or {}).get("codename") or facts["os_codename"]

    if not retry:
        p["deployment_uuid"] = str(uuid.uuid4())
        p["server_id"] = next_server_id(ctx.db)
        p["gtid_domain_id"] = next_gtid_domain(ctx.db)
    p["bind_address"] = p.get("bind_address") or host["address"]
    p["datadir"] = adapter.DEFAULT_DATADIR
    p["codename"] = codename
    p["buffer_pool"] = adapter.buffer_pool_bytes(facts["mem_kb"])
    from ..config import settings
    p["controller_ip"] = settings.controller_ip
    cnf = adapter.render_dboc_cnf(bind_address=p["bind_address"], port=p["port"], server_id=p["server_id"],
                                  gtid_domain_id=p["gtid_domain_id"], report_host=host["name"],
                                  datadir=p["datadir"], buffer_pool=p["buffer_pool"], role=p.get("role", "standalone"))
    warn = [f"{c['title']}: {c['detail']}" for c in checks if c["status"] == "warn"]
    return {
        "summary": f"{host['name']}({host['address']})에 MariaDB {p['series']} LTS Standalone 신규 설치",
        "retry_of_deployment": owned,
        "target": {"host": host["name"], "address": host["address"], "os": facts.get("os_pretty")},
        "warnings": warn,
        "changes": [
            {"kind": "file", "path": adapter.REMOTE_KEYRING,
             "detail": f"MariaDB 서명 키 (fingerprint {adapter.SIGNING_KEY_FPR}, sha256 {adapter.keyring_sha256()[:16]}…)"},
            {"kind": "file", "path": adapter.REMOTE_SOURCES, "content": adapter.render_sources(p["series"], codename)},
            {"kind": "packages", "detail": "apt-get update && apt-get install " + " ".join(adapter.PACKAGES)},
            {"kind": "file", "path": adapter.DBOC_CNF, "content": cnf},
            {"kind": "systemd", "detail": "systemctl enable mariadb; 설정 반영을 위해 restart (신규 설치라 데이터 영향 없음)"},
            {"kind": "security", "detail": "익명 사용자 제거, 비어 있는 test DB 제거, 원격 root 계정 점검(보고)"},
            {"kind": "accounts", "detail": f"dboc_admin@'{p['controller_ip']}' (관리, ALL WITH GRANT OPTION), "
                                           f"dboc_monitor@'{p['controller_ip']}' (PROCESS, REPLICA MONITOR, BINLOG MONITOR, "
                                           "SHOW DATABASES, dboc_meta SELECT) — 비밀번호 자동 생성·암호화 저장"},
            {"kind": "firewall", "detail": f"ufw={facts.get('ufw') or '?'}; 활성인 경우에만 {p['controller_ip']} → {p['port']}/tcp 허용 규칙 추가"},
            {"kind": "schema", "detail": "dboc_meta 스키마 (하트비트·배포 검증 테이블)"},
            {"kind": "marker", "path": MARKER, "detail": "이 배포가 설치했음을 기록 (재시도 시 소유권 확인)"},
        ],
        "data_impact": "신규 설치 — 기존 데이터 없음 (Preflight에서 기존 DB 부재 확인)",
        "downtime": "해당 없음 (신규)",
        "identity": {"server_id": p["server_id"], "gtid_domain_id": p["gtid_domain_id"], "report_host": host["name"]},
    }


# ---- steps ---------------------------------------------------------------------

def _steps(ctx: JobContext) -> list[Step]:
    p = ctx.params

    async def register_model(ctx: JobContext):
        h = ctx.host
        desired = {"deployment_uuid": p["deployment_uuid"], "topology": "standalone", "series": p["series"],
                   "services": [{"host": h["name"], "kind": "mariadb", "port": p["port"]}]}
        with ctx.db.transaction() as db:
            c = db.one("SELECT id FROM clusters WHERE name=?", (p["cluster_name"],))
            if c:
                cid = c["id"]
            else:
                cid = db.insert("INSERT INTO clusters(name, topology, origin, mode, automation_level, support_tier, desired_json, created_at) "
                                "VALUES (?,?,?,?,?,?,?,?)", (p["cluster_name"], "standalone", "deployed", "managed", "L1",
                                                             SUPPORT_TIERS["standalone"], jdumps(desired), time.time()))
            s = db.one("SELECT id FROM services WHERE host_id=? AND kind='mariadb'", (h["id"],))
            sdesired = {"series": p["series"], "port": p["port"], "bind_address": p["bind_address"], "status": "deploying"}
            if s:
                sid = s["id"]
                db.execute("UPDATE services SET desired_json=? WHERE id=?", (jdumps(sdesired), sid))
            else:
                sid = db.insert("INSERT INTO services(cluster_id, host_id, kind, port, datadir, server_id, gtid_domain_id, mode, "
                                "monitor_user, monitor_secret_ref, admin_user, admin_secret_ref, desired_json, created_at) "
                                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (cid, h["id"], "mariadb", p["port"], p["datadir"], p["server_id"], p["gtid_domain_id"], "managed",
                                 "dboc_monitor", f"db:{p['deployment_uuid']}:dboc_monitor",
                                 "dboc_admin", f"db:{p['deployment_uuid']}:dboc_admin",
                                 jdumps(sdesired), time.time()))
            db.execute("UPDATE jobs SET cluster_id=? WHERE id=?", (cid, ctx.job_id))
        ctx.data.update(cluster_id=cid, service_id=sid)
        set_host_state(ctx.db, h["id"], "configuring", f"배포 작업 #{ctx.job_id}")
        return f"cluster #{cid}, service #{sid} (Desired 기록)"

    async def ownership(ctx: JobContext):
        ssh = await ctx.ssh()
        marker = await read_marker(ssh)
        if marker and marker.get("deployment_uuid") != p["deployment_uuid"]:
            raise StepFailed("다른 배포가 소유한 노드입니다", f"{MARKER} 내용: {marker}")
        r = await ssh.run("dpkg-query -W -f='${db:Status-Abbrev}' mariadb-server 2>/dev/null; echo; "
                          "[ -n \"$(ls -A /var/lib/mysql 2>/dev/null)\" ] && echo datadir=nonempty || echo datadir=empty", sudo=True)
        installed = r.stdout.startswith("ii")
        if not marker and (installed or "datadir=nonempty" in r.stdout):
            raise StepFailed("DBOC 마커 없이 MariaDB가 이미 존재합니다 — 기존 데이터 보호를 위해 중단",
                             "기존 DB는 '가져오기(Import)'로 등록하세요.")
        if marker:
            return "이 배포의 마커 확인 — 재시도 모드"
        content = jdumps({"deployment_uuid": p["deployment_uuid"], "cluster": p["cluster_name"],
                          "controller": p["controller_ip"], "job_id": ctx.job_id, "created_at": time.time()})
        await ssh.run("mkdir -p /etc/dboc && chmod 755 /etc/dboc", sudo=True)
        await ssh.write_file(MARKER, content + "\n", mode="0644")
        return "소유권 마커 기록"

    async def wait_apt(ctx: JobContext):
        ssh = await ctx.ssh()
        deadline = time.monotonic() + 600
        while True:
            r = await ssh.run("fuser /var/lib/dpkg/lock-frontend /var/lib/dpkg/lock /var/lib/apt/lists/lock >/dev/null 2>&1 "
                              "&& echo busy || echo free", sudo=True, log=False)
            if "free" in r.stdout:
                return "apt/dpkg 잠금 없음"
            if time.monotonic() > deadline:
                raise StepFailed("apt/dpkg 잠금이 10분 동안 풀리지 않았습니다", "자동 업데이트 등 다른 패키지 작업이 끝난 뒤 재시도하세요.")
            ctx.log("info", "다른 패키지 작업이 진행 중 — 15초 후 재확인")
            await asyncio.sleep(15)

    async def repo(ctx: JobContext):
        ssh = await ctx.ssh()
        changed = []
        key = adapter.keyring_bytes()
        want_key = hashlib.sha256(key).hexdigest()
        r = await ssh.run(f"sha256sum {adapter.REMOTE_KEYRING} 2>/dev/null | cut -d' ' -f1", log=False)
        if r.stdout.strip() != want_key:
            await ssh.run("install -d -m 0755 /etc/apt/keyrings", sudo=True)
            await ssh.write_file(adapter.REMOTE_KEYRING, key, mode="0644")
            changed.append("keyring")
        sources = adapter.render_sources(p["series"], p["codename"])
        r = await ssh.run(f"cat {adapter.REMOTE_SOURCES} 2>/dev/null || true", log=False)
        if r.stdout != sources:
            await ssh.write_file(adapter.REMOTE_SOURCES, sources, mode="0644")
            changed.append("sources")
        r = await ssh.run(f"sha256sum {adapter.REMOTE_KEYRING} | cut -d' ' -f1", log=False)
        if r.stdout.strip() != want_key:
            raise StepFailed("원격 서명 키 체크섬 불일치")
        return ("변경: " + ", ".join(changed)) if changed else "이미 구성됨 (변경 없음)"

    async def apt_update(ctx: JobContext):
        ssh = await ctx.ssh()
        r = await ssh.run("apt-get update -o DPkg::Lock::Timeout=600", sudo=True, timeout=900)
        if not r.ok:
            raise StepFailed("apt-get update 실패", r.stderr[-600:])
        if "NO_PUBKEY" in r.stderr or "is not signed" in r.stderr:
            raise StepFailed("저장소 서명 검증 실패", r.stderr[-600:])
        r = await ssh.run("apt-cache policy mariadb-server")
        cand = next((l.split(":", 1)[1].strip() for l in r.stdout.splitlines() if "Candidate:" in l), "")
        series = p["series"]
        if not cand.split(":")[-1].startswith(series + "."):
            raise StepFailed(f"설치 후보 버전이 {series}.x가 아닙니다: {cand}", "저장소 구성을 확인하세요.")
        ctx.data["candidate"] = cand
        return f"설치 후보 mariadb-server {cand}"

    async def install(ctx: JobContext):
        ssh = await ctx.ssh()
        r = await ssh.run("dpkg-query -W -f='${db:Status-Abbrev} ${Version}' mariadb-server mariadb-client mariadb-backup 2>/dev/null; true")
        lines_ok = r.stdout.count("ii ")
        if lines_ok == 3 and f":{p['series']}." in r.stdout:
            return "이미 설치됨 (변경 없음)"
        r = await ssh.run("env DEBIAN_FRONTEND=noninteractive apt-get install -y -o DPkg::Lock::Timeout=600 "
                          "-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold "
                          + " ".join(q(x) for x in adapter.PACKAGES), sudo=True, timeout=1800)
        if not r.ok:
            raise StepFailed("패키지 설치 실패", (r.stderr or r.stdout)[-1200:])
        r = await ssh.run("dpkg-query -W -f='${Package} ${db:Status-Abbrev} ${Version}\\n' mariadb-server mariadb-client mariadb-backup; mariadbd --version")
        if r.stdout.count(" ii ") < 3:
            raise StepFailed("설치 확인 실패: 패키지 상태가 ii가 아닙니다", r.stdout)
        return "설치 완료: " + r.stdout.strip().splitlines()[-1]

    async def configure(ctx: JobContext):
        ssh = await ctx.ssh()
        cnf = adapter.render_dboc_cnf(bind_address=p["bind_address"], port=p["port"], server_id=p["server_id"],
                                      gtid_domain_id=p["gtid_domain_id"], report_host=ctx.host["name"],
                                      datadir=p["datadir"], buffer_pool=p["buffer_pool"], role=p.get("role", "standalone"))
        r = await ssh.run(f"cat {adapter.DBOC_CNF} 2>/dev/null || true", sudo=True, log=False)
        current = r.stdout
        if current == cnf:
            ctx.data["config_changed"] = False
            return "설정 동일 (변경 없음)"
        if current:
            ts = time.strftime("%Y%m%d-%H%M%S")
            await ssh.run(f"install -d -m 0700 {adapter.DBOC_BACKUP_DIR} && cp -p {adapter.DBOC_CNF} "
                          f"{adapter.DBOC_BACKUP_DIR}/60-dboc.cnf.{ts}", sudo=True)
            diff = "".join(difflib.unified_diff(current.splitlines(True), cnf.splitlines(True), "before", "after"))
            ctx.log("info", "설정 diff:\n" + diff)
        r = await ssh.run("test -d /etc/mysql/mariadb.conf.d && echo ok", log=False)
        if "ok" not in r.stdout:
            raise StepFailed("/etc/mysql/mariadb.conf.d 디렉터리가 없습니다 (패키지 레이아웃 불일치)")
        await ssh.write_file(adapter.DBOC_CNF, cnf, mode="0644")
        r = await ssh.run("my_print_defaults --mysqld | grep -E '^--(bind[-_]address|server[-_]id|gtid[-_]domain[-_]id|log[-_]bin|port)='")
        ctx.data["config_changed"] = True
        return "60-dboc.cnf 적용 (유효 설정 확인)"

    async def service(ctx: JobContext):
        ssh = await ctx.ssh()
        await ssh.run("systemctl enable mariadb", sudo=True)
        r = await ssh.run("systemctl is-active mariadb", log=False)
        active = r.stdout.strip() == "active"
        if active and not ctx.data.get("config_changed"):
            try:
                live = await local_sql(ctx, "SELECT @@server_id, @@bind_address, @@port;", log_sql=False)
            except StepFailed:
                live = ""           # another DB answers, or none: this service is started again, and the next step says why it cannot go on
            want = f"{p['server_id']}\t{p['bind_address']}\t{p['port']}"
            if live.strip() == want:
                return "실행 중·설정 반영됨 (변경 없음)"
        r = await ssh.run("systemctl restart mariadb", sudo=True, timeout=300)
        if not r.ok:
            j = await ssh.run("journalctl -u mariadb -n 60 --no-pager", sudo=True)
            raise StepFailed("mariadb 재시작 실패", "journalctl 출력을 확인하세요:\n" + j.stdout[-2000:])
        for _ in range(30):
            r = await ssh.run("systemctl is-active mariadb", log=False)
            if r.stdout.strip() == "active":
                break
            await asyncio.sleep(1)
        else:
            raise StepFailed("mariadb가 active 상태가 되지 않았습니다")
        r = await ssh.run(f"ss -Htln 'sport = :{int(p['port'])}'")
        if p["bind_address"] not in r.stdout and "0.0.0.0" not in r.stdout and "*:" not in r.stdout:
            raise StepFailed(f"{p['bind_address']}:{p['port']} 에서 LISTEN하지 않습니다", r.stdout)
        await ssh.run("systemctl show mariadb -p MainPID -p ActiveEnterTimestamp -p NRestarts")
        return f"active, {p['bind_address']}:{p['port']} LISTEN"

    async def security(ctx: JobContext):
        out = await local_sql(ctx, "SELECT CONCAT(QUOTE(User),'@',QUOTE(Host)) FROM mysql.user WHERE User='';\n"
                                   "SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='test';\n"
                                   "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA='test';\n"
                                   "SELECT CONCAT(QUOTE(User),'@',QUOTE(Host)) FROM mysql.user WHERE User='root' "
                                   "AND Host NOT IN ('localhost','127.0.0.1','::1');")
        lines = out.strip().splitlines()
        anon = [l for l in lines if l.startswith("''@")]
        nums = [l for l in lines if l.isdigit()]
        remote_root = [l for l in lines if l.startswith("'root'@")]
        actions = []
        for a in anon:
            await local_sql(ctx, f"SET SESSION sql_log_bin=0; DROP USER IF EXISTS {a};")
            actions.append(f"익명 사용자 제거 {a}")
        if len(nums) >= 2 and nums[0] == "1":
            if nums[1] == "0":
                await local_sql(ctx, "SET SESSION sql_log_bin=0; DROP DATABASE IF EXISTS test;")
                actions.append("빈 test DB 제거")
            else:
                ctx.log("warn", "test DB에 테이블이 있어 보존합니다 (삭제하지 않음)")
        if remote_root:
            ctx.log("warn", f"원격 root 계정 발견(자동 삭제하지 않음): {remote_root}")
        await local_sql(ctx, "SELECT CONCAT(User,'@',Host,' plugin=',plugin) FROM mysql.user;")
        return "; ".join(actions) or "정리할 항목 없음 (원격 root 없음)"

    async def accounts(ctx: JobContext):
        ip = adapter.validate_ident_host(p["controller_ip"])
        refs = {"dboc_admin": f"db:{p['deployment_uuid']}:dboc_admin", "dboc_monitor": f"db:{p['deployment_uuid']}:dboc_monitor"}
        pw, pending = {}, {}
        rotate = bool(p.get("rotate_credentials"))
        for user, ref in refs.items():
            if rotate or not ctx.secrets.exists(ref):
                pw[user] = pending[ref] = generate_password()  # stored only after the node accepted it
            else:
                pw[user] = ctx.secrets.get(ref)
            ctx.redact(pw[user])
        ipq = adapter.sql_quote(ip)
        h = {u: adapter.sql_quote(adapter.native_password_hash(v)) for u, v in pw.items()}
        # Node-local Controller accounts: never written to the binlog (must not replicate), and only
        # the password hash is sent, so no plaintext lands on the node (stdin, logs, binlog).
        sql = (
            "SET SESSION sql_log_bin=0;\n"
            f"CREATE USER IF NOT EXISTS 'dboc_admin'@{ipq} IDENTIFIED BY PASSWORD {h['dboc_admin']};\n"
            f"ALTER USER 'dboc_admin'@{ipq} IDENTIFIED BY PASSWORD {h['dboc_admin']};\n"
            f"GRANT ALL PRIVILEGES ON *.* TO 'dboc_admin'@{ipq} WITH GRANT OPTION;\n"
            f"CREATE USER IF NOT EXISTS 'dboc_monitor'@{ipq} IDENTIFIED BY PASSWORD {h['dboc_monitor']};\n"
            f"ALTER USER 'dboc_monitor'@{ipq} IDENTIFIED BY PASSWORD {h['dboc_monitor']};\n"
            f"GRANT PROCESS, REPLICA MONITOR, BINLOG MONITOR, SHOW DATABASES ON *.* TO 'dboc_monitor'@{ipq};\n"
            f"GRANT SELECT ON dboc_meta.* TO 'dboc_monitor'@{ipq};\n"
        )
        # node-local on replicas: anything written to a replica's own binlog becomes an errant GTID
        await local_sql(ctx, ("SET SESSION sql_log_bin=0; " if p.get("role") == "replica" else "") + "CREATE DATABASE IF NOT EXISTS dboc_meta;")
        # Log the statements with passwords redacted (ctx.log redacts registered secrets).
        await local_sql(ctx, sql)
        for ref, value in pending.items():
            ctx.secrets.put(ref, "db_password", value)
        await local_sql(ctx, f"SHOW GRANTS FOR 'dboc_monitor'@{ipq};\nSHOW GRANTS FOR 'dboc_admin'@{ipq};")
        return (f"dboc_admin, dboc_monitor @ {ip} — " + ("비밀번호 교체·" if rotate else "") +
                ("신규 비밀번호 저장" if pending else "기존 비밀번호 유지") + " (binlog 미기록, 해시 전달)")

    async def firewall(ctx: JobContext):
        ssh = await ctx.ssh()
        r = await ssh.run("ufw status 2>/dev/null | head -1", sudo=True)
        if "active" not in r.stdout or "inactive" in r.stdout:
            return "ufw 비활성 — 변경 없음 (외부 방화벽 정책은 운영자 책임)"
        rule = f"ufw allow from {q(p['controller_ip'])} to any port {int(p['port'])} proto tcp comment dboc-controller"
        await ssh.run(rule, sudo=True)
        return f"ufw: {p['controller_ip']} → {p['port']}/tcp 허용"

    async def meta_schema(ctx: JobContext):
        admin_pw = ctx.secrets.get(f"db:{p['deployment_uuid']}:dboc_admin")
        stmts = [
            "CREATE DATABASE IF NOT EXISTS dboc_meta",
            "CREATE TABLE IF NOT EXISTS dboc_meta.heartbeat (source_server_id INT UNSIGNED NOT NULL PRIMARY KEY, "
            "source_host VARCHAR(255) NOT NULL, ts DATETIME(6) NOT NULL, seq BIGINT UNSIGNED NOT NULL) ENGINE=InnoDB",
            "CREATE TABLE IF NOT EXISTS dboc_meta.deploy_check (id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY, "
            "token CHAR(32) NOT NULL, job_id BIGINT NOT NULL, created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)) ENGINE=InnoDB",
        ]
        for s in stmts:
            ctx.log("cmd", f"SQL (TCP dboc_admin@{ctx.host['address']}:{p['port']}): {s}")
            try:
                await query(ctx.host["address"], p["port"], "dboc_admin", admin_pw, s, timeout=10)
            except SQLError as e:
                raise StepFailed(f"Controller→DB TCP SQL 실패: {e}",
                                 "bind_address, 계정 호스트 제한, 방화벽(3306)을 확인하세요.")
        return "dboc_meta.heartbeat, dboc_meta.deploy_check"

    async def verify(ctx: JobContext):
        host = ctx.host
        mon_pw = ctx.secrets.get(f"db:{p['deployment_uuid']}:dboc_monitor")
        adm_pw = ctx.secrets.get(f"db:{p['deployment_uuid']}:dboc_admin")
        sql = ("SELECT VERSION() AS version, @@server_id AS server_id, @@gtid_domain_id AS gtid_domain_id, "
               "@@log_bin AS log_bin, @@binlog_format AS binlog_format, @@bind_address AS bind_address, "
               "@@report_host AS report_host, @@datadir AS datadir, @@read_only AS read_only")
        ctx.log("cmd", f"SQL (TCP dboc_monitor): {sql}")
        r = await query(host["address"], p["port"], "dboc_monitor", mon_pw, sql)
        v = dict(zip(r.columns, r.rows[0]))
        ctx.log("out", jdumps(v))
        problems = []
        if int(v["server_id"]) != p["server_id"]:
            problems.append(f"server_id {v['server_id']} ≠ {p['server_id']}")
        if int(v["gtid_domain_id"]) != p["gtid_domain_id"]:
            problems.append("gtid_domain_id 불일치")
        if int(v["log_bin"]) != 1:
            problems.append("log_bin 꺼짐")
        if not str(v["version"]).startswith(p["series"] + "."):
            problems.append(f"버전 {v['version']}이 {p['series']}.x 아님")
        if problems:
            raise StepFailed("검증 실패: " + "; ".join(problems))
        token = pysecrets.token_hex(16)
        ctx.log("cmd", "SQL (TCP dboc_admin): INSERT INTO dboc_meta.deploy_check(token, job_id) VALUES (<token>, job_id); SELECT … WHERE token=<token>")
        await query(host["address"], p["port"], "dboc_admin", adm_pw,
                    "INSERT INTO dboc_meta.deploy_check(token, job_id) VALUES (%s, %s)", (token, ctx.job_id))
        rr = await query(host["address"], p["port"], "dboc_admin", adm_pw,
                         "SELECT id, token, created_at, @@hostname, @@gtid_binlog_pos FROM dboc_meta.deploy_check WHERE token=%s", (token,))
        if not rr.rows or rr.rows[0][1] != token:
            raise StepFailed("쓰기→읽기 검증 실패: 기록한 토큰을 다시 읽지 못했습니다")
        ctx.log("out", f"읽기 확인: id={rr.rows[0][0]} token={token} created_at={rr.rows[0][2]} gtid_binlog_pos={rr.rows[0][4]}")
        ctx.result["verification"] = {**v, "write_read_token": token, "gtid_binlog_pos": rr.rows[0][4]}
        return f"MariaDB {v['version']} — 원격 SQL 읽기/쓰기 검증 통과"

    async def finalize(ctx: JobContext):
        v = ctx.result.get("verification", {})
        sdesired = {"series": p["series"], "port": p["port"], "bind_address": p["bind_address"], "status": "deployed"}
        ctx.db.execute("UPDATE services SET version=?, desired_json=? WHERE id=?",
                       (v.get("version"), jdumps(sdesired), ctx.data["service_id"]))
        set_host_state(ctx.db, ctx.host["id"], "operational", f"배포 작업 #{ctx.job_id} 검증 통과")
        ctx.result.update(cluster_id=ctx.data["cluster_id"], service_id=ctx.data["service_id"])
        return "Observed 수집 대상 등록, 호스트 상태 '운영'"

    return [
        Step("model", "토폴로지 모델 등록 (Desired: Standalone)", register_model),
        Step("ownership", "노드 소유권 확인·마커 기록 (기존 DB 보호)", ownership),
        Step("apt_lock", "패키지 관리자 잠금 대기", wait_apt),
        Step("repo", "MariaDB 공식 저장소 구성 (서명 키 고정)", repo),
        Step("apt_update", "패키지 목록 갱신·설치 후보 버전 확인", apt_update),
        Step("install", f"MariaDB {p.get('series')} 패키지 설치", install),
        Step("configure", "DBOC drop-in 설정 (60-dboc.cnf)", configure),
        Step("service", "systemd 서비스 활성화·재시작", service),
        Step("security", "보안 초기화", security),
        Step("accounts", "DBOC 관리/모니터 계정", accounts),
        Step("firewall", "방화벽 규칙", firewall),
        Step("meta", "dboc_meta 스키마 (Controller→DB TCP 경로)", meta_schema),
        Step("verify", "원격 SQL 검증 (버전·식별자·쓰기/읽기)", verify, verify=True),
        Step("finalize", "운영 상태 전환", finalize, verify=True),
    ]


async def _on_failure(ctx: JobContext):
    if ctx.host:
        stop = ctx.result.get("stopped_at") or {}
        set_host_state(ctx.db, ctx.host["id"], "failed" if ctx.data.get("service_id") else ctx.host["state"],
                       f"배포 작업 #{ctx.job_id} 실패 — 정지 지점: {stop.get('title')}. 같은 배포로 재시도하면 완료된 단계는 건너뜁니다.")
    if ctx.data.get("service_id"):
        ctx.db.execute("UPDATE services SET desired_json=json_set(desired_json, '$.status', 'deploy-failed') WHERE id=?",
                       (ctx.data["service_id"],))


DEPLOY_STANDALONE = JobDefinition(
    type="deploy-standalone", plan=_plan, steps=_steps,
    title=lambda ctx: f"MariaDB {ctx.params.get('series', adapter.DEFAULT_SERIES)} Standalone 배포: {ctx.host['name']}",
    risk="medium", requires_approval=True, changes_remote=True, on_failure=_on_failure,
)
