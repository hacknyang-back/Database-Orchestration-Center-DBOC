"""MariaDB systemd service control (design §7.6): state check → action (only if needed) → verify."""
from __future__ import annotations

import asyncio
import json
import re
import time

from ..db import jdumps
from ..inventory import set_host_state
from ..jobs import JobContext, JobDefinition, PlanBlocked, Step, StepFailed
from ..sqlexec import SQLError, query
from ..ssh import SSHError
from . import adapter

ACTIONS = {"start": "시작", "stop": "중지", "restart": "재시작", "crash": "장애 주입(kill -9)",
           "crash-hold": "장애 주입 후 정지 유지(kill -9, 자동 재시작 취소)"}


def _service(ctx: JobContext) -> dict:
    s = ctx.db.one("SELECT * FROM services WHERE host_id=? AND kind='mariadb'", (ctx.host["id"],))
    if not s:
        raise PlanBlocked("이 호스트에 등록된 MariaDB 서비스가 없습니다.")
    return s


async def _systemd_state(ssh) -> dict:
    r = await ssh.run("systemctl show mariadb -p ActiveState -p SubState -p MainPID -p ActiveEnterTimestamp -p NRestarts",
                      log=False)
    st = dict(l.split("=", 1) for l in r.stdout.splitlines() if "=" in l)
    return st


async def sql_ping(ctx: JobContext, svc: dict, attempts: int = 20) -> dict:
    pw = ctx.secrets.get(svc["monitor_secret_ref"])
    last = None
    for _ in range(attempts):
        try:
            r = await query(ctx.host["address"], svc["port"], svc["monitor_user"], pw,
                            "SELECT VERSION(), (SELECT VARIABLE_VALUE FROM information_schema.GLOBAL_STATUS "
                            "WHERE VARIABLE_NAME='UPTIME')", timeout=3)
            return {"version": r.rows[0][0], "uptime": int(r.rows[0][1])}
        except SQLError as e:
            last = e
            await asyncio.sleep(1.5)
    raise StepFailed(f"SQL 응답 없음: {last}")


def _fenced(role: str | None, host: dict) -> bool:
    """A failover without a known result marks the host of a server that is still the recorded primary: starting it is one way out then."""
    return role == "fenced" or (host.get("state") == "fenced" and not (role == "primary" and (host.get("state_reason") or "").startswith("Failover #")))


async def _starts_open(ctx: JobContext) -> str | None:
    """Why this server would start accepting writes. Not known is not closed; the last line in the file counts, as for MariaDB."""
    from .replication import _ON, _READ_ONLY
    try:
        r = await (await ctx.ssh()).run(f"cat {adapter.DBOC_CNF}", sudo=True, log=False)
        return None if _READ_ONLY.findall(r.stdout.lower())[-1:] in _ON else "에 read_only = ON이 없어 쓰기 가능으로 시작합니다"
    except Exception as e:  # noqa: BLE001
        return f"을 읽지 못해 읽기 전용으로 시작하는지 알 수 없습니다({e})"


