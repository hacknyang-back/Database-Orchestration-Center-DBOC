"""Logical backup, restore verification and restore (design §7.9).

Backup
- Source: a healthy replica by default. Its SQL thread is paused for the duration, so the node is frozen
  at one GTID: every per-database dump is consistent with the others and CHECKSUM TABLE / row counts in
  the manifest describe exactly the dumped data. The replica catches up afterwards (lag grows meanwhile).
  With no replica the primary is used (--single-transaction per database; the manifest says checksums
  are not exact then).
- Files go to the Controller (var/backups/<id>/, 0700/0600) — off the node — with sha256 per file.

Verification ("복원 가능 여부")
- On a chosen node, a throwaway mariadbd (--no-defaults, --skip-networking, own socket, own datadir under
  /var/lib/dboc-verify/) is initialised, the dump is loaded, and every table's CHECKSUM/row count is
  compared with the manifest. The scratch instance and directory are removed afterwards (it never had
  any other data). The production instance is not touched.
- verify_status: 'verified' only when contents were compared. A copy of the primary has no checksums (writes went on):
  'loaded' says that it loads and that no table is missing, not that the rows are the right ones.

Restore
- Logical restore of selected databases into the current primary, binlogged, so replicas apply the
  same statements (no reseed). Before anything changes, a 'pre-restore' backup of the same databases is
  taken automatically; app writes are paused (read_only) during the load. Overwrites the tables in the
  backup — high risk, explicit approval.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import time
from pathlib import Path

from ..config import settings
from ..db import jdumps, jloads
from ..jobs import JobContext, JobDefinition, PlanBlocked, Step, StepFailed
from ..ssh import q
from . import adapter, dumpfile
from .replication import _end_pending, _ended, _reopen_action, admin, cluster_row, consistency, host_row, members, node_status, primary_of, set_writable, tables_of, whole_dump, wait_gtid

SYSTEM_DBS = ("mysql", "information_schema", "performance_schema", "sys")
VERIFY_ROOT = "/var/lib/dboc-verify"


def backup_root() -> Path:
    d = settings.data_dir / "backups"
    d.mkdir(mode=0o700, exist_ok=True)
    return d


def whole(v: dict) -> bool:
    """The result of a verification that compared every table."""
    return bool(v.get("checksum_compared")) and not v.get("not_compared")


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


async def _table_facts(ctx: JobContext, m: dict, dbs: list[str]) -> dict:
    """{db.table: {checksum, rows}} for base tables of the given databases on node m."""
    if not dbs:
        return {}
    names = ",".join("%s" for _ in dbs)
    r = await admin(ctx, m, (f"SELECT TABLE_SCHEMA, TABLE_NAME FROM information_schema.TABLES WHERE TABLE_TYPE='BASE TABLE' "
                             f"AND TABLE_SCHEMA IN ({names}) ORDER BY 1,2", tuple(dbs)), log=False)
    tabs = [(s, t) for s, t in r[0].rows]
    if not tabs:
        return {}
    cs = {}
    for i in range(0, len(tabs), 50):       # one answer has a last moment
        idents = ", ".join(adapter.qualified(s, t) for s, t in tabs[i:i + 50])
        cs.update((row[0], row[1]) for row in (await admin(ctx, m, f"CHECKSUM TABLE {idents}", log=False))[0].rows)
    out = {}
    for s, t in tabs:
        n = (await admin(ctx, m, f"SELECT COUNT(*) FROM {adapter.qualified(s, t)}", log=False))[0].rows[0][0]
        out[f"{s}.{t}"] = {"checksum": cs.get(f"{s}.{t}"), "rows": int(n)}
    return out


async def take_backup(ctx: JobContext, cluster_id: int, source: dict, dbs: list[str] | None, purpose: str) -> int:
    """Shared by the backup job and the restore job's safety backup. Returns backups.id."""
    cl = cluster_row(ctx.db, cluster_id)
    ms = members(ctx.db, cluster_id)
    prim = primary_of(ctx.db, cl, ms)
    st = await node_status(ctx, source)
    r = await admin(ctx, source, "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA ORDER BY 1", log=False)
    existing = [x[0] for x in r[0].rows if x[0] not in SYSTEM_DBS]
    if dbs is None:
        dbs = existing
    missing = [d for d in dbs if d not in existing]
    if missing:
        raise StepFailed(f"원천에 없는 DB: {missing}")
    unsafe = [d for d in dbs if not adapter.SAFE_DB_RE.match(d)]
    if unsafe:
        raise StepFailed(f"백업할 수 없는 DB 이름(영문/숫자/_/$ 외 문자): {unsafe}")
    bid = ctx.db.insert("INSERT INTO backups(cluster_id, service_id, source_host, kind, purpose, status, created_at, job_id) "
                        "VALUES (?,?,?,?,?,?,?,?)", (cluster_id, source["id"], source["host_name"], "logical", purpose, "running",
                                                     time.time(), ctx.job_id))
    out = backup_root() / f"b{bid:05d}"
    out.mkdir(mode=0o700)
    try:
        return await _copy(ctx, cl, prim, source, st, dbs, purpose, bid, out)
    except BaseException:           # a partial copy is worthless and may be what filled the disk
        shutil.rmtree(out, ignore_errors=True)
        raise


