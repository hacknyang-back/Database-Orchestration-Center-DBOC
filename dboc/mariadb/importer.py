"""Observational Import of an existing MariaDB (design §7.3).

Import never restarts, edits configuration or creates accounts. It reads, infers the topology with
evidence, and registers the result as an observe-only service (automation L0). To prove that
nothing changed, it snapshots the systemd main PID and checksums of /etc/mysql before and after.
"""
from __future__ import annotations

import re as _re
import time
import uuid

from ..db import jdumps
from ..inventory import set_host_state
from ..jobs import JobContext, JobDefinition, PlanBlocked, Step, StepFailed
from ..sqlexec import SQLError, query, query_kv
from ..topology import valid_name
from . import adapter

SNAPSHOT_SCRIPT = r"""
set +e
systemctl show mariadb -p ActiveState -p MainPID -p ActiveEnterTimestamp 2>/dev/null
echo "---cnf"
find /etc/mysql -type f -print0 2>/dev/null | sort -z | xargs -0 -r sha256sum
"""

WRITE_PRIVS = ("ALL PRIVILEGES", "INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER", "SUPER", "GRANT OPTION",
               "CREATE USER", "RELOAD", "SHUTDOWN", "READ_ONLY ADMIN", "REPLICATION SLAVE ADMIN")

_SECRET_OPT = _re.compile(r"pass|auth|secret|key|cert|token|credential", _re.I)  # option lines never shown


def _parse_snapshot(text: str) -> dict:
    head, _, cnf = text.partition("---cnf")
    st = dict(l.split("=", 1) for l in head.splitlines() if "=" in l)
    files = {}
    for line in cnf.strip().splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2:
            files[parts[1]] = parts[0]
    return {"systemd": st, "config_sha256": files}


def grant_write_privs(grants: list[str]) -> list[str]:
    found = []
    for g in grants:
        head = g.upper().split(" ON ")[0]
        for p in WRITE_PRIVS:
            if p in head and p not in found:
                found.append(p)
        if "WITH GRANT OPTION" in g.upper() and "GRANT OPTION" not in found:
            found.append("GRANT OPTION")
    return found


async def _plan(ctx: JobContext) -> dict:
    p, host = ctx.params, ctx.host
    if not host["hostkey_public"]:
        raise PlanBlocked("호스트 키 지문을 먼저 확인(신뢰)해야 합니다.")
    if ctx.db.one("SELECT 1 AS x FROM services WHERE host_id=? AND kind='mariadb'", (host["id"],)):
        raise PlanBlocked("이 호스트에는 이미 등록된 MariaDB 서비스가 있습니다.")
    if not p.get("db_user") or not p.get("secret_db_password"):
        raise PlanBlocked("관찰용 DB 계정과 비밀번호가 필요합니다.")
    p["port"] = int(p.get("port") or 3306)
    p["cluster_name"] = p.get("cluster_name") or f"{host['name']}-imported"
    if not valid_name(p["cluster_name"]):
        raise PlanBlocked("클러스터 이름 형식 오류")
    if ctx.db.one("SELECT 1 AS x FROM clusters WHERE name=?", (p["cluster_name"],)):
        raise PlanBlocked("이미 존재하는 클러스터 이름입니다.")
    p["import_uuid"] = str(uuid.uuid4())
    return {"summary": f"{host['name']}의 기존 MariaDB를 관찰 전용으로 가져오기",
            "changes": [], "data_impact": "없음 — 읽기 전용(재시작·설정 변경·계정 생성 없음)",
            "reads": ["systemd 상태·설정 파일 체크섬(전후 비교)", "SQL: 변수·상태·복제 채널·Galera·스키마 통계·계정",
                      "SSH: 데이터 디렉터리 크기, 설정 파일 위치, 백업 도구"]}


