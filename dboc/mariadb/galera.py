"""Galera Cluster (3 nodes and up) — design §8.3, phase 3.

What DBOC builds here
- galera-create: converts a managed cluster (replication or standalone members, same deployment family) in place.
  The seed node keeps its data and bootstraps the new cluster; every other node is filled by SST
  (mariadb-backup) from it. Before anything is changed each node's data directory and config are copied to
  /var/lib/dboc-backup/pre-galera-<ts>/ (kept, never deleted by DBOC).
- galera-recover: safe recovery after quorum loss or a full shutdown. It only acts when every member has been
  observed (running non-Primary or stopped with a known position): an unreachable member might be a live
  Primary Component on the other side of a partition (split-brain).
  * some members running, none Primary → pc.bootstrap=YES on the most advanced running member, provided no
    stopped member is ahead of it.
  * all stopped → bootstrap only the member with the highest recovered seqno (grastate.dat / --wsrep-recover).
- galera-resync: forced SST of one member (its data directory is moved aside and kept).
- galera-check: membership/quorum per member, cross-node write visibility, CHECKSUM comparison, optional
  deterministic write-conflict probe (first committer wins; the other transaction gets ER_LOCK_DEADLOCK 1213).

Rules
- Galera judgment only with wsrep_on=ON. Healthy member = Primary ∧ ready ∧ connected ∧ local_state 4 (Synced).
- Never bootstrap while any member reports a Primary Component; never with an unobserved member; two-node
  clusters, pc.ignore_quorum and pc.ignore_sb are not built.
- SST authenticates as 'mysql'@'localhost' via unix_socket (wsrep_sst_auth = mysql:) — no SST password on disk.
- Node-local account statements run with sql_log_bin=0 as everywhere else in DBOC.
"""
from __future__ import annotations

import asyncio
import re
import time

import pymysql

from ..db import jdumps, jloads
from ..inventory import set_host_state
from ..jobs import JobContext, JobDefinition, PlanBlocked, Step, StepFailed
from ..sqlexec import SQLError, _connect, session
from ..ssh import q
from . import adapter
from .deploy import MARKER
from .replication import (_admin_pw, _ended, _reopen_action, admin, cluster_row, host_row, members, node_status, primary_of, set_writable)

DATADIR = "/var/lib/mysql"
GRASTATE = f"{DATADIR}/grastate.dat"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
UUID_RE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}):(-?\d+)")
ZERO_UUID = "00000000-0000-0000-0000-000000000000"
SYNCED = "4"
START_TIMEOUT = 960          # systemd TimeoutStartSec=900 on the package unit (SST runs inside start)
PROBE_TABLE = "dboc_meta.galera_probe"


# =============================================================================================
# pure helpers (unit-tested)
# =============================================================================================

def parse_grastate(text: str | None) -> dict | None:
    """grastate.dat → {uuid, seqno, safe_to_bootstrap}. None when the file is missing/empty."""
    if not text or not text.strip():
        return None
    out = {"uuid": None, "seqno": None, "safe_to_bootstrap": None}
    for line in text.splitlines():
        m = re.match(r"\s*(uuid|seqno|safe_to_bootstrap)\s*:\s*(\S+)", line)
        if m:
            k, v = m.groups()
            out[k] = v if k == "uuid" else int(v)
    return out


def parse_recovered(text: str | None) -> tuple[str, int] | None:
    """'--wsrep_start_position=<uuid>:<seqno>' (galera_recovery) or 'Recovered position: <uuid>:<seqno>'."""
    m = UUID_RE.search(text or "")
    return (m.group(1), int(m.group(2))) if m else None


def node_healthy(st: dict | None) -> bool:
    st = st or {}
    return (st.get("wsrep_cluster_status") == "Primary" and st.get("wsrep_ready") == "ON"
            and st.get("wsrep_connected") == "ON" and str(st.get("wsrep_local_state")) == SYNCED)