async def _plan(ctx: JobContext) -> dict:
    action = ctx.params.get("action")
    if action not in ACTIONS:
        raise PlanBlocked("action은 start|stop|restart|crash|crash-hold")
    svc = _service(ctx)
    ctx.params["service_id"] = svc["id"]      # the service this plan was made for: create()/approve() verify it still exists, act re-checks it
    if action in ("crash", "crash-hold") and not ctx.host.get("lab_safe"):
        raise PlanBlocked("장애 주입은 '실습 안전(lab-safe)'으로 지정한 서버에서만 허용합니다 (설계 §12.1 실습 격리).")
    role = (json.loads(svc["desired_json"] or "{}") or {}).get("role")
    if _fenced(role, ctx.host) and action in ("start", "restart"):
        # a plain start would bring an ex-primary back with no replication and clear the fence (verify sets operational)
        raise PlanBlocked("Failover로 격리된 노드입니다. 서비스 시작이 아니라 클러스터의 '재합류' 작업을 사용하세요 "
                          "(GTID 이력을 비교한 뒤 Replica로 기동·연결합니다).")
    notes = []
    if role == "primary" and action in ("stop", "crash"):
        notes.append("이 노드는 복제 클러스터의 Primary입니다. 중지 동안 클러스터 쓰기가 멈추고 Replica IO 스레드가 재연결을 시도합니다. "
                     "자동 Failover는 하지 않습니다(L1) — 장시간 장애면 클러스터 화면에서 Failover 계획을 검토하세요.")
    if role == "primary" and action in ("start", "restart"):
        from .replication import before_opening, closed_by_switchover, loose_candidate, members, open_action
        ctx.data["doubt"] = loose_candidate(ctx.db, svc["cluster_id"])
        todo = open_action(ctx.db, svc["cluster_id"])
        if why := await before_opening(ctx, svc["cluster_id"], svc["id"]):
            raise PlanBlocked("다른 서버가 쓰기를 받고 있어 이 Primary를 시작하지 않습니다.", why + ([todo] if todo else []))
        try:
            if await closed_by_switchover(ctx, next(m for m in members(ctx.db, svc["cluster_id"]) if m["id"] == svc["id"])):
                notes.append(f"교대나 Failover 작업이 이 서버의 {adapter.DBOC_CNF}에 적은 read_only = ON이 남아 있습니다. 다시 시작한 뒤 다른 쓰기 노드가 없으면 쓰기를 열고 그 줄을 지웁니다.")
        except (StepFailed, SSHError):
            pass                    # the job needs the same connection and says so
        if todo:
            notes.append(f"끝나지 않은 작업이 이 클러스터에 할 일을 남겼습니다. 이 Primary를 다시 시작하면 쓰기가 열릴 수 있으니 그 순서를 먼저 확인하세요: {todo}")
    if role == "replica" and action in ("start", "restart"):
        why = await _starts_open(ctx)
        ctx.params["starts_open"] = bool(why)
        if why:                     # opened by a promotion that was never recorded: it would start next to the recorded primary
            ctx.data["doubt"] = True
            notes.append(f"이 서버의 {adapter.DBOC_CNF}{why} — 지금 Primary가 쓰기를 받고 있으면 쓰기 노드가 둘이 됩니다. Replica로 쓰려면 시작하지 말고 '재합류'를 실행하세요.")
    if role == "replica" and action in ("stop", "crash", "restart"):
        notes.append("Replica입니다. 기동 후 relay_log_recovery=ON으로 relay log를 다시 받아 GTID(slave_pos)에서 이어갑니다.")
    if svc["mode"] != "managed":
        raise PlanBlocked("관찰 전용(Import) 서비스는 변경할 수 없습니다. 관리 모드 전환이 필요합니다(향후 기능).")
    if role == "galera":
        notes += await _galera_notes(ctx, svc, action)
    elif action == "crash-hold":
        raise PlanBlocked("정지 유지 장애 주입은 Galera 구성원에서만 제공합니다 (쿼럼·복구 실습용).")
    impact = {
        "start": "서비스가 시작됩니다. 데이터 영향 없음.",
        "stop": "정상 종료(clean shutdown). 중지 동안 이 노드의 모든 DB 연결이 끊기고 새 연결이 거부됩니다. 데이터는 보존됩니다.",
        "restart": "정상 종료 후 재기동. 수 초간 연결이 끊깁니다. 데이터는 보존됩니다.",
        "crash": "mariadbd를 SIGKILL로 강제 종료합니다(비정상 종료 재현). systemd Restart=on-abnormal이면 자동 재기동되고 "
                 "InnoDB 크래시 복구를 거칩니다. 커밋된 데이터는 InnoDB 로그로 보존됩니다.",
        "crash-hold": "mariadbd를 SIGKILL로 강제 종료하고 systemd 자동 재시작을 취소해 정지 상태로 둡니다(노드 장애 지속 재현). "
                      "grastate.dat seqno는 -1로 남아 다음 기동 때 위치 복구(--wsrep-recover)를 거칩니다.",
    }[action]
    return {"summary": f"{ctx.host['name']} MariaDB 서비스 {ACTIONS[action]}",
            "changes": [{"kind": "systemd", "detail": f"systemctl {action} mariadb"}],
            "data_impact": "없음 (데이터 디렉터리 변경 없음)", "downtime": impact, "notes": notes}