def _steps(ctx: JobContext) -> list[Step]:
    p = ctx.params

    def creds():
        return ctx.host["address"], p["port"], p["db_user"], p["secret_db_password"]

    async def snapshot_before(ctx: JobContext):
        ssh = await ctx.ssh()
        r = await ssh.run("bash -s", input=SNAPSHOT_SCRIPT, sudo=True)
        ctx.data["before"] = _parse_snapshot(r.stdout)
        st = ctx.data["before"]["systemd"]
        return f"mariadb {st.get('ActiveState')} PID={st.get('MainPID')}, 설정 파일 {len(ctx.data['before']['config_sha256'])}개"

    async def sql_access(ctx: JobContext):
        h, port, user, pw = creds()
        try:
            r = await query(h, port, user, pw, "SHOW GRANTS FOR CURRENT_USER()")
        except SQLError as e:
            raise StepFailed(f"관찰 계정으로 접속 실패: {e}", "계정의 호스트 제한(Controller IP), bind_address, 방화벽을 확인하세요.")
        grants = [row[0] for row in r.rows]
        for g in grants:
            ctx.log("out", g)
        wp = grant_write_privs(grants)
        ctx.data["grants"] = grants
        if wp:
            ctx.log("warn", f"이 계정은 변경 권한을 가지고 있습니다({', '.join(wp)}). DBOC는 관찰 모드에서 쓰기 SQL을 실행하지 않지만, "
                            "관찰 전용에는 읽기 권한 계정을 권장합니다.")
        ctx.result["account_write_privileges"] = wp
        return f"{user} 접속 OK" + (" (주의: 변경 권한 보유)" if wp else " (읽기 계열 권한)")

    async def discover(ctx: JobContext):
        h, port, user, pw = creds()
        obs: dict = {"unmeasured": {}}
        obs["variables"] = await query_kv(h, port, user, pw, adapter.variables_sql())
        obs["status"] = await query_kv(h, port, user, pw, adapter.status_sql())
        try:
            r = await query(h, port, user, pw, "SHOW ALL REPLICAS STATUS")
            obs["replica_channels"] = [dict(zip(r.columns, row)) for row in r.rows]
        except SQLError as e:
            obs["unmeasured"]["replica_channels"] = str(e)
        try:
            r = await query(h, port, user, pw, "SHOW REPLICA HOSTS")
            obs["replica_hosts"] = [dict(zip(r.columns, row)) for row in r.rows]
        except SQLError as e:
            obs["unmeasured"]["replica_hosts"] = str(e)
        r = await query(h, port, user, pw, "SHOW GLOBAL STATUS LIKE 'wsrep%'")
        obs["wsrep_status"] = {row[0]: row[1] for row in r.rows}
        r = await query(h, port, user, pw,
                        "SELECT ENGINE, COUNT(*), SUM(DATA_LENGTH+INDEX_LENGTH) FROM information_schema.TABLES "
                        "WHERE TABLE_TYPE='BASE TABLE' AND TABLE_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys') "
                        "GROUP BY ENGINE")
        obs["engines"] = [{"engine": row[0], "tables": row[1], "bytes": row[2]} for row in r.rows]
        r = await query(h, port, user, pw,
                        # STATISTICS, not TABLE_CONSTRAINTS: verified on 11.8 that a SELECT-only account sees
                        # no TABLE_CONSTRAINTS rows (every table looked PK-less) while STATISTICS is visible.
                        "SELECT t.TABLE_SCHEMA, t.TABLE_NAME, t.ENGINE FROM information_schema.TABLES t "
                        "WHERE t.TABLE_TYPE='BASE TABLE' AND "
                        "t.TABLE_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys') AND NOT EXISTS ("
                        "SELECT 1 FROM information_schema.STATISTICS s WHERE s.TABLE_SCHEMA=t.TABLE_SCHEMA "
                        "AND s.TABLE_NAME=t.TABLE_NAME AND s.INDEX_NAME='PRIMARY')", max_rows=200)
        obs["tables_without_pk"] = [f"{row[0]}.{row[1]} ({row[2]})" for row in r.rows]
        r = await query(h, port, user, pw, "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA")
        obs["schemas"] = [row[0] for row in r.rows]
        try:
            r = await query(h, port, user, pw, "SELECT User, Host, plugin FROM mysql.user ORDER BY User, Host")
            obs["users"] = [{"user": row[0], "host": row[1], "plugin": row[2]} for row in r.rows]
        except SQLError as e:
            obs["unmeasured"]["users"] = f"권한 부족: {e}"
        obs["visibility_note"] = ("information_schema 통계는 관찰 계정이 권한을 가진 객체만 포함합니다."
                                  if "SELECT" not in " ".join(ctx.data.get("grants", [])).upper().split(" ON *.*")[0] else None)
        ctx.data["obs"] = obs
        v = obs["variables"]
        return (f"MariaDB {v.get('version')} server_id={v.get('server_id')} log_bin={v.get('log_bin')} "
                f"read_only={v.get('read_only')} 복제 채널 {len(obs.get('replica_channels') or [])}개")

    async def os_side(ctx: JobContext):
        ssh = await ctx.ssh()
        v = ctx.data["obs"]["variables"]
        datadir = v.get("datadir") or adapter.DEFAULT_DATADIR
        from ..ssh import q
        r = await ssh.run(f"du -sb {q(datadir)} 2>/dev/null | cut -f1; df -Pk {q(datadir)} | awk 'NR==2{{print $2, $4}}'", sudo=True)
        lines = r.stdout.split("\n")
        os_obs = {}
        try:
            os_obs["datadir_bytes"] = int(lines[0])
            tot, avail = lines[1].split()
            os_obs["datadir_fs_total_kb"], os_obs["datadir_fs_avail_kb"] = int(tot), int(avail)
        except (ValueError, IndexError):
            ctx.data["obs"]["unmeasured"]["datadir_size"] = r.stderr.strip() or "파싱 실패"
        r = await ssh.run("dpkg-query -W -f='${Package} ${Version}\\n' 'mariadb-*' 'galera-*' 2>/dev/null | awk 'NF==2 && $2!=\"\"'; "
                          "echo ---; my_print_defaults --mysqld 2>/dev/null; echo ---; "
                          "for t in mariadb-backup mariadb-dump mariabackup; do command -v $t; done; true", log=False)  # defaults may hold credentials
        pkg, _, rest = r.stdout.partition("---")
        defaults, _, tools = rest.partition("---")
        os_obs["packages"] = [l for l in pkg.strip().splitlines() if l]
        os_obs["effective_defaults"] = [l for l in defaults.strip().splitlines() if l and not _SECRET_OPT.search(l)]
        os_obs["backup_tools"] = [l for l in tools.strip().splitlines() if l]
        os_obs["config_files"] = list(ctx.data["before"]["config_sha256"].keys())
        ctx.data["obs"]["os"] = os_obs
        return f"datadir {datadir} {round(os_obs.get('datadir_bytes', 0)/1048576,1)} MiB, 백업 도구 {', '.join(os_obs['backup_tools']) or '없음'}"

    async def infer(ctx: JobContext):
        obs = ctx.data["obs"]
        v = obs["variables"]
        evidence, warnings = [], []
        channels = obs.get("replica_channels") or []
        if channels:
            role = "replica"
            for ch in channels:
                evidence.append(f"Replica of {ch.get('Master_Host')}:{ch.get('Master_Port')} "
                                f"(channel '{ch.get('Connection_name')}', IO={ch.get('Slave_IO_Running')}, SQL={ch.get('Slave_SQL_Running')})")
            topology = "replication"
        elif v.get("wsrep_on") == "ON":
            # wsrep_* status variables exist whenever galera-4 is installed (wsrep_cluster_status=Disconnected
            # with wsrep_on=OFF on a plain standalone, verified on DB-01) — only wsrep_on=ON means Galera.
            role, topology = "galera-member", "galera"
            evidence.append(f"wsrep_cluster_status={obs['wsrep_status'].get('wsrep_cluster_status')}, "
                            f"size={obs['wsrep_status'].get('wsrep_cluster_size')}")
        else:
            role, topology = "standalone", "standalone"
            evidence.append("SHOW ALL REPLICAS STATUS 결과 없음 (복제 채널 0개)")
            evidence.append(f"wsrep_on={v.get('wsrep_on')} (galera 상태 변수: {obs['wsrep_status'].get('wsrep_cluster_status') or '없음'})")
        if obs.get("replica_hosts"):
            evidence.append(f"하위 Replica 보고 {len(obs['replica_hosts'])}개 (report_host 설정 시에만 신뢰)")
            if topology == "standalone":
                role, topology = "primary", "replication"
        if "unmeasured" in obs and "replica_channels" in obs["unmeasured"]:
            warnings.append("복제 채널 조회 권한 없음 → 복제 관계 미확인 (REPLICA MONITOR 권한 필요)")
        if v.get("log_bin") != "ON":
            warnings.append("binlog 비활성 — 복제 원천·PITR 불가")
        non_innodb = [e for e in obs["engines"] if e["engine"] not in ("InnoDB", None)]
        if non_innodb:
            warnings.append(f"InnoDB가 아닌 테이블: {non_innodb}")
        if obs["tables_without_pk"]:
            warnings.append(f"PK 없는 테이블 {len(obs['tables_without_pk'])}개 (Galera·복제 성능 위험)")
        ver = v.get("version", "")
        if ver.startswith("10.6") or ver.startswith("10.5") or ver.startswith("10.4"):
            warnings.append(f"EOL 버전 {ver} — 관찰만 지원")
        ctx.data["inferred"] = {"role": role, "topology": topology, "evidence": evidence, "warnings": warnings}
        for e in evidence:
            ctx.log("info", "근거: " + e)
        for w in warnings:
            ctx.log("warn", w)
        return f"추정 역할: {role} / 토폴로지: {topology}"

    async def snapshot_after(ctx: JobContext):
        ssh = await ctx.ssh()
        r = await ssh.run("bash -s", input=SNAPSHOT_SCRIPT, sudo=True)
        after = _parse_snapshot(r.stdout)
        b = ctx.data["before"]
        same_pid = after["systemd"].get("MainPID") == b["systemd"].get("MainPID")
        same_start = after["systemd"].get("ActiveEnterTimestamp") == b["systemd"].get("ActiveEnterTimestamp")
        same_cnf = after["config_sha256"] == b["config_sha256"]
        ctx.result["no_change_proof"] = {"main_pid_unchanged": same_pid, "start_time_unchanged": same_start,
                                         "config_checksums_unchanged": same_cnf,
                                         "main_pid": after["systemd"].get("MainPID"),
                                         "config_files": len(after["config_sha256"])}
        if not (same_pid and same_start and same_cnf):
            raise StepFailed("가져오기 전후 상태가 다릅니다 (외부 변경 또는 재시작 발생) — 등록을 중단합니다",
                             jdumps(ctx.result["no_change_proof"]))
        return "MainPID·기동 시각·설정 파일 체크섬 모두 동일 → 원격 변경 없음"

    async def register(ctx: JobContext):
        obs, inf = ctx.data["obs"], ctx.data["inferred"]
        v = obs["variables"]
        ref = f"db:import:{p['import_uuid']}:{p['db_user']}"
        ctx.secrets.put(ref, "db_password", p["secret_db_password"])
        observed = {"role": inf["role"], "evidence": inf["evidence"], "warnings": inf["warnings"], "discovery": obs,
                    "discovered_at": time.time()}
        with ctx.db.transaction() as db:
            cid = db.insert("INSERT INTO clusters(name, topology, origin, mode, automation_level, support_tier, desired_json, "
                            "observed_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                            (p["cluster_name"], inf["topology"], "imported", "observe", "L0",
                             "Tier 3 (관찰 전용 — 관리 모드 전환 전)", jdumps({"adopted_from_observed": True, "import_uuid": p["import_uuid"]}),
                             jdumps(observed), time.time()))
            sid = db.insert("INSERT INTO services(cluster_id, host_id, kind, port, version, datadir, server_id, gtid_domain_id, mode, "
                            "monitor_user, monitor_secret_ref, desired_json, observed_json, observed_at, created_at) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (cid, ctx.host["id"], "mariadb", p["port"], v.get("version"), v.get("datadir"),
                             int(v["server_id"]) if v.get("server_id") else None,
                             int(v["gtid_domain_id"]) if v.get("gtid_domain_id") else None, "observe",
                             p["db_user"], ref, jdumps({"status": "imported"}), jdumps(observed), time.time(), time.time()))
            db.execute("UPDATE jobs SET cluster_id=? WHERE id=?", (cid, ctx.job_id))
        set_host_state(ctx.db, ctx.host["id"], "operational", f"관찰 전용 Import (작업 #{ctx.job_id})")
        ctx.result.update(cluster_id=cid, service_id=sid, role=inf["role"], topology=inf["topology"],
                          version=v.get("version"), evidence=inf["evidence"], warnings=inf["warnings"])
        return f"cluster #{cid} (observe, L0), service #{sid}"

    return [Step("before", "사전 스냅샷 (systemd PID·설정 체크섬)", snapshot_before),
            Step("access", "관찰 계정 SQL 접속·권한 확인", sql_access),
            Step("discover", "SQL 탐지 (변수·상태·복제·Galera·스키마·계정)", discover),
            Step("os", "OS 측 탐지 (데이터 크기·패키지·유효 설정·백업 도구)", os_side),
            Step("infer", "토폴로지 추정과 근거", infer),
            Step("after", "사후 스냅샷 비교 — 변경 없음 증명", snapshot_after, verify=True),
            Step("register", "관찰 전용으로 등록 (Observed → Desired 채택)", register, verify=True)]


IMPORT_OBSERVE = JobDefinition(
    type="import-observe", plan=_plan, steps=_steps,
    title=lambda ctx: f"기존 MariaDB 가져오기(관찰 전용): {ctx.host['name']}",
    risk="low", requires_approval=False, changes_remote=False,
)