def quorum(expected: int, view: dict[str, dict]) -> dict:
    """Quorum summary from per-member observations {name: {sql_ok, status}} (status = wsrep vars or None).
    Never guesses: an unreadable member counts as 'unmeasured', not as down or up."""
    prim = {n: v["status"] for n, v in view.items() if v.get("status") and v["status"].get("wsrep_cluster_status") == "Primary"}
    nonprim = [n for n, v in view.items() if v.get("status") and v["status"].get("wsrep_cluster_status") not in (None, "Primary")]
    stopped = [n for n, v in view.items() if not v.get("status") and v.get("stopped")]   # systemd observed inactive
    unmeasured = [n for n, v in view.items() if not v.get("status") and not v.get("stopped")]
    uuids = {s.get("wsrep_cluster_state_uuid") for s in prim.values()}
    confs = {s.get("wsrep_cluster_conf_id") for s in prim.values()}
    sizes = sorted({int(s["wsrep_cluster_size"]) for s in prim.values() if str(s.get("wsrep_cluster_size") or "").isdigit()})
    split = len(uuids) > 1 or len(confs) > 1
    size = sizes[-1] if sizes else None
    if split:
        verdict = "split"
    elif prim and size == expected and all(node_healthy(s) for s in prim.values()):
        verdict = "healthy"
    elif prim:
        verdict = "degraded"          # a Primary Component exists but not every member is in it / synced
    elif nonprim and not unmeasured:
        verdict = "no-primary"        # every reachable member is non-Primary: quorum lost
    elif not prim and not nonprim and not stopped:
        verdict = "unmeasured"
    elif not prim and not nonprim:
        verdict = "all-stopped" if not unmeasured else "no-primary-partial"
    else:
        verdict = "no-primary-partial"
    return {"expected": expected, "primary_members": sorted(prim), "non_primary": sorted(nonprim),
            "unmeasured": sorted(unmeasured), "stopped": sorted(stopped), "component_size": size, "verdict": verdict,
            "state_uuid": next(iter(uuids)) if len(uuids) == 1 else None,
            "majority": expected // 2 + 1}


def choose_recovery(nodes: list[dict]) -> dict:
    """Decide how to restore a Primary Component. nodes: [{name, running, status|None, grastate|None,
    recovered|None, reachable}]. Returns {mode, node, reasons, positions}; mode in blocked|pc_bootstrap|new_cluster|none."""
    reasons, pos = [], {}
    for n in nodes:
        if not n.get("reachable"):
            reasons.append(f"{n['name']}: SSH/SQL로 관측 불가 — 다른 쪽에 살아 있는 Primary Component일 수 있어 부트스트랩하지 않습니다")
            continue
        st = n.get("status")
        if n.get("running") and st:
            if st.get("wsrep_cluster_status") == "Primary":
                return {"mode": "none", "node": n["name"], "positions": pos,
                        "reasons": [f"{n['name']}가 Primary Component에 있습니다 — 부트스트랩 불필요(위험). 정지 노드는 서비스 시작으로 합류"]}
            pos[n["name"]] = {"uuid": st.get("wsrep_cluster_state_uuid") or st.get("wsrep_local_state_uuid"),
                              "seqno": int(st.get("wsrep_last_committed") or -1), "source": "wsrep_last_committed", "running": True}
        elif n.get("running"):
            reasons.append(f"{n['name']}: mariadbd 실행 중이지만 SQL 상태를 읽지 못함")
        else:
            g = n.get("grastate") or {}
            rec = n.get("recovered")
            if g.get("seqno") is not None and g["seqno"] >= 0:
                pos[n["name"]] = {"uuid": g.get("uuid"), "seqno": g["seqno"], "source": "grastate.dat", "running": False,
                                  "safe_to_bootstrap": g.get("safe_to_bootstrap")}
            elif rec:
                pos[n["name"]] = {"uuid": rec[0], "seqno": rec[1], "source": "--wsrep-recover", "running": False,
                                  "safe_to_bootstrap": g.get("safe_to_bootstrap")}
            else:
                reasons.append(f"{n['name']}: 정지 상태이고 위치(seqno)를 알 수 없음 (grastate seqno=-1, 위치 복구 전)")
    if reasons:
        return {"mode": "blocked", "node": None, "reasons": reasons, "positions": pos}
    uu = {p["uuid"] for p in pos.values() if p["uuid"] and p["uuid"] != ZERO_UUID}
    if len(uu) > 1:
        return {"mode": "blocked", "node": None, "positions": pos,
                "reasons": [f"구성원의 클러스터 UUID가 서로 다릅니다 {sorted(uu)} — 서로 다른 이력이므로 자동 복구하지 않습니다"]}
    running = {k: v for k, v in pos.items() if v["running"]}
    stopped = {k: v for k, v in pos.items() if not v["running"]}
    if running:
        best = sorted(running, key=lambda k: (-running[k]["seqno"], k))[0]
        ahead = [k for k, v in stopped.items() if v["seqno"] > running[best]["seqno"]]
        if ahead:
            return {"mode": "blocked", "node": None, "positions": pos,
                    "reasons": [f"정지된 {ahead}가 실행 중인 최선 노드 {best}(seqno {running[best]['seqno']})보다 앞서 있습니다 — "
                                "실행 중 노드를 부트스트랩하면 그 트랜잭션을 잃습니다. 실행 중 노드를 정상 종료한 뒤 전체 정지 복구를 사용하세요"]}
        return {"mode": "pc_bootstrap", "node": best, "positions": pos, "reasons": []}
    top = max(v["seqno"] for v in stopped.values())
    cands = sorted(k for k, v in stopped.items() if v["seqno"] == top)
    safe = [k for k in cands if stopped[k].get("safe_to_bootstrap") == 1]
    return {"mode": "new_cluster", "node": (safe or cands)[0], "positions": pos, "reasons": [],
            "tie": cands if len(cands) > 1 else None}


def classify_transfer(journal: str) -> dict:
    """What a joining member received, from its own journal (no guess when there is no evidence)."""
    lines = [l for l in journal.splitlines() if re.search(r"SST|IST|state transfer|as donor|Synchronized with group|wsrep_sst", l, re.I)]
    # The mariabackup joiner script starts on EVERY join (it also receives the IST hand-off), so its start line is
    # not evidence of SST. SST = the script proceeded with a full copy; IST = the donor answered 'Running IST'.
    kind = None
    sst = re.search(r"Proceeding with SST|mariabackup SST completed on joiner", journal)   # "SST received" is logged for the IST hand-off too
    ist = re.search(r"Running IST|IST received|Receiving IST:", journal)
    if sst:
        kind = "SST"          # an SST is normally followed by a short IST of the write-sets made during the copy
    elif ist:
        kind = "IST"
    elif re.search(r"Shifting JOINED -> SYNCED|Synchronized with group", journal):
        kind = "none"
    donor = None
    m = (re.search(r"State transfer from \S+ \(([^)]+)\) complete", journal)
         or re.search(r"Selected\s+\S+\s+\(([^)]+)\)[^\n]*as donor", journal))
    if m:
        donor = m.group(1)
    return {"kind": kind, "donor": donor, "evidence": lines[-12:]}


def parse_cnf_kv(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        m = re.match(r"\s*([A-Za-z_]+)\s*=\s*(.+?)\s*$", line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def size_bytes(v: str | None, default: int) -> int:
    m = re.match(r"^(\d+)([KMG]?)$", (v or "").strip(), re.I)
    if not m:
        return default
    return int(m.group(1)) * {"": 1, "K": 1 << 10, "M": 1 << 20, "G": 1 << 30}[m.group(2).upper()]


def galera_name_ok(name: str) -> bool:
    return bool(NAME_RE.match(name or ""))


# =============================================================================================
# remote helpers
# =============================================================================================

def node_ssh(ctx: JobContext, m: dict):
    return ctx.engine.ssh.connect(host_row(ctx.db, m["host_id"]), log=ctx.log)


async def systemd_state(c) -> dict:
    r = await c.run("systemctl show mariadb -p ActiveState -p SubState -p MainPID -p Result", log=False)
    return dict(l.split("=", 1) for l in r.stdout.splitlines() if "=" in l)


async def wsrep(ctx: JobContext, m: dict, *, monitor: bool = False) -> dict:
    """wsrep status + identity of one member. Works on a non-Primary member (SHOW/SELECT @@ only)."""
    sts = ["SHOW GLOBAL STATUS LIKE 'wsrep%'",
           "SELECT @@wsrep_on, @@gtid_binlog_pos, @@server_id, @@read_only, @@wsrep_node_name, @@wsrep_gtid_domain_id"]
    if monitor:
        pw = ctx.secrets.get(m["monitor_secret_ref"])
        try:
            res = await session(m["address"], m["port"], m["monitor_user"], pw, sts, timeout=4)
        except SQLError as e:
            raise StepFailed(f"{m['host_name']} SQL 실패: {e}")
    else:
        res = await admin(ctx, m, sts, log=False, timeout=6)
    st = {str(r[0]).lower(): r[1] for r in res[0].rows}
    v = res[1].rows[0]
    st.update(wsrep_on=v[0] in (1, "1", "ON"), gtid_binlog_pos=v[1], server_id=v[2], read_only=v[3], node_name=v[4],
              wsrep_gtid_domain_id=v[5])
    return st


async def try_wsrep(ctx: JobContext, m: dict, *, monitor: bool = False) -> tuple[dict | None, str | None]:
    try:
        return await wsrep(ctx, m, monitor=monitor), None
    except StepFailed as e:
        return None, str(e)


def brief(name: str, st: dict | None) -> str:
    if not st:
        return f"{name}: 미측정"
    return (f"{name}: {st.get('wsrep_cluster_status')} size={st.get('wsrep_cluster_size')} "
            f"state={st.get('wsrep_local_state_comment')} ready={st.get('wsrep_ready')} connected={st.get('wsrep_connected')} "
            f"last_committed={st.get('wsrep_last_committed')} gtid={st.get('gtid_binlog_pos')}")


async def wait_synced(ctx: JobContext, m: dict, expect_size: int | None, seconds: int = 120) -> dict:
    deadline = time.monotonic() + seconds
    st, err = None, None
    while time.monotonic() < deadline:
        st, err = await try_wsrep(ctx, m)
        if st and node_healthy(st) and (expect_size is None or int(st.get("wsrep_cluster_size") or 0) >= expect_size):
            ctx.log("info", brief(m["host_name"], st))
            return st
        await asyncio.sleep(2)
    raise StepFailed(f"{m['host_name']}: {seconds}s 안에 Synced/Primary가 되지 않았습니다 — {brief(m['host_name'], st) if st else err}")


async def read_position(ctx: JobContext, m: dict, *, recover: bool) -> dict:
    """Stopped member: grastate.dat; with recover=True and seqno=-1 run galera_recovery (mariadbd --wsrep-recover:
    InnoDB crash recovery, no cluster join, no data change beyond recovery)."""
    async with await node_ssh(ctx, m) as c:
        sd = await systemd_state(c)
        r = await c.run(f"{adapter.AS_MYSQL} cat {GRASTATE} 2>/dev/null", sudo=True, log=False)
        g = parse_grastate(r.stdout)
        out = {"systemd": sd, "grastate": g, "recovered": None}
        if recover and sd.get("ActiveState") != "active" and (not g or g.get("seqno") in (None, -1)):
            rr = await c.run("galera_recovery", sudo=True, timeout=600)
            out["recovered"] = parse_recovered(rr.stdout + "\n" + rr.stderr)
            out["recover_log"] = (rr.stderr or "")[-800:]
            if not rr.ok:
                raise StepFailed(f"{m['host_name']}: galera_recovery 실패 (exit {rr.exit_status})", rr.stderr[-800:])
        return out


async def observe_members(ctx: JobContext, ms: list[dict], *, recover: bool = False) -> list[dict]:
    """Every member: systemd state over SSH, wsrep status over SQL (running) or position (stopped)."""
    out = []
    for m in ms:
        item = {"name": m["host_name"], "service_id": m["id"], "reachable": False, "running": None, "status": None,
                "grastate": None, "recovered": None, "error": None}
        try:
            async with await node_ssh(ctx, m) as c:
                sd = await systemd_state(c)
            item["running"] = sd.get("ActiveState") == "active"
            item["systemd"] = sd
            if item["running"]:
                st, err = await try_wsrep(ctx, m)
                item["status"], item["error"] = st, err
                item["reachable"] = st is not None
            else:
                p = await read_position(ctx, m, recover=recover)
                item.update(grastate=p["grastate"], recovered=p["recovered"], reachable=True)
        except StepFailed as e:
            item["error"] = str(e)
        except Exception as e:  # SSHError and friends: unobserved, never assumed down
            item["error"] = f"{type(e).__name__}: {e}"
        out.append(item)
    return out


async def journal_since(ctx: JobContext, m: dict, since_epoch: int) -> str:
    async with await node_ssh(ctx, m) as c:
        r = await c.run(f"journalctl -u mariadb --since @{int(since_epoch)} --no-pager -o cat | tail -400", sudo=True, log=False)
    return r.stdout


async def node_epoch(ctx: JobContext, m: dict) -> int:
    async with await node_ssh(ctx, m) as c:
        r = await c.run("date +%s", log=False)
    return int(r.stdout.strip() or time.time())


async def start_member(ctx: JobContext, m: dict, expect_size: int | None) -> dict:
    """systemctl start (SST/IST happens inside), then wait Synced; report the transfer from the member's journal."""
    t0 = await node_epoch(ctx, m)
    async with await node_ssh(ctx, m) as c:
        r = await c.run("systemctl start mariadb", sudo=True, timeout=START_TIMEOUT)
        if not r.ok:
            j = await c.run("journalctl -u mariadb -n 60 --no-pager -o cat", sudo=True, log=False)
            raise StepFailed(f"{m['host_name']}: systemctl start 실패 (exit {r.exit_status})", j.stdout[-2500:])
    st = await wait_synced(ctx, m, expect_size, 180)
    tr = classify_transfer(await journal_since(ctx, m, t0 - 2))
    ctx.log("info", f"{m['host_name']} 상태 전송: {tr['kind'] or '근거 없음'}" + (f", donor {tr['donor']}" if tr["donor"] else ""))
    set_host_state(ctx.db, m["host_id"], "operational", f"Galera 합류 Synced (작업 #{ctx.job_id})")
    return {"status": {k: st.get(k) for k in ("wsrep_cluster_size", "wsrep_local_state_comment", "wsrep_last_committed",
                                              "wsrep_cluster_state_uuid", "gtid_binlog_pos")},
            "transfer": tr, "seconds": None}


async def stop_member(ctx: JobContext, m: dict) -> str:
    async with await node_ssh(ctx, m) as c:
        sd = await systemd_state(c)
        if sd.get("ActiveState") != "active":
            return f"{m['host_name']}: 이미 정지"
        set_host_state(ctx.db, m["host_id"], "maintenance", f"Galera 작업 #{ctx.job_id}")
        r = await c.run("systemctl stop mariadb", sudo=True, timeout=600)
        if not r.ok:
            raise StepFailed(f"{m['host_name']}: systemctl stop 실패", r.stderr)
        sd = await systemd_state(c)
        if sd.get("ActiveState") == "active":
            raise StepFailed(f"{m['host_name']}: 중지 후에도 active")
    return f"{m['host_name']}: 정상 종료"


# ---- data checks ------------------------------------------------------------------------------

async def user_tables(ctx: JobContext, m: dict) -> list[str]:
    r = await admin(ctx, m, "SELECT TABLE_SCHEMA, TABLE_NAME FROM information_schema.TABLES WHERE TABLE_TYPE='BASE TABLE' "
                            "AND TABLE_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys') ORDER BY 1, 2", log=False)
    return [f"{s}.{t}" for s, t in r[0].rows if "." not in s and not (s == "dboc_meta" and t == "heartbeat")]


async def checksums(ctx: JobContext, m: dict, tables: list[str], *, sync_wait: bool) -> dict:
    ident = ", ".join(adapter.qualified(*t.split(".", 1)) for t in tables)
    sts = (["SET SESSION wsrep_sync_wait=1"] if sync_wait else []) + [f"CHECKSUM TABLE {ident}"]
    r = await admin(ctx, m, sts, log=False, timeout=60)
    return {str(row[0]): row[1] for row in r[-1].rows}


async def galera_consistency(ctx: JobContext, ms: list[dict], attempts: int = 3) -> dict:
    """CHECKSUM on every member with wsrep_sync_wait=1 (each read first waits until the member has applied
    everything the cluster had committed when the read started)."""
    tables = await user_tables(ctx, ms[0])
    if not tables:
        return {"tables": {}, "verdict": "no-tables", "checked": 0, "mismatched": []}
    pending, result = list(tables), {}
    for attempt in range(1, attempts + 1):
        per = {m["host_name"]: await checksums(ctx, m, tables, sync_wait=True) for m in ms}
        still = []
        for t in pending:
            vals = {n: cs.get(t) for n, cs in per.items()}
            ok = len(set(vals.values())) == 1 and None not in vals.values()
            result[t] = {"nodes": vals, "match": ok, "attempt": attempt}
            if not ok:
                still.append(t)
        ctx.log("info", f"체크섬 시도 {attempt}: {len(pending) - len(still)}/{len(pending)} 일치" + (f", 불일치 {still}" if still else ""))
        pending = still
        if not pending:
            break
        await asyncio.sleep(2)
    return {"tables": result, "verdict": "match" if not pending else "mismatch", "mismatched": pending, "checked": len(tables)}


async def cross_write(ctx: JobContext, ms: list[dict]) -> dict:
    """Write a token on every member and read each token on every other member with wsrep_sync_wait=1."""
    import secrets as pysecrets
    out = {}
    for w in ms:
        tok = pysecrets.token_hex(16)
        r = await admin(ctx, w, [("INSERT INTO dboc_meta.deploy_check(token, job_id) VALUES (%s, %s)", (tok, ctx.job_id or 0)),
                                 "SELECT @@gtid_binlog_pos"], log=False)
        seen = {}
        for rd in ms:
            if rd["id"] == w["id"]:
                continue
            x = await admin(ctx, rd, ["SET SESSION wsrep_sync_wait=1",
                                      ("SELECT COUNT(*) FROM dboc_meta.deploy_check WHERE token=%s", (tok,))], log=False)
            seen[rd["host_name"]] = int(x[-1].rows[0][0]) == 1
        out[w["host_name"]] = {"gtid_after_write": r[1].rows[0][0], "visible_on": seen}
        ctx.log("info", f"{w['host_name']}에서 쓰기 (GTID {r[1].rows[0][0]}) → " + ", ".join(f"{k}:{'보임' if v else '안 보임'}" for k, v in seen.items()))
    bad = [f"{w}→{n}" for w, x in out.items() for n, ok in x["visible_on"].items() if not ok]
    if bad:
        raise StepFailed(f"다른 노드에서 쓴 행이 보이지 않습니다: {bad}")
    return out


def _conflict(a: dict, pw_a: str, b: dict, pw_b: str) -> dict:
    """Same row updated on two members; B commits first. Galera's first-committer-wins: B's write-set is applied
    on A and brute-force aborts A's open transaction, whose COMMIT then fails with 1213."""
    ca = _connect(a["address"], a["port"], "dboc_admin", pw_a, None, 10)
    cb = _connect(b["address"], b["port"], "dboc_admin", pw_b, None, 10)
    ca.own = cb.own = True
    out = {}
    try:
        xa, xb = ca.cursor(), cb.cursor()
        xa.execute("SET SESSION wsrep_sync_wait=1")
        xa.execute(f"SELECT v FROM {PROBE_TABLE} WHERE id=1")
        out["v_before"] = xa.fetchone()[0]
        xa.execute("BEGIN")
        xa.execute(f"UPDATE {PROBE_TABLE} SET v=v+1, updated_by=%s, ts=UTC_TIMESTAMP(6) WHERE id=1", (a["host_name"],))
        xb.execute("BEGIN")
        xb.execute(f"UPDATE {PROBE_TABLE} SET v=v+1, updated_by=%s, ts=UTC_TIMESTAMP(6) WHERE id=1", (b["host_name"],))
        xb.execute("COMMIT")
        out["b_commit"] = "ok"
        time.sleep(1.0)
        try:
            xa.execute("COMMIT")
            out["a_commit"] = "ok"
        except pymysql.err.MySQLError as e:
            out["a_commit"] = f"error {e.args[0]}: {e.args[1] if len(e.args) > 1 else e}"
            out["a_errno"] = e.args[0]
        try:
            xa.execute("ROLLBACK")
        except pymysql.err.MySQLError:
            pass
    finally:
        ca.close()
        cb.close()
    return out


async def conflict_probe(ctx: JobContext, a: dict, b: dict) -> dict:
    await admin(ctx, a, [f"CREATE TABLE IF NOT EXISTS {PROBE_TABLE} (id INT PRIMARY KEY, v BIGINT NOT NULL, "
                         "updated_by VARCHAR(64), ts DATETIME(6)) ENGINE=InnoDB",
                         f"INSERT IGNORE INTO {PROBE_TABLE}(id, v, updated_by, ts) VALUES (1, 0, 'init', UTC_TIMESTAMP(6))"])
    before = {m["host_name"]: await wsrep(ctx, m) for m in (a, b)}
    res = await asyncio.to_thread(_conflict, a, _admin_pw(ctx, a), b, _admin_pw(ctx, b))
    after = {m["host_name"]: await wsrep(ctx, m) for m in (a, b)}
    final = {}
    for m in (a, b):
        r = await admin(ctx, m, ["SET SESSION wsrep_sync_wait=1", f"SELECT v, updated_by FROM {PROBE_TABLE} WHERE id=1"], log=False)
        final[m["host_name"]] = list(r[-1].rows[0])
    delta = {n: {k: int(after[n].get(k) or 0) - int(before[n].get(k) or 0) for k in ("wsrep_local_bf_aborts", "wsrep_local_cert_failures")}
             for n in after}
    res.update(final=final, counters_delta=delta, first_committer=b["host_name"], aborted=a["host_name"])
    res["expected"] = (res.get("a_errno") == 1213 and res.get("b_commit") == "ok"
                       and all(v == [res["v_before"] + 1, b["host_name"]] for v in final.values()))
    return res


# =============================================================================================
# galera-create (in-place conversion)
# =============================================================================================

PRECHECK_SCRIPT = r"""
set +e
for p in galera-4 socat mariadb-backup; do echo "pkg_$p=$(dpkg-query -W -f='${Status}|${Version}' $p 2>/dev/null)"; done
[ -e /usr/lib/galera/libgalera_smm.so ] && echo provider=ok || echo provider=missing
for b in wsrep_sst_mariabackup galera_new_cluster galera_recovery mariadb-backup socat; do command -v $b >/dev/null && echo "bin_$b=ok" || echo "bin_$b=missing"; done
echo "ufw=$(ufw status 2>/dev/null | head -1)"
echo "ntp=$(timedatectl show -p NTPSynchronized --value 2>/dev/null)"
echo "datadir_bytes=$(du -sb /var/lib/mysql 2>/dev/null | cut -f1)"
echo "free_bytes=$(df -B1 --output=avail /var/lib 2>/dev/null | tail -1 | tr -d ' ')"
echo "galera_listen=$(ss -Htln '( sport = :4567 or sport = :4568 or sport = :4444 )' | wc -l)"
echo "marker=$(cat /etc/dboc/deployment.json 2>/dev/null | tr -d '\n')"
echo "grastate=$([ -e /var/lib/mysql/grastate.dat ] && echo present || echo absent)"
"""


def _uuid_of(m: dict) -> str | None:
    ref = m.get("admin_secret_ref") or ""
    parts = ref.split(":")
    return parts[1] if len(parts) == 3 and parts[0] == "db" else None


async def _create_plan(ctx: JobContext) -> dict:
    p = ctx.params
    cl = cluster_row(ctx.db, int(p.get("cluster_id") or 0))
    ms = members(ctx.db, cl["id"])
    if cl["topology"] not in ("replication", "standalone"):
        raise PlanBlocked(f"이미 '{cl['topology']}' 클러스터입니다. 전환은 복제/단독 클러스터에서만 합니다.")
    reasons, warns = [], []
    if len(ms) < 3:
        reasons.append(f"구성원 {len(ms)}대 — Galera는 3대 이상(홀수)만 구성합니다 (2노드는 한 대 장애에 쿼럼을 잃음)")
    elif len(ms) % 2 == 0:
        warns.append(f"구성원 {len(ms)}대(짝수) — 절반씩 분할되면 양쪽 모두 쿼럼을 잃습니다. 홀수를 권장합니다")
    prim = primary_of(ctx.db, cl, ms) if cl["topology"] == "replication" else (ms[0] if ms else None)
    seed = next((m for m in ms if m["id"] == int(p.get("seed_service_id") or 0)), None) or prim
    if not seed:
        raise PlanBlocked("부트스트랩(데이터 원본) 노드를 정할 수 없습니다")
    if cl["topology"] == "replication" and prim and seed["id"] != prim["id"]:
        reasons.append(f"데이터 원본은 현재 Primary({prim['host_name']})여야 합니다 — Replica를 원본으로 쓰면 Primary의 최신 트랜잭션을 잃을 수 있습니다")
    name = (p.get("galera_name") or cl["name"]).strip()
    if not galera_name_ok(name):
        reasons.append("wsrep_cluster_name은 영문/숫자/_.- 만 사용할 수 있습니다")
    checks = {}
    for m in ms:
        c_ = {"host": m["host_name"], "address": m["address"]}
        checks[m["host_name"]] = c_
        if m["mode"] != "managed" or not m["admin_secret_ref"]:
            reasons.append(f"{m['host_name']}: 관리 모드 서비스가 아닙니다 (관찰 전용은 변경하지 않음)")
            continue
        if m["host_state"] not in ("operational",):
            reasons.append(f"{m['host_name']}: 호스트 상태 '{m['host_state']}' — 정상 운영 상태에서만 전환합니다")
        try:
            async with await node_ssh(ctx, m) as c:
                r = await c.run("bash -s", input=PRECHECK_SCRIPT, sudo=True, timeout=60, log=False)
        except Exception as e:
            reasons.append(f"{m['host_name']}: SSH 점검 실패 — {e}")
            continue
        kv = dict(l.split("=", 1) for l in r.stdout.splitlines() if "=" in l)
        c_["packages"] = {k[4:]: v for k, v in kv.items() if k.startswith("pkg_")}
        for pk, v in c_["packages"].items():
            if not v.startswith("install ok installed"):
                reasons.append(f"{m['host_name']}: 패키지 {pk} 미설치 — 설치는 이 작업 범위 밖입니다 (공식 저장소 패키지 필요)")
        if kv.get("provider") != "ok":
            reasons.append(f"{m['host_name']}: {adapter.GALERA_PROVIDER} 없음")
        for b in ("wsrep_sst_mariabackup", "galera_new_cluster", "galera_recovery", "mariadb-backup", "socat"):
            if kv.get(f"bin_{b}") != "ok":
                reasons.append(f"{m['host_name']}: 실행 파일 {b} 없음")
        c_["ufw"] = kv.get("ufw") or "미측정"
        if "active" in c_["ufw"] and "inactive" not in c_["ufw"]:
            reasons.append(f"{m['host_name']}: ufw 활성 — 4567/4568/4444/3306 허용 여부를 DBOC가 바꾸지 않습니다. 방화벽 규칙을 먼저 정해 주세요")
        c_["ntp"] = kv.get("ntp")
        if kv.get("ntp") != "yes":
            warns.append(f"{m['host_name']}: 시간 동기화 미확인(NTPSynchronized={kv.get('ntp') or '미측정'})")
        dsz, free = int(kv.get("datadir_bytes") or 0), int(kv.get("free_bytes") or 0)
        c_.update(datadir_bytes=dsz, free_bytes=free)
        need = 2 * dsz + (1 << 30)
        if free < need:
            reasons.append(f"{m['host_name']}: 여유 공간 {free >> 20}MiB < 필요 {need >> 20}MiB (보존 복사본 + SST 수신)")
        if kv.get("galera_listen", "0") != "0":
            reasons.append(f"{m['host_name']}: 4567/4568/4444 포트가 이미 사용 중")
        if kv.get("grastate") == "present":
            warns.append(f"{m['host_name']}: 기존 grastate.dat가 있습니다 (이전 Galera 흔적) — 보존 복사본에 포함됩니다")
        marker = kv.get("marker") or ""
        c_["marker_ok"] = bool(_uuid_of(m)) and _uuid_of(m) in marker
        if not c_["marker_ok"]:
            reasons.append(f"{m['host_name']}: 배포 마커 {MARKER}가 없거나 이 서비스의 배포가 아닙니다 — 손대지 않습니다")
        # SQL-side checks with this node's own admin account (accounts differ per deployment until SST)
        try:
            res = await admin(ctx, m, [
                "SELECT @@wsrep_on, @@version, @@gtid_binlog_pos",
                "SELECT CONCAT(TABLE_SCHEMA,'.',TABLE_NAME), ENGINE FROM information_schema.TABLES WHERE TABLE_TYPE='BASE TABLE' "
                "AND TABLE_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys') AND ENGINE<>'InnoDB'",
                "SELECT CONCAT(t.TABLE_SCHEMA,'.',t.TABLE_NAME) FROM information_schema.TABLES t LEFT JOIN information_schema.STATISTICS s "
                "ON s.TABLE_SCHEMA=t.TABLE_SCHEMA AND s.TABLE_NAME=t.TABLE_NAME AND s.INDEX_NAME='PRIMARY' WHERE t.TABLE_TYPE='BASE TABLE' "
                "AND t.TABLE_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys') AND s.INDEX_NAME IS NULL",
                "SELECT COUNT(*) FROM mysql.global_priv WHERE User='mysql' AND Host='localhost' AND JSON_VALUE(Priv, '$.plugin') IS NOT NULL",
                "SHOW ALL REPLICAS STATUS"], log=False)
        except StepFailed as e:
            reasons.append(str(e))
            continue
        w = res[0].rows[0]
        c_.update(version=w[1], gtid_binlog_pos=w[2])
        if w[0] in (1, "1", "ON"):
            reasons.append(f"{m['host_name']}: 이미 wsrep_on=ON")
        if res[1].rows:
            reasons.append(f"{m['host_name']}: InnoDB가 아닌 사용자 테이블 {[f'{a} ({b})' for a, b in res[1].rows]} — Galera는 InnoDB만 복제합니다")
        if res[2].rows and m["id"] == seed["id"]:
            warns.append(f"PRIMARY KEY 없는 테이블 {[r[0] for r in res[2].rows]} — Galera에서 DELETE/UPDATE 인증·적용이 느리거나 노드마다 다를 수 있습니다")
        c_["sst_account"] = int(res[3].rows[0][0]) > 0
        if m["id"] == seed["id"] and not c_["sst_account"]:
            warns.append(f"{m['host_name']}: 'mysql'@'localhost'(unix_socket) 계정이 없어 작업 중 생성합니다 (SST 인증용)")
        chans = [dict(zip(res[4].columns, r)) for r in res[4].rows]
        c_["channels"] = len(chans)
        if m["id"] != seed["id"] and cl["topology"] == "replication":
            ch = chans[0] if chans else {}
            if ch.get("Slave_IO_Running") != "Yes" or ch.get("Slave_SQL_Running") != "Yes":
                reasons.append(f"{m['host_name']}: 복제가 정상(IO/SQL Yes)이 아닙니다 — 따라잡힌 상태에서만 전환합니다")
    if reasons:
        raise PlanBlocked("Galera 전환 사전 점검 실패", reasons)
    p.update(host_id=seed["host_id"], seed_service_id=seed["id"], galera_name=name, cluster_name=cl["name"],
             wsrep_gtid_domain_id=int(seed["gtid_domain_id"] or 1), shared_server_id=int(seed["server_id"]))
    ctx.host = host_row(ctx.db, seed["host_id"])
    joiners = [m for m in ms if m["id"] != seed["id"]]
    addrs = ",".join(m["address"] for m in ms)
    return {
        "summary": f"{cl['name']}: {cl['topology']} → Galera {len(ms)}노드 전환 (원본 {seed['host_name']}, SST {', '.join(j['host_name'] for j in joiners)})",
        "warnings": warns,
        "checks": checks,
        "galera": {"wsrep_cluster_name": name, "wsrep_cluster_address": f"gcomm://{addrs}", "sst": "mariabackup (unix_socket mysql@localhost)",
                   "provider": adapter.GALERA_PROVIDER, "wsrep_gtid_domain_id": p["wsrep_gtid_domain_id"],
                   "server_id": f"{p['shared_server_id']} (모든 노드 동일 — wsrep GTID 모드 권장 구성)",
                   "gtid_domain_id": "노드별 = 기존 server_id (Galera 밖 로컬 트랜잭션용, wsrep 도메인과 분리)",
                   "gcache": adapter.GALERA_GCACHE},
        "changes": [
            {"kind": "freeze", "detail": f"{seed['host_name']}: read_only=ON → Replica가 같은 GTID에 도달할 때까지 대기 → 전 노드 CHECKSUM 기록"},
            {"kind": "replication", "detail": "Replica: STOP ALL SLAVES; RESET SLAVE ALL (sql_log_bin=0)"},
            {"kind": "stop", "detail": f"전 노드 정상 종료 (Replica 먼저, {seed['host_name']} 마지막)"},
            {"kind": "preserve", "detail": f"전 노드: {DATADIR}와 60-dboc.cnf를 {adapter.DBOC_BACKUP_DIR}/pre-galera-<시각>/에 복사 (삭제하지 않음)"},
            {"kind": "config", "detail": f"전 노드 60-dboc.cnf를 role=galera로 재작성 (wsrep_*, gtid_strict_mode·read_only·relay 설정 제거)"},
            {"kind": "bootstrap", "detail": f"{seed['host_name']}: galera_new_cluster (데이터 유지, 새 클러스터 UUID)"},
        ] + [{"kind": "join", "detail": f"{j['host_name']}: systemctl start → {seed['host_name']}에서 SST(mariadb-backup) → Synced 대기"} for j in joiners] + [
            {"kind": "model", "detail": "DBOC 모델: topology=galera, 복제 링크 제거(이전 구성은 desired.pre_galera에 기록), "
                                        "합류 노드의 DB 계정 참조를 원본 노드 것으로 (SST로 mysql 스키마가 복사되므로)"},
            {"kind": "verify", "detail": "전 노드 Primary·Synced·같은 클러스터 UUID·size, 노드별 쓰기→다른 노드 읽기, 전환 전 CHECKSUM과 비교"}],
        "data_impact": (f"{seed['host_name']}의 데이터가 클러스터 데이터가 됩니다. {', '.join(j['host_name'] for j in joiners)}의 데이터 디렉터리는 "
                        "SST로 교체됩니다(전환 직전에 복제가 따라잡혔음을 확인하고, 원본은 보존 복사본으로 남김)."),
        "downtime": "고정(freeze) 단계부터 원본 부트스트랩까지 쓰기 불가, 전 노드 정지 구간은 읽기도 불가 (수 분).",
        "rollback": (f"자동 되돌리기 없음. 보존 복사본({adapter.DBOC_BACKUP_DIR}/pre-galera-*)과 VM 스냅샷으로 복원합니다. "
                     "중간 실패 시 노드는 정지 상태로 남을 수 있으며 작업 로그에 단계와 위치를 남깁니다."),
        "security": "Galera 복제 트래픽(4567)과 SST(4444)는 이 단계에서 암호화하지 않습니다 — 실습망 한정, 운영 전 TLS 필요.",
        **_access_layer(ctx, cl, "galera"),
    }


def _access_layer(ctx: JobContext, cl: dict, to: str) -> dict:
    """An access layer (ProxySQL) in front of this cluster is not changed by the database job: say what it will do
    in between and what to run afterwards."""
    rows = ctx.db.all("SELECT name FROM proxy_layers WHERE cluster_id=?", (cl["id"],))
    if not rows:
        return {}
    names = ", ".join(r["name"] for r in rows)
    if to == "galera":
        text = (f"접속 계층 {names}(ProxySQL)은 이 작업이 바꾸지 않습니다. 전환 중에는 노드가 내려가 ProxySQL이 SHUNNED로 빼고, 전환 후에는 "
                "복제용 규칙(read_only 기반)이 그대로라 read_only=0인 Galera 노드 3대가 모두 writer가 됩니다(동시 쓰기 → 인증 충돌 가능). "
                "작업이 끝나면 바로 접속 계층 '재구성'을 실행해 Galera 규칙(writer 1대·backup writer·offline)으로 바꾸세요.")
    else:
        text = (f"접속 계층 {names}(ProxySQL)은 이 작업이 바꾸지 않습니다. 되돌린 뒤에는 Galera 규칙이 남아 wsrep 상태를 읽지 못하는 노드를 "
                "offline으로 보냅니다(쓰기 불가). 작업이 끝나면 바로 접속 계층 '재구성'을 실행해 복제 규칙(read_only 기반)으로 바꾸세요.")
    return {"access_layer": text}


def _create_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params
    ts = time.strftime("%Y%m%d-%H%M%S")
    bdir = f"{adapter.DBOC_BACKUP_DIR}/pre-galera-{ts}"

    def ms_now():
        ms = members(ctx.db, int(p["cluster_id"]))
        seed = next(m for m in ms if m["id"] == int(p["seed_service_id"]))
        return ms, seed, [m for m in ms if m["id"] != seed["id"]]

    async def freeze(ctx: JobContext):
        ms, seed, joiners = ms_now()
        if str((await node_status(ctx, seed))["read_only"]) not in ("0", "OFF"):     # not closed by this job: its undo must not open it
            raise StepFailed(f"원본 {seed['host_name']}가 이미 read_only입니다 — 이유를 확인한 뒤 다시 계획하세요")
        ctx.data["frozen"] = True       # before the statement: without a reply it may still have been applied
        await admin(ctx, seed, "SET GLOBAL read_only=ON")
        pos = (await admin(ctx, seed, "SELECT @@gtid_binlog_pos", log=False))[0].rows[0][0]
        for j in joiners:
            r = await admin(ctx, j, (f"SELECT MASTER_GTID_WAIT(%s, %s)", (pos, 60)), timeout=75)
            if str(r[0].rows[0][0]) != "0":
                raise StepFailed(f"{j['host_name']}: 60초 안에 {pos}에 도달하지 못했습니다")
        tables = await user_tables(ctx, seed)
        pre = {m["host_name"]: await checksums(ctx, m, tables, sync_wait=False) for m in ms}
        bad = [t for t in tables if len({pre[n].get(t) for n in pre}) != 1]
        ctx.result["pre"] = {"gtid": pos, "tables": len(tables), "checksums": pre[seed["host_name"]], "mismatch": bad}
        ctx.data["pre_checksums"] = pre[seed["host_name"]]
        if bad:
            raise StepFailed(f"전환 전 노드 간 CHECKSUM 불일치 {bad} — 복제 데이터가 갈라진 상태에서는 전환하지 않습니다")
        return f"쓰기 고정, 전 노드 GTID {pos} 도달, 테이블 {len(tables)}개 CHECKSUM 일치"

    async def stop_repl(ctx: JobContext):
        ms, seed, joiners = ms_now()
        done = []
        for m in ms:
            r = await admin(ctx, m, "SHOW ALL REPLICAS STATUS", log=False)
            if r[0].rows:
                await admin(ctx, m, ["SET SESSION sql_log_bin=0", "STOP ALL SLAVES", "RESET SLAVE ALL"])
                done.append(m["host_name"])
        # SST authenticates as the OS user that runs mariadbd (unix_socket). Created on the seed only: SST copies it.
        r = await admin(ctx, seed, "SELECT COUNT(*) FROM mysql.global_priv WHERE User='mysql' AND Host='localhost'", log=False)
        if int(r[0].rows[0][0]) == 0:
            await admin(ctx, seed, ["SET SESSION sql_log_bin=0", "CREATE USER 'mysql'@'localhost' IDENTIFIED VIA unix_socket",
                                    "GRANT RELOAD, PROCESS, LOCK TABLES, BINLOG MONITOR, SLAVE MONITOR ON *.* TO 'mysql'@'localhost'"])
            done.append(f"{seed['host_name']}: SST 계정 생성")
        return ("복제 채널 해제: " + ", ".join(done)) if done else "복제 채널 없음"

    async def stop_all(ctx: JobContext):
        ms, seed, joiners = ms_now()
        with ctx.db.transaction() as db:
            for m in ms:
                db.execute("UPDATE services SET desired_json=json_set(COALESCE(desired_json,'{}'), '$.status', 'converting') WHERE id=?", (m["id"],))
        ctx.data["converting"] = True
        out = [await stop_member(ctx, m) for m in joiners + [seed]]
        return "; ".join(out)

    async def preserve(ctx: JobContext):
        ms, seed, joiners = ms_now()
        out = []
        for m in ms:
            async with await node_ssh(ctx, m) as c:
                r = await c.run(f"set -e; install -d -m 0700 {q(bdir)}; cp -a {DATADIR} {q(bdir)}/mysql; "
                                f"cp -p {adapter.DBOC_CNF} {q(bdir)}/60-dboc.cnf; du -sb {q(bdir)}/mysql | cut -f1", sudo=True, timeout=1800)
                if not r.ok:
                    raise StepFailed(f"{m['host_name']}: 보존 복사 실패", r.stderr)
                out.append(f"{m['host_name']} {int(r.stdout.split()[-1]) >> 20}MiB")
        ctx.result["preserved"] = {"dir": bdir, "nodes": out}
        return f"{bdir}: " + ", ".join(out)

    async def config(ctx: JobContext):
        ms, seed, joiners = ms_now()
        addrs = [m["address"] for m in ms]
        out = []
        for m in ms:
            async with await node_ssh(ctx, m) as c:
                r = await c.run(f"cat {adapter.DBOC_CNF}", sudo=True, log=False)
                kv = parse_cnf_kv(r.stdout)
                text = adapter.render_dboc_cnf(
                    bind_address=kv.get("bind_address") or m["address"], port=int(kv.get("port") or m["port"]),
                    server_id=int(p["shared_server_id"]), gtid_domain_id=int(m["server_id"]),
                    report_host=kv.get("report_host") or m["host_name"], datadir=kv.get("datadir") or DATADIR,
                    buffer_pool=size_bytes(kv.get("innodb_buffer_pool_size"), 1 << 30), role="galera",
                    galera={"cluster_name": p["galera_name"], "addresses": addrs, "node_address": m["address"],
                            "node_name": m["host_name"], "wsrep_gtid_domain_id": int(p["wsrep_gtid_domain_id"])})
                await c.write_file(adapter.DBOC_CNF, text, mode="0644")
                chk = await c.run("my_print_defaults --mysqld | grep -E '^--(wsrep_on|wsrep_cluster_address|wsrep_node_address|server_id|gtid_domain_id)='",
                                  log=False)
                out.append(f"{m['host_name']}: " + " ".join(chk.stdout.split()))
        ctx.result["config"] = out
        return "; ".join(out)

    async def bootstrap(ctx: JobContext):
        ms, seed, joiners = ms_now()
        async with await node_ssh(ctx, seed) as c:
            r = await c.run("galera_new_cluster", sudo=True, timeout=START_TIMEOUT)
            if not r.ok:
                j = await c.run("journalctl -u mariadb -n 60 --no-pager -o cat", sudo=True, log=False)
                raise StepFailed(f"{seed['host_name']}: galera_new_cluster 실패 (exit {r.exit_status})", j.stdout[-2500:])
        st = await wait_synced(ctx, seed, 1, 120)
        ctx.data["bootstrapped"] = True
        set_host_state(ctx.db, seed["host_id"], "operational", f"Galera 부트스트랩 (작업 #{ctx.job_id})")
        ctx.result["bootstrap"] = {"node": seed["host_name"], "state_uuid": st.get("wsrep_cluster_state_uuid"),
                                   "gtid_binlog_pos": st.get("gtid_binlog_pos"), "read_only": st.get("read_only")}
        return (f"{seed['host_name']}: Primary size=1 Synced, 클러스터 UUID {st.get('wsrep_cluster_state_uuid')}, "
                f"GTID {st.get('gtid_binlog_pos')}, read_only={st.get('read_only')}")

    async def join(ctx: JobContext):
        ms, seed, joiners = ms_now()
        # joiners receive the seed's mysql schema with SST, so they are reached with the seed's DBOC accounts from now on
        out = {}
        for i, j in enumerate(joiners, 2):
            jj = {**j, "admin_secret_ref": seed["admin_secret_ref"], "monitor_secret_ref": seed["monitor_secret_ref"]}
            t0 = time.time()
            r = await start_member(ctx, jj, i)
            r["seconds"] = round(time.time() - t0, 1)
            out[j["host_name"]] = r
            ctx.log("info", f"{j['host_name']} 합류 {r['seconds']}s, 전송 {r['transfer']['kind']}")
        ctx.result["joins"] = out
        return "; ".join(f"{n}: {x['transfer']['kind'] or '?'} {x['seconds']}s → size {x['status']['wsrep_cluster_size']}" for n, x in out.items())

    async def model(ctx: JobContext):
        ms, seed, joiners = ms_now()
        cid = int(p["cluster_id"])
        with ctx.db.transaction() as db:
            c = db.one("SELECT desired_json, topology FROM clusters WHERE id=?", (cid,))
            d = jloads(c["desired_json"], {}) or {}
            links = db.all("SELECT source_service_id, target_service_id, channel, desired_json FROM replication_links WHERE cluster_id=?", (cid,))
            pre = {"topology": c["topology"], "primary_service_id": d.pop("primary_service_id", None),
                   "primary_history": d.pop("primary_history", None), "last_failover": d.pop("last_failover", None),
                   "links": links, "services": {m["id"]: {"server_id": m["server_id"], "role": m["desired"].get("role"),
                                                          "admin_secret_ref": m["admin_secret_ref"],
                                                          "monitor_secret_ref": m["monitor_secret_ref"]} for m in ms},
                   "backup_dir": bdir, "job": ctx.job_id}
            d.update(topology="galera", pre_galera=pre, galera={
                "cluster_name": p["galera_name"], "seed_service_id": seed["id"], "server_id": int(p["shared_server_id"]),
                "wsrep_gtid_domain_id": int(p["wsrep_gtid_domain_id"]), "sst_method": "mariabackup", "provider": adapter.GALERA_PROVIDER,
                "gcache": adapter.GALERA_GCACHE, "created_job": ctx.job_id, "created_at": time.time(),
                "state_uuid": (ctx.result.get("bootstrap") or {}).get("state_uuid")})
            db.execute("UPDATE clusters SET topology='galera', desired_json=?, observed_json=NULL WHERE id=?", (jdumps(d), cid))
            db.execute("DELETE FROM replication_links WHERE cluster_id=?", (cid,))
            for m in ms:
                dd = dict(m["desired"])
                dd.update(role="galera", status="deployed", local_gtid_domain_id=int(m["server_id"]))
                db.execute("UPDATE services SET desired_json=?, server_id=?, admin_secret_ref=?, monitor_secret_ref=? WHERE id=?",
                           (jdumps(dd), int(p["shared_server_id"]), seed["admin_secret_ref"], seed["monitor_secret_ref"], m["id"]))
        ctx.data["converting"] = ctx.data["frozen"] = False      # converted: nothing after this is undone
        return "topology=galera, 복제 링크 제거(이전 구성 desired.pre_galera에 기록), 계정 참조를 원본 노드 것으로 통일"

    async def verify(ctx: JobContext):
        ms = members(ctx.db, int(p["cluster_id"]))
        v = await verify_cluster(ctx, ms)
        pre = ctx.data.get("pre_checksums") or {}
        cons = v["consistency"]["tables"]
        kept = [t for t in pre if t.split(".")[0] != "dboc_meta"]
        changed = [t for t in kept if t in cons and next(iter(cons[t]["nodes"].values())) != pre[t]]
        missing = [t for t in kept if t not in cons]
        ctx.result["preserved_data"] = {"compared": len(kept), "changed": changed, "missing": missing}
        if changed or missing:
            raise StepFailed(f"전환 전과 사용자 테이블 CHECKSUM이 다릅니다: 변경 {changed}, 없음 {missing}")
        return v["summary"] + f"; 전환 전 사용자 테이블 {len(kept)}개 CHECKSUM 그대로"

    return [Step("freeze", "쓰기 고정·GTID 수렴·전환 전 CHECKSUM", freeze),
            Step("stop_repl", "복제 채널 해제·SST 계정 확인", stop_repl),
            Step("stop_all", "전 노드 정상 종료", stop_all),
            Step("preserve", "데이터 디렉터리·설정 보존 복사", preserve),
            Step("config", "60-dboc.cnf role=galera 기록", config),
            Step("bootstrap", "원본 노드 부트스트랩 (galera_new_cluster)", bootstrap),
            Step("join", "나머지 노드 합류 (SST)", join),
            Step("model", "토폴로지 모델 갱신", model),
            Step("verify", "검증 (멤버십·교차 쓰기·CHECKSUM·전환 전 데이터)", verify, verify=True)]


async def verify_cluster(ctx: JobContext, ms: list[dict]) -> dict:
    sts = {}
    for m in ms:
        sts[m["host_name"]] = await wsrep(ctx, m)
        ctx.log("info", brief(m["host_name"], sts[m["host_name"]]))
    qv = quorum(len(ms), {n: {"status": s} for n, s in sts.items()})
    if qv["verdict"] != "healthy":
        raise StepFailed(f"클러스터 상태 {qv['verdict']}: Primary {qv['primary_members']}, non-Primary {qv['non_primary']}, size {qv['component_size']}/{len(ms)}")
    cw = await cross_write(ctx, ms)
    cons = await galera_consistency(ctx, ms)
    if cons["verdict"] == "mismatch":
        raise StepFailed(f"노드 간 CHECKSUM 불일치: {cons['mismatched']}")
    ctx.result["verified"] = {"quorum": qv, "cross_write": cw, "consistency": cons,
                              "members": {n: {k: s.get(k) for k in ("wsrep_cluster_size", "wsrep_cluster_state_uuid", "wsrep_cluster_conf_id",
                                                                    "wsrep_local_state_comment", "wsrep_last_committed", "gtid_binlog_pos",
                                                                    "read_only", "server_id")} for n, s in sts.items()}}
    return {"quorum": qv, "consistency": cons,
            "summary": (f"{len(ms)}노드 Primary·Synced, UUID {qv['state_uuid']}, 노드별 쓰기가 다른 노드에서 모두 보임, "
                        f"테이블 {cons['checked']}개 CHECKSUM 일치")}


async def _create_failure(ctx: JobContext):
    p = ctx.params
    if ctx.data.get("frozen") and not ctx.data.get("converting"):
        try:
            ms = members(ctx.db, int(p["cluster_id"]))
            seed = next(m for m in ms if m["id"] == int(p["seed_service_id"]))
            await set_writable(ctx, seed, True)
            ctx.log("warn", f"노드 정지 전 {_ended(ctx)} — {seed['host_name']} read_only=OFF 확인 (쓰기 재개). "
                            "복제 채널을 이미 해제했다면 Replica는 복제가 끊긴 상태입니다(데이터는 그대로) — '재합류'로 연결하세요.")
        except StepFailed as e:
            ctx.attention(f"노드 정지 전 {_ended(ctx)} — {seed['host_name']}의 쓰기를 다시 열었는지 확인하지 못했습니다: {e}", _reopen_action(seed["host_name"]))
    elif ctx.data.get("converting"):
        with ctx.db.transaction() as db:
            for m in members(ctx.db, int(p["cluster_id"])):
                db.execute("UPDATE services SET desired_json=json_set(COALESCE(desired_json,'{}'), '$.status', 'deployed') WHERE id=?", (m["id"],))
        ctx.log("error", f"노드 정지 이후 단계에서 {_ended(ctx)} — 자동으로 되돌리지 않습니다. 각 노드의 보존 복사본"
                         f"({adapter.DBOC_BACKUP_DIR}/pre-galera-*)과 VM 스냅샷으로 복원하거나 실패 원인을 고친 뒤 'Galera 복구'를 검토하세요.")


def _create_interrupted(db, job: dict, started: set[str]):
    if "freeze" not in started or "model" in started:
        return None
    if "stop_all" in started:
        return ("Galera 전환이 노드 정지 이후에 멈췄습니다 — 자동으로 되돌리지 않습니다.",
                f"각 노드의 보존 복사본({adapter.DBOC_BACKUP_DIR}/pre-galera-*)과 노드 상태를 확인한 뒤 복원하거나 'Galera 복구'를 검토하세요.")
    seed = db.one("SELECT h.name FROM services s JOIN hosts h ON h.id=s.host_id WHERE s.id=?", (int(job["params"]["seed_service_id"]),))["name"]
    return f"Galera 전환이 노드 정지 전에 멈췄습니다 — 원본 {seed}의 쓰기가 멈춘 채일 수 있습니다.", _reopen_action(seed)


GALERA_CREATE = JobDefinition(
    type="galera-create", plan=_create_plan, steps=_create_steps,
    title=lambda ctx: f"Galera 전환: {ctx.params.get('cluster_name')} (원본 {ctx.host['name'] if ctx.host else '?'})",
    risk="high", requires_approval=True, changes_remote=True, on_failure=_create_failure, on_interrupted=_create_interrupted,
)


# =============================================================================================
# galera-recover (quorum loss / full shutdown)
# =============================================================================================

def _known_seqno(g: dict | None) -> bool:
    return bool(g) and g.get("seqno") is not None and g["seqno"] >= 0


def galera_cluster(ctx: JobContext) -> tuple[dict, list[dict]]:
    cl = cluster_row(ctx.db, int(ctx.params.get("cluster_id") or 0))
    if cl["topology"] != "galera":
        raise PlanBlocked("Galera 클러스터가 아닙니다.")
    return cl, members(ctx.db, cl["id"])


def _obs_table(obs: list[dict]) -> list[dict]:
    return [{"node": o["name"], "reachable": o["reachable"], "running": o["running"], "error": o["error"],
             "status": {k: (o["status"] or {}).get(k) for k in ("wsrep_cluster_status", "wsrep_cluster_size", "wsrep_local_state_comment",
                                                                "wsrep_last_committed", "wsrep_cluster_state_uuid")} if o["status"] else None,
             "grastate": o["grastate"], "recovered": o["recovered"]} for o in obs]


async def _recover_plan(ctx: JobContext) -> dict:
    cl, ms = galera_cluster(ctx)
    obs = await observe_members(ctx, ms, recover=False)
    dec = choose_recovery(obs)
    unknown = [o["name"] for o in obs if o["reachable"] and not o["running"] and not _known_seqno(o["grastate"])]
    if dec["mode"] == "none":
        raise PlanBlocked("Primary Component가 살아 있습니다", dec["reasons"])
    unreachable = [o for o in obs if not o["reachable"]]
    if unreachable:
        raise PlanBlocked("관측되지 않은 구성원이 있어 복구하지 않습니다 (split-brain 방지)",
                          [f"{o['name']}: {o['error']}" for o in unreachable])
    if dec["mode"] == "blocked" and not unknown:
        raise PlanBlocked("자동 복구 조건 불충족", dec["reasons"])
    by = {m["host_name"]: m for m in ms}
    tentative = dec["node"] or next((o["name"] for o in obs if o["running"]), None) or ms[0]["host_name"]
    ctx.host = host_row(ctx.db, by[tentative]["host_id"])
    ctx.params.update(host_id=ctx.host["id"], cluster_name=cl["name"], planned_mode=dec["mode"], planned_node=dec["node"])
    rule = ("실행 중인 구성원이 있으면: 그중 wsrep_last_committed가 가장 큰 노드에 pc.bootstrap(11.8: wsrep_provider_pc_bootstrap=ON) (정지 노드가 더 앞서 있으면 중단). "
            "모두 정지면: grastate.dat seqno(−1이면 mariadbd --wsrep-recover로 복구한 위치)가 가장 큰 노드 하나만 galera_new_cluster, "
            "동률이면 safe_to_bootstrap=1인 노드.")
    return {
        "summary": f"{cl['name']}: Primary Component 복구 — " + {
            "pc_bootstrap": f"{dec['node']}에 pc.bootstrap=YES", "new_cluster": f"{dec['node']}에서 새 Primary 부트스트랩",
            "blocked": "정지 노드 위치 복구 후 결정"}[dec["mode"]],
        "observed": _obs_table(obs),
        "rule": rule,
        "decision": {"mode": dec["mode"], "node": dec["node"], "positions": dec["positions"], "pending": unknown,
                     "note": ("위치를 모르는 정지 노드가 있어 1단계에서 galera_recovery(mariadbd --wsrep-recover: InnoDB 크래시 복구만, "
                              "클러스터 합류 없음)로 위치를 읽은 뒤 위 규칙으로 최종 결정합니다. 승인 확인 이름은 잠정 선택 노드입니다.")
                     if unknown else None},
        "changes": [{"kind": "positions", "detail": "정지 노드 위치 확인 (필요 시 --wsrep-recover)"},
                    {"kind": "bootstrap", "detail": "pc.bootstrap=YES 또는 safe_to_bootstrap 확인/설정 후 galera_new_cluster (선택 노드 하나만)"},
                    {"kind": "start", "detail": "나머지 정지 노드를 한 대씩 시작 → IST/SST → Synced 대기"},
                    {"kind": "verify", "detail": "전 노드 Primary·Synced·같은 UUID, 교차 쓰기, CHECKSUM"}],
        "data_impact": "가장 앞선 노드를 기준으로 합니다. 뒤처진 노드는 IST/SST로 따라잡습니다. 데이터 삭제 없음 (SST 대상 노드의 기존 파일은 SST가 교체).",
        "risk_note": "모든 구성원을 관측한 경우에만 실행합니다. 관측 불가 노드가 있으면 거부합니다(다른 쪽 Primary 가능성).",
    }


def _recover_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params

    async def positions(ctx: JobContext):
        cl, ms = galera_cluster(ctx)
        obs = await observe_members(ctx, ms, recover=True)
        dec = choose_recovery(obs)
        ctx.result["observed"] = _obs_table(obs)
        ctx.result["decision"] = {k: dec.get(k) for k in ("mode", "node", "positions", "reasons", "tie")}
        if dec["mode"] in ("blocked", "none"):
            raise StepFailed("복구 조건 불충족: " + "; ".join(dec["reasons"]))
        ctx.data["decision"] = dec
        changed = p.get("planned_node") and dec["node"] != p.get("planned_node")
        return (f"{dec['mode']} on {dec['node']} — 위치 " + ", ".join(f"{n}={v['seqno']}({v['source']})" for n, v in dec["positions"].items())
                + (f" (계획 시 잠정 {p.get('planned_node')} → 위치 복구 후 {dec['node']})" if changed else ""))

    async def bootstrap(ctx: JobContext):
        cl, ms = galera_cluster(ctx)
        dec = ctx.data["decision"]
        m = next(x for x in ms if x["host_name"] == dec["node"])
        if dec["mode"] == "pc_bootstrap":
            st = await wsrep(ctx, m)
            if st.get("wsrep_cluster_status") == "Primary":
                return f"{m['host_name']}: 이미 Primary (다른 경로로 복구됨)"
            # With the wsrep_provider plugin (MariaDB 11.4.13+/11.8.9+) wsrep_provider_options is frozen at runtime (error 1210);
            # each dynamic option is its own variable. Older servers only have the options string.
            has = await admin(ctx, m, "SHOW GLOBAL VARIABLES LIKE 'wsrep_provider_pc_bootstrap'", log=False)
            stmt = ("SET GLOBAL wsrep_provider_pc_bootstrap=ON" if has[0].rows
                    else "SET GLOBAL wsrep_provider_options='pc.bootstrap=YES'")
            await admin(ctx, m, stmt)
            st = await wait_synced(ctx, m, None, 60)
            ctx.result["bootstrap"] = {"mode": "pc_bootstrap", "node": m["host_name"], "size": st.get("wsrep_cluster_size")}
            return f"{m['host_name']}: {stmt.removeprefix('SET GLOBAL ')} → Primary size={st.get('wsrep_cluster_size')}"
        async with await node_ssh(ctx, m) as c:
            g = parse_grastate((await c.run(f"{adapter.AS_MYSQL} cat {GRASTATE}", sudo=True, log=False)).stdout) or {}
            if g.get("safe_to_bootstrap") != 1:
                ts = time.strftime("%Y%m%d-%H%M%S")
                r = await c.run(f"set -e; install -d -m 0700 {adapter.DBOC_BACKUP_DIR}; {adapter.AS_MYSQL} cat {GRASTATE} > {adapter.DBOC_BACKUP_DIR}/grastate.dat.{ts}; "
                                f"{adapter.AS_MYSQL} sed -i 's/^safe_to_bootstrap: *0/safe_to_bootstrap: 1/' {GRASTATE}; {adapter.AS_MYSQL} grep safe_to_bootstrap {GRASTATE}", sudo=True)
                if not r.ok or "safe_to_bootstrap: 1" not in r.stdout:
                    raise StepFailed(f"{m['host_name']}: safe_to_bootstrap 설정 실패", r.stderr)
                ctx.log("warn", f"{m['host_name']}: safe_to_bootstrap 0→1 (가장 앞선 위치로 판정됨, 원본 {adapter.DBOC_BACKUP_DIR}/grastate.dat.{ts})")
            r = await c.run("galera_new_cluster", sudo=True, timeout=START_TIMEOUT)
            if not r.ok:
                j = await c.run("journalctl -u mariadb -n 60 --no-pager -o cat", sudo=True, log=False)
                raise StepFailed(f"{m['host_name']}: galera_new_cluster 실패", j.stdout[-2500:])
        st = await wait_synced(ctx, m, 1, 120)
        set_host_state(ctx.db, m["host_id"], "operational", f"Galera 부트스트랩 (작업 #{ctx.job_id})")
        ctx.result["bootstrap"] = {"mode": "new_cluster", "node": m["host_name"], "state_uuid": st.get("wsrep_cluster_state_uuid"),
                                   "last_committed": st.get("wsrep_last_committed")}
        return f"{m['host_name']}: galera_new_cluster → Primary size=1, last_committed {st.get('wsrep_last_committed')}"

    async def start_rest(ctx: JobContext):
        cl, ms = galera_cluster(ctx)
        out = {}
        for m in ms:
            async with await node_ssh(ctx, m) as c:
                active = (await systemd_state(c)).get("ActiveState") == "active"
            if active:
                st = await wait_synced(ctx, m, None, 90)
                set_host_state(ctx.db, m["host_id"], "operational", f"Galera Primary 복귀 (작업 #{ctx.job_id})")
                out[m["host_name"]] = {"transfer": {"kind": "already-running"}, "status": {"wsrep_cluster_size": st.get("wsrep_cluster_size")}}
                continue
            out[m["host_name"]] = await start_member(ctx, m, None)
        ctx.result["starts"] = out
        return "; ".join(f"{n}: {x['transfer']['kind'] or '?'}" for n, x in out.items())

    async def verify(ctx: JobContext):
        cl, ms = galera_cluster(ctx)
        _record_event(ctx, cl["id"], "recover", f"작업 #{ctx.job_id}: {ctx.data['decision']['mode']} on {ctx.data['decision']['node']}")
        return (await verify_cluster(ctx, ms))["summary"]

    return [Step("positions", "구성원 상태·위치 확인 및 결정", positions),
            Step("bootstrap", "Primary Component 복구", bootstrap),
            Step("start", "나머지 구성원 기동·합류", start_rest),
            Step("verify", "검증 (멤버십·교차 쓰기·CHECKSUM)", verify, verify=True)]


def _record_event(ctx: JobContext, cid: int, kind: str, text: str):
    with ctx.db.transaction() as db:
        c = db.one("SELECT desired_json FROM clusters WHERE id=?", (cid,))
        d = jloads(c["desired_json"], {}) or {}
        g = d.setdefault("galera", {})
        ev = g.setdefault("history", [])
        ev.append({"ts": time.time(), "kind": kind, "text": text, "job": ctx.job_id})
        g["history"] = ev[-30:]
        db.execute("UPDATE clusters SET desired_json=? WHERE id=?", (jdumps(d), cid))


GALERA_RECOVER = JobDefinition(
    type="galera-recover", plan=_recover_plan, steps=_recover_steps,
    title=lambda ctx: f"Galera 복구(부트스트랩): {ctx.params.get('cluster_name')}",
    risk="high", requires_approval=True, changes_remote=True,
)


# =============================================================================================
# galera-resync (forced SST of one member)
# =============================================================================================

async def _resync_plan(ctx: JobContext) -> dict:
    cl, ms = galera_cluster(ctx)
    m = next((x for x in ms if x["id"] == int(ctx.params.get("service_id") or 0)), None)
    if not m:
        raise PlanBlocked("구성원을 선택하세요")
    others = [x for x in ms if x["id"] != m["id"]]
    healthy = []
    for o in others:
        st, err = await try_wsrep(ctx, o)
        if st and node_healthy(st):
            healthy.append(o["host_name"])
    if len(healthy) != len(others):
        raise PlanBlocked(f"다른 구성원 중 Primary·Synced는 {healthy or '없음'} — 나머지 구성원이 모두 정상일 때만 강제 SST를 합니다 "
                          "(donor 확보와 대상 노드 이탈 후 쿼럼 유지)")
    ctx.host = host_row(ctx.db, m["host_id"])
    ctx.params.update(host_id=m["host_id"], cluster_name=cl["name"], node=m["host_name"])
    return {"summary": f"{m['host_name']}: 강제 SST (데이터 디렉터리를 비우고 donor에서 전체 복사)",
            "donors": healthy,
            "changes": [{"kind": "stop", "detail": f"{m['host_name']}: 정상 종료 (클러스터에서 정상 이탈 — 남은 노드 쿼럼 유지)"},
                        {"kind": "preserve", "detail": f"{DATADIR}를 {adapter.DBOC_BACKUP_DIR}/resync-<시각>/mysql 로 이동 (삭제하지 않음), 빈 디렉터리 생성"},
                        {"kind": "start", "detail": "systemctl start → donor에서 SST(mariadb-backup) → Synced"},
                        {"kind": "verify", "detail": "전송 종류가 SST인지 로그로 확인, 전 노드 CHECKSUM"}],
            "data_impact": f"{m['host_name']}의 로컬 데이터는 클러스터 데이터로 교체됩니다 (이전 디렉터리는 보존).",
            "downtime": f"{m['host_name']}만 SST 동안 사용 불가. 나머지 노드는 계속 쓰기 가능(donor는 잠시 DONOR/DESYNCED)."}


def _resync_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params
    ts = time.strftime("%Y%m%d-%H%M%S")
    dest = f"{adapter.DBOC_BACKUP_DIR}/resync-{ts}"

    def target():
        cl, ms = galera_cluster(ctx)
        return ms, next(x for x in ms if x["id"] == int(p["service_id"]))

    async def stop(ctx: JobContext):
        ms, m = target()
        return await stop_member(ctx, m)

    async def preserve(ctx: JobContext):
        ms, m = target()
        async with await node_ssh(ctx, m) as c:
            if (await systemd_state(c)).get("ActiveState") == "active":
                raise StepFailed("서비스가 다시 실행 중입니다 — 데이터 디렉터리를 옮기지 않습니다")
            r = await c.run(f"set -e; install -d -m 0700 {q(dest)}; mv {DATADIR} {q(dest)}/mysql; "
                            f"install -d -o mysql -g mysql -m 0755 {DATADIR}; du -sb {q(dest)}/mysql | cut -f1", sudo=True, timeout=600)
            if not r.ok:
                raise StepFailed("데이터 디렉터리 이동 실패", r.stderr)
        ctx.result["preserved"] = dest + "/mysql"
        return f"{DATADIR} → {dest}/mysql ({int(r.stdout.split()[-1]) >> 20}MiB 보존), 빈 {DATADIR} 생성"

    async def start(ctx: JobContext):
        ms, m = target()
        r = await start_member(ctx, m, len(ms))
        ctx.result["join"] = r
        if r["transfer"]["kind"] != "SST":
            raise StepFailed(f"전송 종류가 SST가 아닙니다: {r['transfer']['kind']}")
        return f"SST 완료 (donor {r['transfer']['donor'] or '로그에서 확인 못함'}), size {r['status']['wsrep_cluster_size']}"

    async def verify(ctx: JobContext):
        cl, ms = galera_cluster(ctx)
        _record_event(ctx, cl["id"], "resync", f"작업 #{ctx.job_id}: {p['node']} 강제 SST")
        return (await verify_cluster(ctx, ms))["summary"]

    return [Step("stop", "대상 노드 정상 종료", stop), Step("preserve", "데이터 디렉터리 보존 이동", preserve),
            Step("start", "기동·SST·Synced", start), Step("verify", "검증", verify, verify=True)]


GALERA_RESYNC = JobDefinition(
    type="galera-resync", plan=_resync_plan, steps=_resync_steps,
    title=lambda ctx: f"Galera 강제 SST: {ctx.params.get('node')}",
    risk="high", requires_approval=True, changes_remote=True,
)


# =============================================================================================
# galera-check (read-mostly: writes only DBOC's own dboc_meta rows)
# =============================================================================================

async def _check_plan(ctx: JobContext) -> dict:
    cl, ms = galera_cluster(ctx)
    ctx.params["cluster_name"] = cl["name"]
    conflict = bool(ctx.params.get("conflict"))
    return {"summary": f"{cl['name']}: 멤버십·쿼럼·교차 쓰기·CHECKSUM" + (" + 동시 쓰기 충돌 시험" if conflict else ""),
            "method": "각 노드 wsrep 상태 → 노드마다 dboc_meta.deploy_check에 한 행 쓰고 다른 노드에서 wsrep_sync_wait=1로 읽기 → "
                      "전 노드 CHECKSUM TABLE(wsrep_sync_wait=1)" + (
                          " → 두 노드에서 dboc_meta.galera_probe의 같은 행을 동시에 수정: 먼저 커밋한 쪽이 이기고 다른 쪽 COMMIT은 1213" if conflict else ""),
            "data_impact": "사용자 데이터 변경 없음. DBOC 메타 스키마(dboc_meta)에만 기록."}


def _check_steps(ctx: JobContext) -> list[Step]:
    async def verify(ctx: JobContext):
        cl, ms = galera_cluster(ctx)
        return (await verify_cluster(ctx, ms))["summary"]

    async def conflict(ctx: JobContext):
        cl, ms = galera_cluster(ctx)
        r = await conflict_probe(ctx, ms[0], ms[1])
        ctx.result["conflict"] = r
        if not r["expected"]:
            raise StepFailed(f"충돌 결과가 예상과 다릅니다: {r}")
        _record_event(ctx, cl["id"], "conflict-test", f"작업 #{ctx.job_id}: {r['first_committer']} 커밋 승, {r['aborted']} COMMIT 1213")
        return (f"{r['first_committer']} 먼저 커밋 → {r['aborted']}의 COMMIT {r['a_commit']}; 최종 값 전 노드 {r['final']}; "
                f"카운터 증가 {r['counters_delta']}")

    steps = [Step("verify", "멤버십·교차 쓰기·CHECKSUM", verify, verify=not ctx.params.get("conflict"))]
    if ctx.params.get("conflict"):
        steps.append(Step("conflict", "동시 쓰기 충돌 시험", conflict, verify=True))
    return steps


GALERA_CHECK = JobDefinition(
    type="galera-check", plan=_check_plan, steps=_check_steps,
    title=lambda ctx: f"Galera 점검{' + 충돌 시험' if ctx.params.get('conflict') else ''}: {ctx.params.get('cluster_name')}",
    risk="low", requires_approval=False, changes_remote=False,
)


# =============================================================================================
# galera-revert (back to the preserved pre-Galera replication state)
# =============================================================================================

async def _revert_plan(ctx: JobContext) -> dict:
    cl, ms = galera_cluster(ctx)
    pre = cl["desired"].get("pre_galera")
    if not pre or pre.get("topology") != "replication" or not pre.get("backup_dir"):
        raise PlanBlocked("이 Galera 클러스터에는 전환 전 복제 구성 기록(pre_galera)이 없습니다 — 되돌릴 기준이 없습니다")
    bdir = pre["backup_dir"]
    reasons, sizes = [], {}
    for m in ms:
        try:
            async with await node_ssh(ctx, m) as c:
                r = await c.run(f"test -d {q(bdir)}/mysql && test -f {q(bdir)}/60-dboc.cnf && du -sb {q(bdir)}/mysql | cut -f1; "
                                f"df -B1 --output=avail /var/lib | tail -1", sudo=True, log=False)
        except Exception as e:
            reasons.append(f"{m['host_name']}: SSH 실패 — {e}")
            continue
        parts = r.stdout.split()
        if len(parts) < 2:
            reasons.append(f"{m['host_name']}: 보존 복사본 {bdir}/mysql 또는 60-dboc.cnf가 없습니다")
            continue
        sizes[m["host_name"]] = int(parts[0])
        if int(parts[1]) < int(parts[0]) + (1 << 30):
            reasons.append(f"{m['host_name']}: 복원용 여유 공간 부족")
    if reasons:
        raise PlanBlocked("되돌리기 사전 점검 실패", reasons)
    prim = next(m for m in ms if m["id"] == pre["primary_service_id"])
    ctx.host = host_row(ctx.db, prim["host_id"])
    ctx.params.update(host_id=prim["host_id"], cluster_name=cl["name"])
    reps = [m for m in ms if m["id"] != prim["id"]]
    return {
        "summary": f"{cl['name']}: Galera → 전환 전 복제 구성으로 되돌리기 (Primary {prim['host_name']}, Replica {', '.join(r['host_name'] for r in reps)})",
        "source": {"backup_dir": bdir, "sizes": sizes, "converted_by_job": pre.get("job")},
        "changes": [{"kind": "stop", "detail": "전 노드 정상 종료"},
                    {"kind": "preserve", "detail": f"현재(Galera) {DATADIR}를 {adapter.DBOC_BACKUP_DIR}/galera-<시각>/mysql로 이동해 보관 (삭제 없음)"},
                    {"kind": "restore", "detail": f"{bdir}/mysql와 60-dboc.cnf를 원래 위치로 복사"},
                    {"kind": "start", "detail": f"{prim['host_name']} 기동 → Replica 기동 → CHANGE MASTER(GTID slave_pos, TLS) → START SLAVE"},
                    {"kind": "model", "detail": "DBOC 모델을 전환 전 값(Primary·Replica 역할, server_id, 계정 참조, 복제 링크)으로 복원"},
                    {"kind": "verify", "detail": "Primary 쓰기 → Replica GTID 도달, errant 없음, read_only, 전환 전 CHECKSUM 대조"}],
        "data_impact": ("데이터가 Galera 전환 직전 시점으로 돌아갑니다. Galera 기간에 쓴 내용은 현재 데이터 디렉터리와 함께 "
                        f"{adapter.DBOC_BACKUP_DIR}/galera-<시각>/에 보관되며 복제 클러스터에는 들어가지 않습니다."),
        "downtime": "전 노드 정지부터 Primary 기동까지 (수 분).",
        **_access_layer(ctx, cl, "replication"),
    }


def _revert_steps(ctx: JobContext) -> list[Step]:
    p = ctx.params
    ts = time.strftime("%Y%m%d-%H%M%S")
    keep = f"{adapter.DBOC_BACKUP_DIR}/galera-{ts}"

    def state():
        cl, ms = galera_cluster(ctx) if ctx.data.get("model_done") is None else (cluster_row(ctx.db, int(p["cluster_id"])), members(ctx.db, int(p["cluster_id"])))
        pre = ctx.data.setdefault("pre", cl["desired"].get("pre_galera"))
        prim = next(m for m in ms if m["id"] == pre["primary_service_id"])
        return ms, pre, prim, [m for m in ms if m["id"] != prim["id"]]

    async def stop(ctx: JobContext):
        ms, pre, prim, reps = state()
        with ctx.db.transaction() as db:
            for m in ms:
                db.execute("UPDATE services SET desired_json=json_set(COALESCE(desired_json,'{}'), '$.status', 'converting') WHERE id=?", (m["id"],))
        return "; ".join([await stop_member(ctx, m) for m in reps + [prim]])

    async def restore(ctx: JobContext):
        ms, pre, prim, reps = state()
        bdir = pre["backup_dir"]
        out = []
        for m in ms:
            async with await node_ssh(ctx, m) as c:
                if (await systemd_state(c)).get("ActiveState") == "active":
                    raise StepFailed(f"{m['host_name']}: 서비스가 실행 중 — 데이터 디렉터리를 바꾸지 않습니다")
                r = await c.run(f"set -e; install -d -m 0700 {q(keep)}; mv {DATADIR} {q(keep)}/mysql; cp -p {adapter.DBOC_CNF} {q(keep)}/60-dboc.cnf; "
                                f"cp -a {q(bdir)}/mysql {DATADIR}; cp -p {q(bdir)}/60-dboc.cnf {adapter.DBOC_CNF}; "
                                f"grep -cE '^wsrep_on' {adapter.DBOC_CNF} || true", sudo=True, timeout=1800)
                if not r.ok:
                    raise StepFailed(f"{m['host_name']}: 복원 실패", r.stderr)
                out.append(m["host_name"])
        ctx.result["galera_kept"] = keep
        return f"{', '.join(out)}: 전환 전 데이터·설정 복원, Galera 데이터는 {keep}에 보관"

    async def model(ctx: JobContext):
        ms, pre, prim, reps = state()
        cid = int(p["cluster_id"])
        with ctx.db.transaction() as db:
            c = db.one("SELECT desired_json FROM clusters WHERE id=?", (cid,))
            d = jloads(c["desired_json"], {}) or {}
            g = d.pop("galera", None)
            d.pop("pre_galera", None)
            d.update(topology="replication", primary_service_id=pre["primary_service_id"])
            for k in ("primary_history", "last_failover"):
                if pre.get(k) is not None:
                    d[k] = pre[k]
            hist = d.setdefault("galera_history", [])
            hist.append({"galera": g, "reverted_job": ctx.job_id, "reverted_at": time.time(), "galera_data_kept": keep})
            db.execute("UPDATE clusters SET topology='replication', desired_json=?, observed_json=NULL WHERE id=?", (jdumps(d), cid))
            for sid, sv in pre["services"].items():
                row = db.one("SELECT desired_json FROM services WHERE id=?", (int(sid),))
                dd = jloads(row["desired_json"], {}) or {}
                dd.pop("local_gtid_domain_id", None)
                dd.update(role=sv["role"], status="deployed")
                db.execute("UPDATE services SET desired_json=?, server_id=?, admin_secret_ref=?, monitor_secret_ref=? WHERE id=?",
                           (jdumps(dd), sv["server_id"], sv["admin_secret_ref"], sv["monitor_secret_ref"], int(sid)))
            db.execute("DELETE FROM replication_links WHERE cluster_id=?", (cid,))
            for l in pre["links"]:
                db.execute("INSERT INTO replication_links(cluster_id, source_service_id, target_service_id, channel, desired_json) VALUES (?,?,?,?,?)",
                           (cid, l["source_service_id"], l["target_service_id"], l["channel"], l["desired_json"]))
        ctx.data["model_done"] = True
        return "topology=replication, 역할·server_id·계정 참조·복제 링크를 전환 전 값으로 복원"

    async def start(ctx: JobContext):
        from .replication import point_to, node_status
        ms, pre, prim, reps = state()
        out = []
        for m in [prim] + reps:
            async with await node_ssh(ctx, m) as c:
                r = await c.run("systemctl start mariadb", sudo=True, timeout=600)
                if not r.ok:
                    j = await c.run("journalctl -u mariadb -n 60 --no-pager -o cat", sudo=True, log=False)
                    raise StepFailed(f"{m['host_name']}: 기동 실패", j.stdout[-2500:])
            for _ in range(30):
                try:
                    st = await node_status(ctx, m)
                    break
                except StepFailed:
                    await asyncio.sleep(2)
            else:
                raise StepFailed(f"{m['host_name']}: SQL 응답 없음")
            if m["id"] != prim["id"]:
                st = await point_to(ctx, m, prim, slave_pos=None)
                out.append(f"{m['host_name']}: IO/SQL {st['io']}/{st['sql']} slave_pos {st['gtid_slave_pos']}")
            else:
                out.append(f"{m['host_name']}: Primary read_only={st['read_only']} binlog {st['gtid_binlog_pos']}")
            set_host_state(ctx.db, m["host_id"], "operational", f"복제 구성 복원 (작업 #{ctx.job_id})")
        with ctx.db.transaction() as db:
            for m in ms:
                db.execute("UPDATE services SET desired_json=json_set(COALESCE(desired_json,'{}'), '$.status', 'deployed') WHERE id=?", (m["id"],))
        return "; ".join(out)

    async def verify(ctx: JobContext):
        from .replication import _verify_cluster
        return await _verify_cluster(ctx, int(p["cluster_id"]))

    return [Step("stop", "전 노드 정상 종료", stop), Step("restore", "전환 전 데이터·설정 복원 (Galera 데이터 보관)", restore),
            Step("model", "토폴로지 모델 복원", model), Step("start", "기동·복제 재연결", start),
            Step("verify", "검증 (쓰기→Replica 도달·errant·read_only)", verify, verify=True)]


GALERA_REVERT = JobDefinition(
    type="galera-revert", plan=_revert_plan, steps=_revert_steps,
    title=lambda ctx: f"Galera → 복제 구성 되돌리기: {ctx.params.get('cluster_name')}",
    risk="high", requires_approval=True, changes_remote=True,
)

JOBS = (GALERA_CREATE, GALERA_RECOVER, GALERA_RESYNC, GALERA_CHECK, GALERA_REVERT)