async def _copy(ctx: JobContext, cl: dict, prim: dict | None, source: dict, st: dict, dbs: list[str], purpose: str, bid: int, out: Path) -> int:
    is_replica = bool(st["channels"])
    frozen = False
    try:
        if is_replica:
            frozen = True                   # before the statement: without a reply it may still have been applied
            ctx.data["frozen_service"] = source["id"]
            await admin(ctx, source, "STOP SLAVE SQL_THREAD")
            await _settle(ctx, source)
            gtid = (await admin(ctx, source, "SELECT @@gtid_slave_pos", log=False))[0].rows[0][0]
            consistent = True
        else:
            gtid = (await admin(ctx, source, "SELECT @@gtid_binlog_pos", log=False))[0].rows[0][0]
            consistent = False
        src_label = "Galera 구성원" if cl["topology"] == "galera" else "Primary"
        ctx.log("info", f"백업 기준 GTID {gtid} ({'Replica SQL 스레드 정지 — 모든 DB가 같은 시점' if consistent else src_label + ' 실행 중 — DB별 시점이 다를 수 있음'})")
        facts = await _table_facts(ctx, source, dbs) if consistent else {}
        files, names = {}, []
        async with await ctx.engine.ssh.connect(host_row(ctx.db, source["host_id"]), log=ctx.log) as c:
            for d in dbs:
                cmd = (f"set -o pipefail; {dumpfile.NOW}{adapter.own_server(source['port'], 'mariadb-dump')}mariadb-dump {adapter.OWN_SOCKET} $t {dumpfile.SPEAK} --single-transaction --routines --events --triggers --hex-blob "
                       f"--default-character-set=utf8mb4 --databases {q(d)} | gzip -c")
                f = (out / f"{adapter.safe_db_name(d)}.sql.gz").resolve()
                if f.parent != out.resolve():
                    raise StepFailed(f"잘못된 파일 경로: {f}")
                listed = await tables_of(ctx, source, [d])
                res = await c.download(f"bash -c {q(cmd)}", f, sudo=True)
                if res["exit"] != 0:
                    raise StepFailed(*(adapter.socket_reason(res["stderr"], source["port"]) or dumpfile.stopped(res["stderr"]) or (f"{d} 덤프 실패", res["stderr"][-600:])))
                if await asyncio.to_thread(_sha256, f) != res["sha256"]:
                    raise StepFailed(f"{d}: 전송 후 sha256 불일치")
                names += await whole_dump(ctx, source, [d], listed, f)
                files[f.name] = {"database": d, "size": res["size"], "sha256": res["sha256"]}
    finally:
        if frozen:
            await admin(ctx, source, "START SLAVE SQL_THREAD")
            ctx.data.pop("frozen_service", None)
            ctx.log("info", f"{source['host_name']}: SQL 스레드 재개")
    manifest = {"id": bid, "kind": "logical", "purpose": purpose, "cluster": cl["name"], "source": source["host_name"],
                "source_role": "replica" if is_replica else ("galera" if cl["topology"] == "galera" else "primary"), "primary_at_backup": prim["host_name"] if prim else None,
                "gtid": gtid, "consistent_point": consistent, "version": st["version"], "databases": dbs, "files": files,
                "tables": facts, "table_names": names, "created": time.time(),
                "tool": "mariadb-dump --single-transaction --routines --events --triggers --hex-blob (DB별 파일, gzip)",
                "location": f"Controller {out}", "note": "Controller 디스크 1곳 — Controller 장애에 함께 잃을 수 있음 (외부 보관은 확장 지점)"}
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1))
    (out / "manifest.json").chmod(0o600)
    size = sum(v["size"] for v in files.values())
    ctx.db.execute("UPDATE backups SET status='ok', finished_at=?, path=?, size=?, gtid=?, manifest_json=? WHERE id=?",
                   (time.time(), str(out), size, gtid, jdumps(manifest), bid))
    return bid


async def _settle(ctx: JobContext, m: dict) -> None:
    """After STOP SLAVE SQL_THREAD the applier finishes its current group; wait until it reports stopped."""
    for _ in range(20):
        st = await node_status(ctx, m)
        if st["sql"] == "No":
            return
        await asyncio.sleep(0.2)
    raise StepFailed(f"{m['host_name']}: SQL 스레드가 멈추지 않았습니다")


def _pick_source(ctx: JobContext, cluster_id: int, wanted: int | None) -> dict:
    cl = cluster_row(ctx.db, cluster_id)
    ms = members(ctx.db, cluster_id)
    prim = primary_of(ctx.db, cl, ms)
    if wanted:
        m = next((x for x in ms if x["id"] == wanted), None)
        if not m:
            raise PlanBlocked("백업 원천이 클러스터 구성원이 아닙니다")
        return m
    reps = [m for m in ms if prim and m["id"] != prim["id"] and m["desired"].get("role") == "replica"
            and (m["observed"] or {}).get("sql_ok")]
    return reps[-1] if reps else prim


async def _live_replicas(ctx: JobContext, cluster_id: int) -> tuple[list[dict], dict[str, str]]:
    """The replicas that follow the primary right now, and for each other one why it does not: {service id: text}."""
    good, away = [], {}
    for m in members(ctx.db, cluster_id):
        if m["desired"].get("role") != "replica":
            continue
        try:
            st = await node_status(ctx, m)
        except StepFailed:
            away[str(m["id"])] = f"{m['host_name']}(응답 없음)"
            continue
        if st["channels"] and st["io"] == st["sql"] == "Yes":
            good.append(m)
        else:
            away[str(m["id"])] = f"{m['host_name']}(IO={st['io']} SQL={st['sql']})"
    return good, away


def _stay_stopped(away: dict[str, str]) -> str:
    return f"복제가 멈춘 Replica {', '.join(away.values())}는 복원 뒤에도 멈춘 채입니다 — 복제를 재개하면 복원 내용이 적용됩니다"


def _check_room(db, cluster_id: int) -> None:
    """The next copy will be about as large as the last one; a full Controller disk also stops DBOC's own records."""
    last = db.one("SELECT size FROM backups WHERE cluster_id=? AND status='ok' AND size IS NOT NULL ORDER BY id DESC LIMIT 1", (cluster_id,))
    free = shutil.disk_usage(backup_root()).free
    need = int(last["size"] * 1.2) + (256 << 20) if last else 0
    if free < need:
        raise PlanBlocked(f"Controller 저장 공간이 모자랍니다: 남은 공간 {free >> 20} MiB < 필요 추정 {need >> 20} MiB (지난 백업 크기 + 여유)",
                          ["오래된 백업을 정리하거나 보관 개수를 줄인 뒤 다시 실행하세요."])


# ---- backup job -------------------------------------------------------------------------------