def _galera_member(ctx: JobContext, svc: dict) -> dict:
    from .replication import members
    return next(m for m in members(ctx.db, svc["cluster_id"]) if m["id"] == svc["id"])


async def _galera_others(ctx: JobContext, svc: dict) -> dict:
    """Live view of the other members (monitor account): what the cluster looks like from their side."""
    from . import galera
    from .replication import members
    out = {}
    for m in members(ctx.db, svc["cluster_id"]):
        if m["id"] == svc["id"]:
            continue
        st, err = await galera.try_wsrep(ctx, m, monitor=True)
        out[m["host_name"]] = (f"{st.get('wsrep_cluster_status')} size={st.get('wsrep_cluster_size')} {st.get('wsrep_local_state_comment')}"
                               if st else "미측정")
    return out


async def _galera_notes(ctx: JobContext, svc: dict, action: str) -> list[str]:
    """Quorum impact from the live state of the other members; blocks a start that could never find a Primary."""
    from . import galera
    from .replication import members
    ms = members(ctx.db, svc["cluster_id"])
    others = [m for m in ms if m["id"] != svc["id"]]
    view = {}
    for m in others:
        st, _ = await galera.try_wsrep(ctx, m, monitor=True)
        view[m["host_name"]] = st
    prim = [n for n, st in view.items() if st and st.get("wsrep_cluster_status") == "Primary"]
    self_st, _ = await galera.try_wsrep(ctx, _galera_member(ctx, svc), monitor=True)
    # live members, not wsrep_cluster_size: right after a crash the survivors still report the old size until the
    # dead peer is evicted (evs.suspect/inactive timeouts), which made the note claim a majority that was gone
    alive = len(prim) + (1 if self_st and self_st.get("wsrep_cluster_status") == "Primary" else 0)
    size = alive or None
    if action in ("start", "restart") and not prim:
        raise PlanBlocked("다른 구성원 중 Primary Component에 속한 노드가 없습니다 — 이 노드를 시작해도 합류할 곳이 없습니다. "
                          "클러스터 화면의 'Galera 복구(부트스트랩)'를 사용하세요.",
                          [f"{n}: {'미측정' if not st else st.get('wsrep_cluster_status')}" for n, st in view.items()])
    notes = [f"다른 구성원 상태: " + ", ".join(f"{n}={'미측정' if not st else st.get('wsrep_cluster_status') + '/' + str(st.get('wsrep_local_state_comment'))}"
                                           for n, st in view.items())]
    if action == "stop" and not prim:
        notes.append("이 노드가 Primary Component의 마지막 구성원입니다 — 중지하면 전 구성원 정지가 되고, 다시 올릴 때는 "
                     "서비스 시작이 아니라 'Galera 복구(부트스트랩)'로 가장 앞선 노드부터 기동해야 합니다.")
    elif action == "stop":
        notes.append("정상 종료는 클러스터에서 '정상 이탈'로 처리됩니다 — 남은 노드의 정족수 기준이 줄어 남은 노드는 Primary를 유지합니다.")
    if action in ("crash", "crash-hold") and size:
        remain = size - 1
        keep = remain > size / 2
        notes.append(f"비정상 종료: 지금 Primary로 응답하는 구성원 {size}대 중 {remain}대 남음 → 과반 {'유지(Primary 유지)' if keep else '상실 — 남은 노드가 non-Primary가 되어 쓰기·읽기를 거부합니다'}. "
                     "(직전 장애 노드가 아직 축출되기 전이면 클러스터가 보고하는 size는 더 클 수 있습니다)")
    if action == "start":
        notes.append("기동 시 donor에서 IST(gcache 범위 안) 또는 SST(mariadb-backup)로 따라잡은 뒤 Synced가 됩니다.")
    return notes