async def _backup_plan(ctx: JobContext) -> dict:
    p = ctx.params
    cl = cluster_row(ctx.db, int(p.get("cluster_id") or 0))
    if cl["mode"] != "managed":
        raise PlanBlocked("DBOC가 관리하는 클러스터만 백업합니다 (관찰 전용 클러스터는 계정 권한이 없음)")
    src = _pick_source(ctx, cl["id"], p.get("source_service_id"))
    if not src:
        raise PlanBlocked("백업 원천을 정할 수 없습니다")
    st = await node_status(ctx, src)
    if st["channels"] and (st["io"] != "Yes" or st["sql"] != "Yes"):
        raise PlanBlocked(f"원천 Replica {src['host_name']}의 복제가 정상이 아닙니다 (IO={st['io']} SQL={st['sql']}) — 오래된 데이터를 백업하게 됩니다")
    if p.get("databases") is not None:
        r = await admin(ctx, src, "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA", log=False)
        existing = {x[0] for x in r[0].rows} - set(SYSTEM_DBS)
        bad = [d for d in p["databases"] if d not in existing or not adapter.SAFE_DB_RE.match(str(d))]
        if bad or not p["databases"]:
            raise PlanBlocked("백업할 수 없는 DB가 지정되었습니다", [f"{d!r}: 원천에 없거나 허용되지 않는 이름" for d in bad] or ["빈 목록"])
    _check_room(ctx.db, cl["id"])
    p.update(source_service_id=src["id"], host_id=src["host_id"], cluster_name=cl["name"])
    ctx.host = host_row(ctx.db, src["host_id"])
    return {"summary": f"{cl['name']}: {src['host_name']}에서 논리 백업 → Controller 저장",
            "source": {"host": src["host_name"], "role": "replica" if st["channels"] else "primary",
                       "gtid": st["gtid_slave_pos"] if st["channels"] else st["gtid_binlog_pos"]},
            "method": "Replica면 SQL 스레드를 잠시 멈춰 한 GTID 시점에 고정 → 테이블 CHECKSUM·행 수 기록 → DB별 mariadb-dump → "
                      "SQL 스레드 재개. Primary면 DB별 --single-transaction (DB 간 시점 차이 가능, 체크섬 미기록). "
                      "덤프에 테이블이나 행이 빠져 있으면 백업으로 남기지 않고 이름을 알려 줍니다. "
                      "시스템 버전 테이블은 지금의 행만 담고 지난 행(history)은 담지 않습니다.",
            "impact": "Primary 영향 없음. 원천 Replica는 백업 동안 적용이 멈춰 지연이 늘었다가 따라잡습니다.",
            "storage": f"Controller {backup_root()} (노드 밖 보관, 0700)"}


def _backup_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params

    async def run(ctx: JobContext):
        src = next(m for m in members(ctx.db, int(p["cluster_id"])) if m["id"] == p["source_service_id"])
        bid = await take_backup(ctx, int(p["cluster_id"]), src, p.get("databases"), "scheduled" if p.get("policy_id") else "manual")
        if p.get("policy_id"):
            ctx.db.execute("UPDATE backups SET policy_id=? WHERE id=?", (int(p["policy_id"]), bid))
        ctx.result["backup_id"] = bid
        b = ctx.db.one("SELECT * FROM backups WHERE id=?", (bid,))
        return f"백업 #{bid}: GTID {b['gtid']}, {b['size']} bytes, {b['path']}"

    async def check(ctx: JobContext):
        b = ctx.db.one("SELECT * FROM backups WHERE id=?", (ctx.result["backup_id"],))
        man = jloads(b["manifest_json"], {})
        for name, f in man["files"].items():
            if await asyncio.to_thread(_sha256, Path(b["path"]) / name) != f["sha256"]:
                raise StepFailed(f"{name}: 저장 파일 sha256 불일치")
        return f"파일 {len(man['files'])}개 sha256 확인, 테이블 {len(man['tables'])}개 체크섬 기록 — 복원 검증 전 상태: '미검증'"

    async def retention(ctx: JobContext):
        return prune_policy(ctx.db, int(p["policy_id"]), log=ctx.log)

    steps = [Step("backup", "백업 (시점 고정·덤프·Controller 전송)", run), Step("check", "저장 파일 무결성 확인", check, verify=True)]
    if p.get("policy_id"):
        steps.append(Step("retention", "보관 정책 적용 (이 정책이 만든 오래된 백업만 정리)", retention, verify=True))
    return steps


def prune_policy(db, policy_id: int, log=None) -> str:
    """Delete Controller files of backups beyond the policy's `keep` — only backups this policy created, never
    manual or pre-restore ones, always keeping the newest verified one. The catalog row stays (pruned_at)."""
    from ..proxysql.adapter import prune_candidates
    pol = db.one("SELECT * FROM backup_policies WHERE id=?", (policy_id,))
    if not pol:
        return "정책 없음 — 정리하지 않음"
    rows = db.all("SELECT id, status, created_at, verify_status, pruned_at, path, size FROM backups WHERE policy_id=? AND cluster_id=? AND purpose='scheduled'",
                  (policy_id, pol["cluster_id"]))
    ids = prune_candidates(rows, pol["keep"])
    root = backup_root().resolve()
    freed, done = 0, []
    for r in rows:
        if r["id"] not in ids:
            continue
        path = Path(r["path"] or "").resolve()
        if not r["path"] or path.parent != root or not path.name.startswith("b"):
            if log:
                log("warn", f"백업 #{r['id']}: 경로 {r['path']}가 백업 저장소 밖이라 건드리지 않음")
            continue
        if path.exists():
            shutil.rmtree(path)
        freed += int(r["size"] or 0)
        db.execute("UPDATE backups SET pruned_at=? WHERE id=?", (time.time(), r["id"]))
        done.append(r["id"])
        db.insert("INSERT INTO events(ts, source, severity, scope, title, detail) VALUES (?,?,?,?,?,?)",
                  (time.time(), "backup", "info", f"cluster:{pol['cluster_id']}", f"보관 정책으로 백업 #{r['id']} 파일 삭제",
                   f"정책 #{policy_id} keep={pol['keep']}, {r['size']} bytes"))
    kept = [r["id"] for r in rows if r["status"] == "ok" and not r["pruned_at"] and r["id"] not in done]
    return f"보관 {pol['keep']}개 정책: 유지 {kept}" + (f", 삭제 {done} ({freed} bytes)" if done else ", 삭제 없음")


async def _backup_failure(ctx: JobContext):
    sid = ctx.data.get("frozen_service")
    if sid:
        try:
            m = next(x for x in members(ctx.db, int(ctx.params["cluster_id"])) if x["id"] == sid)
            await admin(ctx, m, "START SLAVE SQL_THREAD")
        except Exception as e:
            ctx.log("error", f"SQL 스레드 재개 실패: {e} — 직접 확인하세요")
    ctx.db.execute("UPDATE backups SET status='failed', finished_at=? WHERE job_id=? AND status='running'", (time.time(), ctx.job_id))


def _copy_interrupted(db, job: dict, started: set[str]):
    """The Controller stopped while a copy was being made: drop the partial files. A replica source still has its SQL thread stopped."""
    b = db.one("SELECT b.id, h.name, s.desired_json FROM backups b JOIN services s ON s.id=b.service_id JOIN hosts h ON h.id=s.host_id "
               "WHERE b.job_id=? AND b.status='running'", (job["id"],))
    if not b:
        return None
    shutil.rmtree(backup_root() / f"b{b['id']:05d}", ignore_errors=True)
    if (jloads(b["desired_json"], {}) or {}).get("role") != "replica":
        return None
    return (f"사본을 만드는 중에 멈췄습니다 — {b['name']}의 복제 적용(SQL 스레드)이 멈춘 채일 수 있습니다. 반쪽 사본은 지웠습니다.",
            f"클러스터 화면의 '복제 적용 일시 중지·재개'에서 {b['name']}의 적용 재개를 실행하세요.")


BACKUP = JobDefinition(
    type="backup", plan=_backup_plan, steps=_backup_steps,
    title=lambda ctx: f"논리 백업: {ctx.params.get('cluster_name')} ({ctx.host['name'] if ctx.host else ''})",
    risk="low", requires_approval=False, changes_remote=True, on_failure=_backup_failure, on_interrupted=_copy_interrupted,
)


# ---- verify job: restore into a throwaway instance --------------------------------------------