def _steps(ctx: JobContext) -> list[Step]:
    action = ctx.params["action"]

    async def before(ctx: JobContext):
        ssh = await ctx.ssh()
        r0 = await ssh.run("date +%s", log=False)
        ctx.data["node_t0"] = int(r0.stdout.strip() or 0) - 2
        st = await _systemd_state(ssh)
        ctx.data["before"] = st
        ctx.log("out", jdumps(st))
        return f"{st.get('ActiveState')}/{st.get('SubState')} PID={st.get('MainPID')}"

    async def act(ctx: JobContext):
        # Re-validate what the plan assumed, right before anything runs on the node: the service may have been unregistered or
        # replaced (a freed id can be reused), the mode changed, or the node fenced since planning/approval.
        cur = ctx.db.one("SELECT * FROM services WHERE host_id=? AND kind='mariadb'", (ctx.host["id"],))
        if not cur or cur["id"] != ctx.params.get("service_id"):
            raise StepFailed("계획한 MariaDB 서비스가 더 이상 이 서버에 등록되어 있지 않습니다(등록 해제됨) — 아무것도 실행하지 않았습니다")
        if cur["mode"] != "managed":
            raise StepFailed("실행 시점에 이 서비스는 관리 모드가 아닙니다 — 변경하지 않습니다")
        host_now = ctx.db.one("SELECT state, state_reason FROM hosts WHERE id=?", (ctx.host["id"],)) or {}
        role_now = ctx.data["role"] = (json.loads(cur["desired_json"] or "{}") or {}).get("role")
        if _fenced(role_now, host_now) and action in ("start", "restart"):
            raise StepFailed("실행 시점에 이 노드는 격리(fenced) 상태입니다 — '재합류' 작업을 사용하세요")
        active = ctx.data["before"].get("ActiveState") == "active"
        if role_now == "primary" and action in ("start", "restart"):
            from .replication import before_opening
            if why := await before_opening(ctx, cur["cluster_id"], cur["id"], close=True):
                raise StepFailed("실행 시점에 다른 서버가 쓰기를 받고 있습니다 — 시작하지 않습니다. " + " ".join(why))
        if role_now == "replica" and action in ("start", "restart") and not (action == "start" and active) and not ctx.params.get("starts_open") and (why := await _starts_open(ctx)):
            raise StepFailed(f"{'계획 때와 달리 ' if 'starts_open' in ctx.params else ''}이 서버의 {adapter.DBOC_CNF}{why} — 쓰기 노드가 둘이 될 수 있어 실행하지 않습니다. 다시 계획하세요")
        if action == "start" and active:            # after that look: this job counts as going on with the running primary
            return "이미 실행 중 (변경 없음)"
        ssh = await ctx.ssh()
        if action == "stop" and not active:
            return "이미 중지됨 (변경 없음)"
        if action in ("crash", "crash-hold"):
            # re-check at execution: the flag may have been turned off after planning/approval
            if not (ctx.db.one("SELECT lab_safe FROM hosts WHERE id=?", (ctx.host["id"],)) or {}).get("lab_safe"):
                raise StepFailed("실행 시점에 이 서버가 lab-safe가 아닙니다 — 장애 주입을 하지 않습니다")
            if not active:
                raise StepFailed("서비스가 실행 중이 아니어서 장애를 주입할 수 없습니다")
            pid = ctx.data["before"].get("MainPID")
            ctx.data["crash_at"] = time.time()
            if action == "crash-hold":
                # systemd schedules the restart RestartSec=5s after the kill; stopping the unit inside that window cancels it
                r = await ssh.run(f"kill -9 {int(pid)} && sleep 1 && systemctl stop mariadb", sudo=True)
            else:
                r = await ssh.run(f"kill -9 {int(pid)}", sudo=True)
            if not r.ok:
                raise StepFailed("kill -9 실패", r.stderr)
            if action == "crash-hold":
                set_host_state(ctx.db, ctx.host["id"], "maintenance", f"장애 주입 정지 유지 (작업 #{ctx.job_id})")
            return f"mariadbd PID {pid}에 SIGKILL" + (", 자동 재시작 취소(정지 유지)" if action == "crash-hold" else "")
        if action == "stop":
            set_host_state(ctx.db, ctx.host["id"], "maintenance", f"운영자 요청 서비스 중지 (작업 #{ctx.job_id})")
        r = await ssh.run(f"systemctl {action} mariadb", sudo=True, timeout=600)
        if not r.ok:
            j = await ssh.run("journalctl -u mariadb -n 40 --no-pager", sudo=True)
            raise StepFailed(f"systemctl {action} 실패 (exit {r.exit_status})", j.stdout[-2000:])
        if role_now == "primary" and action in ("start", "restart"):
            from .replication import open_after_start
            await sql_ping(ctx, cur)
            return f"systemctl {action} mariadb 완료{await open_after_start(ctx, cur['cluster_id'], cur['id'])}"
        return f"systemctl {action} mariadb 완료"

    async def verify(ctx: JobContext):
        ssh = await ctx.ssh()
        svc = _service(ctx)
        want = "inactive" if action in ("stop", "crash-hold") else "active"
        for _ in range(90 if action == "crash" else 30):
            st = await _systemd_state(ssh)
            if st.get("ActiveState") == want and (action != "crash" or st.get("MainPID") not in ("0", ctx.data["before"].get("MainPID"))):
                break
            await asyncio.sleep(1)
        else:
            raise StepFailed(f"기대 상태 {want}가 아님: {st.get('ActiveState')}")
        ctx.log("out", jdumps(st))
        ctx.result["after"] = st
        if action == "crash-hold":
            j = await ssh.run(f"{adapter.AS_MYSQL} cat /var/lib/mysql/grastate.dat", sudo=True, log=False)
            ctx.result["grastate"] = j.stdout.strip().splitlines()
            ctx.result["cluster_after"] = await _galera_others(ctx, svc)
            return (f"inactive (Result={st.get('Result') or st.get('SubState')}), 자동 재시작 없음; 남은 구성원: "
                    + ", ".join(f"{n} {v}" for n, v in ctx.result["cluster_after"].items()))
        if action == "stop":
            r = await ssh.run(f"ss -Htln 'sport = :{int(svc['port'])}' | wc -l", log=False)
            if r.stdout.strip() != "0":
                raise StepFailed("서비스는 inactive인데 포트가 여전히 LISTEN 중입니다")
            try:
                await query(ctx.host["address"], svc["port"], svc["monitor_user"], ctx.secrets.get(svc["monitor_secret_ref"]),
                            "SELECT 1", timeout=2)
                raise StepFailed("중지 후에도 SQL 접속이 됩니다")
            except SQLError as e:
                ctx.log("info", f"예상대로 SQL 접속 거부: {e}")
            if (json.loads(svc["desired_json"] or "{}") or {}).get("role") == "galera":
                ctx.result["cluster_after"] = await _galera_others(ctx, svc)
                return "inactive, SQL 접속 거부 확인; 남은 구성원: " + ", ".join(f"{n} {v}" for n, v in ctx.result["cluster_after"].items())
            return "inactive, 3306 리스너 없음, SQL 접속 거부 확인"
        ping = await sql_ping(ctx, svc)
        ctx.result["sql"] = ping
        if action in ("restart", "crash"):
            if st.get("MainPID") == ctx.data["before"].get("MainPID"):
                raise StepFailed("재시작 후 MainPID가 바뀌지 않았습니다")
        if action == "crash":
            ctx.result["recovery_s"] = round(time.time() - ctx.data["crash_at"], 1)
            j = await ssh.run("journalctl -u mariadb --since '-3min' --no-pager | grep -iE 'crash recovery|Starting crash|recovered|Restart|exited|killed' | tail -8",
                              sudo=True)
            ctx.result["journal"] = j.stdout.strip().splitlines()
        if (json.loads(svc["desired_json"] or "{}") or {}).get("role") == "galera":
            from . import galera
            m = _galera_member(ctx, svc)
            gst = await galera.wait_synced(ctx, m, None, 240)
            tr = galera.classify_transfer(await galera.journal_since(ctx, m, int(ctx.data.get("node_t0") or time.time() - 300)))
            ctx.result["galera"] = {"size": gst.get("wsrep_cluster_size"), "state": gst.get("wsrep_local_state_comment"),
                                    "last_committed": gst.get("wsrep_last_committed"), "transfer": tr}
        if (json.loads(svc["desired_json"] or "{}") or {}).get("role") == "replica":
            rep = None
            for _ in range(30):
                r = await query(ctx.host["address"], svc["port"], svc["monitor_user"], ctx.secrets.get(svc["monitor_secret_ref"]),
                                "SHOW ALL REPLICAS STATUS", timeout=3)
                rep = dict(zip(r.columns, r.rows[0])) if r.rows else None
                if rep and rep.get("Slave_IO_Running") == "Yes" and rep.get("Slave_SQL_Running") == "Yes":
                    break
                await asyncio.sleep(2)
            if not rep or rep.get("Slave_SQL_Running") != "Yes" or rep.get("Slave_IO_Running") != "Yes":
                raise StepFailed(f"기동 후 복제가 재개되지 않았습니다: IO={rep and rep.get('Slave_IO_Running')} SQL={rep and rep.get('Slave_SQL_Running')}",
                                 rep and (rep.get("Last_IO_Error") or rep.get("Last_SQL_Error")))
            ctx.result["replication"] = {k: rep.get(k) for k in ("Slave_IO_Running", "Slave_SQL_Running", "Gtid_Slave_Pos", "Seconds_Behind_Master")}
        if primary := "primary" in (ctx.data["role"], (json.loads(svc["desired_json"] or "{}") or {}).get("role")):          # then or now
            from .replication import _open_now, members
            me = next(m for m in members(ctx.db, svc["cluster_id"]) if m["id"] == svc["id"])
            if me["desired"].get("role") != "primary":
                raise StepFailed(f"작업하는 동안 DBOC 기록의 Primary가 {ctx.host['name']}에서 다른 서버로 바뀌었습니다", "클러스터 화면에 나온 다음 행동을 확인하세요")
        set_host_state(ctx.db, ctx.host["id"], "operational", f"서비스 {ACTIONS[action]} 검증 (작업 #{ctx.job_id})")
        if primary:
            if not (await _open_now(ctx, me) or await _open_now(ctx, me)):          # twice: one lost answer says nothing
                raise StepFailed("MariaDB는 실행 중이지만 이 Primary가 쓰기를 받지 않습니다(read_only=ON이거나 확인하지 못함)",
                                 f"읽기 전용으로 두려는 것이 아니면 {ctx.host['name']}의 {adapter.DBOC_CNF}에서 read_only 줄을 확인하세요. 바로 위에 'switchover #번호'나 'failover #번호' 표시가 있으면 DBOC의 작업이 적은 줄입니다: "
                                 "DBOC에서 '재시작'하면 쓰기를 열고 그 줄을 지웁니다. 표시가 없으면 DBOC 밖에서 적은 줄입니다: 지운 뒤 '재시작'하세요. 그런 줄이 없으면 '재시작'만 하세요.")
        extra = f", 자동 복구 {ctx.result['recovery_s']}초" if action == "crash" else ""
        extra += f", 복제 재개 slave_pos {ctx.result['replication']['Gtid_Slave_Pos']}" if ctx.result.get("replication") else ""
        if ctx.result.get("galera"):
            g = ctx.result["galera"]
            extra += f", Galera {g['state']} size={g['size']} 상태 전송={g['transfer']['kind'] or '근거 없음'}"
        return f"active PID={st.get('MainPID')}, SQL OK ({ping['version']}, uptime {ping['uptime']}s){extra}"

    return [Step("before", "현재 서비스 상태 확인", before),
            Step("act", f"서비스 {ACTIONS[action]}", act),
            Step("verify", "결과 검증 (systemd·포트·SQL)", verify, verify=True)]


SERVICE_CONTROL = JobDefinition(
    type="service-control", plan=_plan, steps=_steps,
    title=lambda ctx: f"MariaDB 서비스 {ACTIONS.get(ctx.params.get('action'), '?')}: {ctx.host['name']}",
    risk=lambda ctx: {"start": "low", "crash": "high"}.get(ctx.params.get("action"), "medium"),
    # a start that can open a second writer (another server may have been promoted, or this one was): never without a person reading the note
    requires_approval=lambda ctx: ctx.params.get("action") != "start" or bool(ctx.data.get("doubt")),
    changes_remote=True,
)