async def _verify_plan(ctx: JobContext) -> dict:
    p = ctx.params
    b = ctx.db.one("SELECT * FROM backups WHERE id=?", (int(p.get("backup_id") or 0),))
    if not b or b["status"] != "ok":
        raise PlanBlocked("완료된 백업만 검증할 수 있습니다")
    man = jloads(b["manifest_json"], {})
    if not p.get("host_id"):
        ms = members(ctx.db, b["cluster_id"]) if b["cluster_id"] else []
        cl = cluster_row(ctx.db, b["cluster_id"]) if b["cluster_id"] else None
        prim = primary_of(ctx.db, cl, ms) if cl else None
        reps = [m for m in ms if prim and m["id"] != prim["id"]]
        if not reps and not prim:
            raise PlanBlocked("검증할 노드를 지정하세요")
        usable = [m for m in reps if m["desired"].get("role") != "fenced" and m["host_state"] not in ("fenced", "unreachable")]
        p["host_id"] = (usable + [prim] if prim else reps)[0]["host_id"]
    ctx.host = host_row(ctx.db, int(p["host_id"]))
    ssh = await ctx.ssh()
    r = await ssh.run(f"df -Pk /var/lib | awk 'NR==2{{print $4}}'; command -v mariadb-install-db mariadbd", log=False)
    lines = r.stdout.split()
    free_kb = int(lines[0]) if lines and lines[0].isdigit() else 0
    need_kb = (b["size"] or 0) * 8 // 1024 + 400 * 1024
    if free_kb < need_kb:
        raise PlanBlocked(f"검증 노드 여유 공간 부족: {free_kb // 1024} MiB < 필요 추정 {need_kb // 1024} MiB")
    if "mariadbd" not in r.stdout:
        raise PlanBlocked("검증 노드에 MariaDB 서버 바이너리가 없습니다")
    p["backup_label"] = f"#{b['id']}"
    return {"summary": f"백업 #{b['id']} 복원 검증 — {ctx.host['name']}의 격리 인스턴스",
            "backup": {"gtid": b["gtid"], "files": list(man.get("files", {})), "tables": len(man.get("tables", {})),
                       "consistent_point": man.get("consistent_point")},
            "method": f"{VERIFY_ROOT}/b<id>-<시각>/ 에 임시 datadir 생성(mariadb-install-db) → mariadbd --no-defaults --skip-networking "
                      "(전용 소켓, 포트 없음, binlog 없음) 기동 → 덤프 적재 → 테이블 목록·CHECKSUM·행 수를 매니페스트와 비교 → 종료·임시 디렉터리 삭제",
            "impact": "운영 인스턴스·데이터·설정 변경 없음. 검증 동안 노드의 CPU/메모리/디스크를 일시 사용.",
            "free_mib": free_kb // 1024}


def _verify_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params

    def b_():
        return ctx.db.one("SELECT * FROM backups WHERE id=?", (int(p["backup_id"]),))

    async def prepare(ctx: JobContext):
        ssh = await ctx.ssh()
        d = f"{VERIFY_ROOT}/b{int(p['backup_id'])}-{time.strftime('%Y%m%d%H%M%S')}"
        ctx.data["dir"] = d
        r = await ssh.run(f"install -d -m 0711 {VERIFY_ROOT} && install -d -o mysql -g mysql -m 0700 {q(d)} {q(d + '/data')} {q(d + '/files')} && "
                          f"mariadb-install-db --no-defaults --user=mysql --datadir={q(d + '/data')} --auth-root-authentication-method=socket "
                          f"--skip-test-db >/dev/null && ls {q(d + '/data')} | head -5", sudo=True, timeout=300)
        if not r.ok:
            raise StepFailed("임시 datadir 초기화 실패", r.stderr[-800:])
        return f"{d} 초기화 (운영 datadir와 분리)"

    async def start(ctx: JobContext):
        ssh = await ctx.ssh()
        d = ctx.data["dir"]
        cmd = (f"nohup mariadbd --no-defaults --user=mysql --datadir={q(d + '/data')} --socket={q(d + '/s.sock')} --skip-networking --secure-file-priv={q(d + '/files')} "
               f"--skip-log-bin --server-id=4294967000 --pid-file={q(d + '/p.pid')} --log-error={q(d + '/err.log')} "
               "--innodb-buffer-pool-size=128M --skip-slave-start >/dev/null 2>&1 &")
        await ssh.run(cmd, sudo=True)
        for _ in range(60):
            r = await ssh.run(f"mariadb --no-defaults {adapter.OWN_SOCKET} --skip-ssl --socket={q(d + '/s.sock')} -uroot -BNe 'SELECT VERSION()'", sudo=True, log=False)
            if r.ok:
                ctx.data["started"] = True
                return f"임시 mariadbd 기동 ({r.stdout.strip()}, 소켓 {d}/s.sock, 네트워크 없음)"
            await asyncio.sleep(1)
        e = await ssh.run(f"tail -20 {q(d + '/err.log')}", sudo=True)
        raise StepFailed("임시 mariadbd가 기동하지 않았습니다", e.stdout)

    async def load(ctx: JobContext):
        ssh = await ctx.ssh()
        d, b = ctx.data["dir"], b_()
        man = jloads(b["manifest_json"], {})
        for name, f in man["files"].items():
            local = Path(b["path"]) / name
            if await asyncio.to_thread(_sha256, local) != f["sha256"]:
                raise StepFailed(f"{name}: Controller 보관 파일 sha256 불일치 (손상)")
            load = f"set -o pipefail; gunzip -c | mariadb --no-defaults {adapter.OWN_SOCKET} --skip-ssl --socket={q(d + '/s.sock')} -uroot --batch {adapter.ONLY_SQL}"
            r = await ssh.upload(f"bash -c {q(load)}", local, sudo=True)
            if not r.ok:
                raise StepFailed(f"{name} 적재 실패", r.stderr[-800:])
        return f"파일 {len(man['files'])}개 적재 (sha256 확인 후)"

    async def compare(ctx: JobContext):
        ssh = await ctx.ssh()
        d, b = ctx.data["dir"], b_()
        man = jloads(b["manifest_json"], {})
        names = ",".join(adapter.sql_quote(adapter.safe_db_name(x)) for x in man["databases"])
        facts = man.get("tables") or {}

        async def ask(sql: str, what: str) -> list[list[str]]:
            r = await ssh.run(f"mariadb --no-defaults {adapter.OWN_SOCKET} --skip-ssl --socket={q(d + '/s.sock')} -uroot -BNe {q(sql)}", sudo=True, log=False)
            if not r.ok:                    # no answer is not an empty answer
                raise StepFailed(f"격리 인스턴스에서 {what}을 읽지 못했습니다 — 비교하지 못했으므로 검증된 것이 아닙니다", r.stderr[-600:])
            return [line.split("\t") for line in r.stdout.splitlines()]
        # hexadecimal: a name may hold a space, a dot or a backslash. As sets: the server sorts by its collation
        listed = await ask(f"SELECT HEX(TABLE_SCHEMA), HEX(TABLE_NAME), TABLE_TYPE FROM information_schema.TABLES WHERE TABLE_TYPE IN ('BASE TABLE','SYSTEM VERSIONED') AND TABLE_SCHEMA IN ({names})", "테이블 목록")
        got = {tuple(bytes.fromhex(x).decode() for x in row[:2]): row[2] for row in listed}
        base = sorted(k for k, kind in got.items() if kind == "BASE TABLE")
        have = {f"{x}.{t}" for x, t in base}
        problems, compared, mism = [], 0, []
        if man.get("consistent_point") and have != set(facts):
            problems.append(f"테이블 목록 불일치: 누락 {sorted(set(facts) - have)}, 추가 {sorted(have - set(facts))}")
        elif lost := sorted(set(man.get("table_names") or []) - {f"{x}.{t}" for x, t in got}):       # tables made after the listing may be there as well
            problems.append(f"테이블 목록 불일치: 누락 {lost}")
        todo = [k for k in base if ".".join(k) in facts]
        for i in range(0, len(todo), 50):
            part = todo[i:i + 50]
            sums = await ask("CHECKSUM TABLE " + ", ".join(adapter.qualified(*k) for k in part), "체크섬")
            rows = await ask("; ".join("SELECT COUNT(*) FROM " + adapter.qualified(*k) for k in part), "행 수")
            if not len(sums) == len(rows) == len(part):
                raise StepFailed(f"격리 인스턴스의 답이 물은 테이블 수와 다릅니다 ({len(part)}개를 물어 체크섬 {len(sums)}개, 행 수 {len(rows)}개)")
            for k, c, n in zip(part, sums, rows):         # in the order asked
                exp = facts[".".join(k)]
                compared += 1
                if str(exp["checksum"]) != c[-1] or str(exp["rows"]) != n[0]:
                    mism.append(f"{'.'.join(k)}: checksum {c[-1]} vs {exp['checksum']}, rows {n[0]} vs {exp['rows']}")
        if mism:
            problems.append("내용 불일치: " + "; ".join(mism))
        apart = sorted(f"{x}.{t}" for (x, t), kind in got.items() if kind != "BASE TABLE")         # the dump holds their rows, but nothing was recorded to compare them with
        ctx.result["verify"] = {"tables_restored": len(got), **({"checksum_compared": compared} if compared else {}), **({"not_compared": apart[:50]} if apart else {}), "problems": problems}
        if problems:
            raise StepFailed("; ".join(problems))
        if compared and apart:
            return (f"{compared}개 테이블은 테이블 목록·CHECKSUM·행 수 모두 일치. 시스템 버전 테이블 {len(apart)}개는 적재만 확인, 내용은 비교하지 못함: {', '.join(apart[:20])}{' 외' if len(apart) > 20 else ''}")
        if compared:
            return f"{compared}개 테이블 — 테이블 목록·CHECKSUM·행 수 모두 일치"
        return f"{len(got)}개 테이블 — 적재만 확인, 내용은 비교하지 못함 " + ("(백업에 테이블이 없음)" if not got else f"(시스템 버전 테이블만 있음: {', '.join(apart[:20])})" if man.get("consistent_point") else "(원천이 쓰기를 받고 있던 서버라 체크섬 기준 없음)")

    async def record(ctx: JobContext):
        v = ctx.result.get("verify", {})
        ctx.db.execute("UPDATE backups SET verify_status=?, verified_at=?, verify_detail=?, verify_job_id=? WHERE id=?",
                       ("verified" if whole(v) else "loaded", time.time(), jdumps({"host": ctx.host["name"], **v}), ctx.job_id, int(p["backup_id"])))
        return "카탈로그: 검증됨" if whole(v) else "카탈로그: 적재만 확인 (내용을 비교하지 못한 테이블이 있음)"

    return [Step("prepare", "격리 datadir 초기화", prepare), Step("start", "임시 인스턴스 기동", start),
            Step("load", "백업 적재", load), Step("compare", "매니페스트와 비교", compare, verify=True),
            Step("record", "카탈로그 기록", record, verify=True), Step("cleanup", "임시 인스턴스 종료·삭제", _cleanup, verify=True)]


async def _cleanup(ctx: JobContext):
    d = ctx.data.get("dir")
    if not d or not d.startswith(VERIFY_ROOT + "/b") or ".." in d:
        return "정리할 임시 디렉터리 없음"
    ssh = await ctx.ssh()
    if ctx.data.get("started"):
        await ssh.run(f"mariadb-admin --no-defaults {adapter.OWN_SOCKET} --skip-ssl --socket={q(d + '/s.sock')} -uroot shutdown || "
                      f"{adapter.AS_MYSQL} sh -c 'kill \"$(cat \"$1\")\"' sh {q(d + '/p.pid')} 2>/dev/null; sleep 1", sudo=True, timeout=60)
    # the scratch directory was created by this job and only ever held the restored copy
    await ssh.run(f"rm -rf --one-file-system {q(d)}", sudo=True)
    r = await ssh.run(f"test -e {q(d)} && echo left || echo removed", sudo=True, log=False)
    return f"{d} {'남음(확인 필요)' if 'left' in r.stdout else '삭제'} — 운영 인스턴스는 변경 없음"


async def _verify_failure(ctx: JobContext):
    try:
        ctx.log("info", "정리: " + await _cleanup(ctx))
    except Exception as e:
        ctx.log("error", f"임시 인스턴스 정리 실패: {e}")
    if ctx.params.get("backup_id"):
        ctx.db.execute("UPDATE backups SET verify_status='failed', verified_at=?, verify_detail=?, verify_job_id=? WHERE id=?",
                       (time.time(), jdumps(ctx.result.get("verify") or {"error": (ctx.result.get("stopped_at") or {}).get("title")}),
                        ctx.job_id, int(ctx.params["backup_id"])))


BACKUP_VERIFY = JobDefinition(
    type="backup-verify", plan=_verify_plan, steps=_verify_steps,
    title=lambda ctx: f"백업 복원 검증: {ctx.params.get('backup_label')} → {ctx.host['name'] if ctx.host else ''}",
    risk="low", requires_approval=False, changes_remote=True, on_failure=_verify_failure,
)


# ---- restore job ------------------------------------------------------------------------------

def _unfit(b: dict | None) -> str | None:
    if not b or b["status"] != "ok":
        return "완료된 백업만 복원할 수 있습니다"
    if b["pruned_at"]:
        return f"백업 #{b['id']}의 파일은 보관 정책으로 정리되었습니다"
    if b["verify_status"] not in ("verified", "loaded"):
        return "복원 검증이 끝난 백업만 복원합니다 — 먼저 '복원 검증'을 실행하세요"
    return None


async def _restore_plan(ctx: JobContext) -> dict:
    p = ctx.params
    b = ctx.db.one("SELECT * FROM backups WHERE id=?", (int(p.get("backup_id") or 0),))
    if why := _unfit(b):
        raise PlanBlocked(why)
    man = jloads(b["manifest_json"], {})
    dbs = p.get("databases") or [d for d in man["databases"] if d != "dboc_meta"]
    bad = [d for d in dbs if d not in man["databases"] or not adapter.SAFE_DB_RE.match(d)]
    if bad or not dbs:
        raise PlanBlocked(f"백업에 없는 DB: {bad}" if bad else "복원할 DB를 선택하세요")
    if "dboc_meta" in dbs:
        raise PlanBlocked("dboc_meta(DBOC 하트비트·검증 테이블)는 복원 대상에서 제외합니다")
    cl = cluster_row(ctx.db, b["cluster_id"])
    ms = members(ctx.db, cl["id"])
    if cl["topology"] == "galera":
        raise PlanBlocked("Galera 클러스터에는 복원하지 않습니다 — 한 구성원의 쓰기를 멈춰도 다른 구성원이 쓰기를 받아, 적재하는 동안의 쓰기와 섞입니다.",
                          ["DBOC에는 Galera 복원 기능이 없습니다. 필요한 행은 백업 파일을 별도 서버에 직접 적재해 확인하세요 (DBOC 밖의 작업)."])
    prim = primary_of(ctx.db, cl, ms)
    pst = await node_status(ctx, prim)
    if str(pst["read_only"]) not in ("0", "OFF"):
        raise PlanBlocked(f"Primary {prim['host_name']}가 read_only — 복원 대상이 될 수 없습니다")
    _, away = await _live_replicas(ctx, cl["id"])
    _check_room(ctx.db, cl["id"])         # the pre-restore copy needs room too
    current = await _table_facts(ctx, prim, dbs)
    p.update(databases=dbs, host_id=prim["host_id"], cluster_id=cl["id"], primary_service_id=prim["id"], backup_label=f"#{b['id']}")
    ctx.host = host_row(ctx.db, prim["host_id"])
    affected = {t: {"now_rows": v["rows"], "backup_rows": man["tables"].get(t, {}).get("rows")} for t, v in current.items()}
    return {
        "summary": f"{cl['name']}: 백업 #{b['id']}(GTID {b['gtid']})의 {', '.join(dbs)}를 Primary {prim['host_name']}에 복원",
        "warning": "백업에 들어 있는 테이블은 백업 시점 내용으로 덮어씁니다 (DROP TABLE IF EXISTS → CREATE → INSERT). "
                   "백업 이후 그 테이블에 쓰인 데이터는 사라집니다. 복제로 모든 Replica에도 같은 변경이 적용됩니다.",
        "safety": "실행 직전에 같은 DB의 현재 상태를 'pre-restore' 백업으로 자동 보관합니다 (되돌릴 수 있는 지점). "
                  "사본을 만드는 동안 들어온 쓰기는 사본에 없습니다 — 그 사이 앱의 쓰기를 멈춰 두면 빠지는 쓰기가 없습니다.",
        "notes": ([f"백업 #{b['id']}은 '적재만 확인'한 백업입니다: 빠진 테이블 없이 적재되는 것은 봤지만 내용이 원본과 같은지는 확인하지 못했습니다 (쓰기를 받고 있던 서버에서 만든 사본)."]
                  if b["verify_status"] == "loaded" else []) + ([_stay_stopped(away)] if away else []),
        "tables": affected,
        "changes": [{"kind": "backup", "detail": "pre-restore 백업 (Primary를 따라잡은 Replica 원천, 시점 고정 — 없으면 Primary)"},
                    {"kind": "freeze", "detail": f"{prim['host_name']}: read_only=ON (애플리케이션 쓰기 일시 중지)"},
                    {"kind": "restore", "detail": f"{', '.join(dbs)}: 덤프 적재 (binlog 기록 → Replica 자동 반영)"},
                    {"kind": "verify", "detail": "Primary 테이블 CHECKSUM·행 수 = 매니페스트, 모든 Replica 체크섬 일치"},
                    {"kind": "unfreeze", "detail": "read_only=OFF"}],
        "downtime": "복원 동안 쓰기 중지 (read_only).",
    }


def _restore_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params

    def prim():
        return next(m for m in members(ctx.db, int(p["cluster_id"])) if m["id"] == p["primary_service_id"])

    async def closed() -> bool:
        return str((await node_status(ctx, prim()))["read_only"]) not in ("0", "OFF")

    async def still_closed():
        if not await closed():              # it restarted by itself: applications write again, and the dump would replace that
            raise StepFailed(f"{prim()['host_name']}의 쓰기 중지가 풀렸습니다 — 새로 들어온 쓰기를 덮어쓰지 않도록 멈춥니다",
                             "서버가 스스로 다시 시작했는지 확인하세요.")

    async def safety(ctx: JobContext):
        b = ctx.db.one("SELECT * FROM backups WHERE id=?", (int(p["backup_id"]),))
        if why := _unfit(b):                # verified again, or pruned, since the plan: found out before the writes stop
            raise StepFailed(f"계획한 뒤에 백업이 바뀌었습니다: {why}")
        man = jloads(b["manifest_json"], {})
        for d in p["databases"]:
            f = Path(b["path"]) / f"{d}.sql.gz"
            if not f.exists() or await asyncio.to_thread(_sha256, f) != man["files"][f.name]["sha256"]:
                raise StepFailed(f"{f.name}: 보관 파일이 없거나 손상되었습니다 (sha256 불일치)")
        if await closed():                  # not closed by this job: its end must not open it
            raise StepFailed(f"Primary {prim()['host_name']}가 이미 read_only입니다 — 이유를 확인한 뒤 다시 계획하세요")
        # before the copy and before the writes stop: the load would refuse to go on
        r = await (await ctx.ssh()).run(adapter.own_server(prim()["port"]) + "true", sudo=True, log=False)
        if why := adapter.socket_reason(r.stderr, prim()["port"]):
            raise StepFailed(*why)
        good, away = await _live_replicas(ctx, int(p["cluster_id"]))
        ctx.data["away"] = away
        src, pos = prim(), (await node_status(ctx, prim()))["gtid_binlog_pos"]
        for m in reversed(good):            # the way back must hold what the primary has now, not what a late replica had
            if await wait_gtid(ctx, m, pos, 30):
                src = m
                break
        bid = await take_backup(ctx, int(p["cluster_id"]), src, list(p["databases"]), "pre-restore")
        ctx.result["pre_restore_backup_id"] = bid
        if away:
            ctx.log("warn", _stay_stopped(away))
        return f"pre-restore 백업 #{bid} ({src['host_name']})"

    async def freeze(ctx: JobContext):
        ctx.data["frozen"] = True       # before the statement: without a reply it may still have been applied
        await admin(ctx, prim(), "SET GLOBAL read_only=ON")
        return f"{prim()['host_name']} read_only=ON"

    async def load(ctx: JobContext):
        b = ctx.db.one("SELECT * FROM backups WHERE id=?", (int(p["backup_id"]),))
        man = jloads(b["manifest_json"], {})
        ssh = await ctx.ssh()
        load = f"set -o pipefail; {adapter.own_server(prim()['port'], loading=True)}gunzip -c | mariadb --batch {adapter.OWN_SOCKET} $t {adapter.ONLY_SQL}"
        for d in p["databases"]:
            name = f"{d}.sql.gz"
            local = Path(b["path"]) / name
            if await asyncio.to_thread(_sha256, local) != man["files"][name]["sha256"]:
                raise StepFailed(f"{name}: 보관 파일 손상 (sha256 불일치)")
            await still_closed()
            before, ctx.data["phase"] = ctx.data.get("phase"), "load"
            r = await ssh.upload(f"bash -c {q(load)}", local, sudo=True)
            if why := adapter.socket_reason(r.stderr, prim()["port"]):
                ctx.data["phase"] = before          # it stopped before the file: nothing of this one was loaded
                raise StepFailed(*why)
            if not r.ok:
                raise StepFailed(f"{d} 적재 실패", r.stderr[-800:])
        await still_closed()
        pos = (await admin(ctx, prim(), "SELECT @@gtid_binlog_pos", log=False))[0].rows[0][0]
        ctx.data["pos"] = pos
        return f"{', '.join(p['databases'])} 적재 — Primary GTID {pos}"

    async def verify(ctx: JobContext):
        b = ctx.db.one("SELECT * FROM backups WHERE id=?", (int(p["backup_id"]),))
        man = jloads(b["manifest_json"], {})
        now = await _table_facts(ctx, prim(), list(p["databases"]))
        should = {t: v for t, v in man["tables"].items() if t.split(".", 1)[0] in p["databases"]}
        if lost := sorted((set(should) or {t for t in man.get("table_names") or [] if t.split(".", 1)[0] in p["databases"]}) - set(now)):
            r = await admin(ctx, prim(), "SELECT TABLE_SCHEMA, TABLE_NAME FROM information_schema.TABLES WHERE TABLE_TYPE='SYSTEM VERSIONED'", log=False)
            lost = [t for t in lost if t not in {f"{x}.{y}" for x, y in r[0].rows}]
            if lost:
                raise StepFailed(f"백업에 있는 테이블이 Primary에 없습니다: {lost}")
        mism = [t for t, v in now.items() if t in should and (v["checksum"] is None or str(v["checksum"]) != str(should[t]["checksum"]) or v["rows"] != should[t]["rows"])]
        if mism:
            raise StepFailed(f"Primary 내용이 백업과 다릅니다: {mism}")
        ctx.data["phase"] = "loaded"
        ms = members(ctx.db, int(p["cluster_id"]))
        reps = [m for m in ms if m["id"] != p["primary_service_id"] and m["desired"].get("role") == "replica" and str(m["id"]) not in ctx.data["away"]]
        for m in reps:
            if not await wait_gtid(ctx, m, ctx.data["pos"], 60):
                raise StepFailed(f"{m['host_name']}이 복원 GTID에 도달하지 못했습니다")
        cons = await consistency(ctx, prim(), reps) if reps else {"verdict": "no-replicas", "checked": 0}
        ctx.result["consistency"] = cons
        if cons["verdict"] == "mismatch":
            raise StepFailed(f"Replica 불일치: {cons['mismatched']}")
        ctx.data["phase"] = "verified"
        same = sum(t in man["tables"] for t in now)
        return ((f"Primary 테이블 {same}개 = 매니페스트" if same else f"적재만 확인: 테이블 {len(now)}개 (백업에 체크섬이 없어 내용은 비교하지 못함)")
                + f", Replica {len(reps)}대 체크섬 일치" + (f". {_stay_stopped(ctx.data['away'])}" if ctx.data["away"] else ""))

    async def unfreeze(ctx: JobContext):
        await set_writable(ctx, prim(), True)
        ctx.data["frozen"] = False
        return "read_only=OFF (쓰기 재개)"

    return [Step("safety", "복원 전 현재 상태 백업", safety), Step("freeze", "쓰기 중지", freeze),
            Step("load", "백업 적재 (Primary, binlog 기록)", load), Step("verify", "검증 (매니페스트·Replica)", verify, verify=True),
            Step("unfreeze", "쓰기 재개", unfreeze, verify=True)]


def _restore_left(prim: str, pre, phase: str | None, how: str, is_open: bool = False) -> tuple[str, str]:
    """phase: None (nothing changed yet), load, loaded (the primary equals the backup), verified. is_open: seen writable after the job stopped."""
    state = "쓰기가 이미 열려 있습니다" if is_open else "쓰기를 자동으로 재개하지 않습니다"
    if phase is None:
        return f"복원이 쓰기 중지 뒤, 데이터를 바꾸기 전에 {how} — {prim}의 쓰기가 멈춘 채입니다.", _reopen_action(prim)
    if phase == "verified":
        return f"복원은 검증까지 끝났고 {prim}의 쓰기를 다시 여는 단계에서 {how}.", _reopen_action(prim)
    back = (f"① 백업 화면에서 복원 직전 사본 #{pre}의 '복원 검증'을 실행하고 "
            + (f"② 애플리케이션 쓰기를 막은 뒤 ③ 사본 #{pre}를 복원하세요. 지금 들어오는 쓰기는 ③에서 덮어써질 수 있습니다." if is_open else
               f"② {prim}의 MariaDB를 DBOC에서 다시 시작해 쓰기를 연 뒤 ③ 곧바로 사본 #{pre}를 복원하세요. ②와 ③ 사이에는 애플리케이션 쓰기를 막아 두세요."))
    if phase == "loaded":
        return (f"{prim}의 데이터는 백업과 같습니다. Replica 확인 단계에서 {how} — {state}.",
                f"복원한 데이터를 그대로 쓰려면 {'' if is_open else _reopen_action(prim) + ' 그 뒤 '}'복제·일관성 점검'으로 Replica를 확인하세요. 되돌리려면 {back}")
    return f"복원 도중 {how} — {prim}의 데이터가 일부만 바뀌었을 수 있습니다. {state}.", f"되돌리려면 {back}"


async def _restore_failure(ctx: JobContext):
    await _backup_failure(ctx)
    if ctx.data.get("frozen"):
        prim = next(m for m in members(ctx.db, int(ctx.params["cluster_id"])) if m["id"] == ctx.params["primary_service_id"])
        try:
            await _end_pending(ctx, prim)       # the write stop may still be waiting on the server
            is_open = str((await node_status(ctx, prim))["read_only"]) in ("0", "OFF")
        except StepFailed:
            is_open = False
        phase = ctx.data.get("phase")
        if is_open and phase in (None, "verified"):
            return ctx.log("warn", f"{prim['host_name']}의 쓰기는 열려 있습니다(read_only=OFF 확인). "
                                   + ("복원은 데이터를 바꾸기 전에 멈췄습니다." if phase is None else "복원과 검증은 끝났습니다."))
        why, action = _restore_left(prim["host_name"], ctx.result.get("pre_restore_backup_id"), phase, _ended(ctx), is_open)
        ctx.attention(why + (f" {_stay_stopped(ctx.data['away'])}." if ctx.data.get("away") else ""), action)


def _restore_interrupted(db, job: dict, started: set[str]):
    left = _copy_interrupted(db, job, started)
    if "freeze" not in started:
        return left
    done = {s["key"] for s in db.all("SELECT key FROM job_steps WHERE job_id=? AND status='succeeded'", (job["id"],))}
    if "unfreeze" in done:
        return None
    pre = db.one("SELECT id FROM backups WHERE job_id=? AND purpose='pre-restore' AND status='ok'", (job["id"],))
    host = db.one("SELECT h.name FROM services s JOIN hosts h ON h.id=s.host_id WHERE s.id=?", (job["params"]["primary_service_id"],))
    return _restore_left(host["name"], pre["id"] if pre else "?", "verified" if "verify" in done else "load" if "load" in started else None, "멈춤")


RESTORE = JobDefinition(
    type="restore", plan=_restore_plan, steps=_restore_steps,
    title=lambda ctx: f"백업 복원: {ctx.params.get('backup_label')} → {ctx.host['name'] if ctx.host else ''}",
    risk="high", requires_approval=True, changes_remote=True, on_failure=_restore_failure, on_interrupted=_restore_interrupted,
)
