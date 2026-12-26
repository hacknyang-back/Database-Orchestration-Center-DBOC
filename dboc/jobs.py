"""Job Orchestrator.

Every change (and every Preflight/Import, for traceability) runs as a stateful asynchronous job:

  awaiting-approval → queued → running → verifying → succeeded | failed | cancelled | interrupted

- A job is a list of steps. Each step follows "check current state → change only if needed →
  verify" so a re-run skips finished work (idempotent).
- Per-host locks serialise conflicting jobs; reads (collector, UI) are never blocked.
- Logs are per step, with secrets redacted before they are stored.
- On Controller start, jobs that were running are marked 'interrupted' with a note to re-check
  the remote state (design §9 principle 9). No rollback is promised; failures report the stop
  point and what remains.
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import re
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .db import Database, jdumps, jloads
from .secrets import SecretStore
from .unregister import stale_reference
from .ssh import SSHConnection, SSHError, SSHManager

log = logging.getLogger("dboc.jobs")

ACTIVE = ("queued", "running", "verifying")
FINISH_RETRY_S = 30.0
# Password hashes are as good as passwords for whoever guesses offline: the 41 characters of mysql_native_password anywhere in quotes, and whatever text follows
# IDENTIFIED BY / VIA ... USING / WITH ... AS (SHOW GRANTS says it so), whichever plugin it is for.
_NATIVE_RE = re.compile(r"""(['"])\*?[0-9A-Fa-f]{40}\1""")
_IDENTIFIED_RE = re.compile(r"IDENTIFIED\s+(?:BY|VIA|WITH)\b[^\n;]*", re.I)
_SECRET_TEXT_RE = re.compile(r"""\b(BY|USING|AS|PASSWORD)(\s*\(?\s*)(?:'[^']*'|"[^"]*")""", re.I)
FINAL = ("succeeded", "failed", "cancelled", "interrupted")


class StepFailed(Exception):
    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.hint = hint


class PlanBlocked(Exception):
    """Raised while planning: the job must not be created (e.g. Preflight blocks deploy)."""

    def __init__(self, message: str, reasons: list[str] | None = None):
        super().__init__(message)
        self.reasons = reasons or []


@dataclass
class Step:
    key: str
    title: str
    fn: Callable[["JobContext"], Awaitable[str | None]]
    verify: bool = False  # part of the verification phase


@dataclass
class JobDefinition:
    type: str
    # async plan(ctx) -> dict preview; may raise PlanBlocked. Runs before the job exists for approval.
    plan: Callable[["JobContext"], Awaitable[dict]]
    steps: Callable[["JobContext"], list[Step]]
    title: Callable[["JobContext"], str]
    risk: Any = "low"                      # low | medium | high, or callable(ctx)
    requires_approval: Any = False         # bool or callable(ctx)
    changes_remote: bool = True
    on_success: Callable[["JobContext"], Awaitable[None]] | None = None
    # Also runs when a job is cancelled after it stopped writes (ctx.data["frozen"], set BEFORE the statement that stops them);
    # ctx.data["cancelled"] tells the two apart. ctx.data["no_cancel"] postpones a cancel: only forward is safe there.
    on_failure: Callable[["JobContext"], Awaitable[None]] | None = None
    # (db, job row with parsed params, keys of the steps that had started) -> (why, next action), or None when nothing is left open.
    # Runs when the Controller starts and finds the job unfinished; ctx is gone, so only the database is available.
    on_interrupted: Callable[[Database, dict, set[str]], tuple[str, str] | None] | None = None
    # False: the job takes no host/cluster locks and never blocks or waits for other jobs. Only for jobs that act
    # as an application client (e.g. proxy traffic probes meant to run DURING a failover) and change no config.
    exclusive: bool = True


@dataclass
class JobContext:
    engine: "JobEngine"
    job_id: int | None
    params: dict
    actor: str
    host: dict | None = None
    plan: dict = field(default_factory=dict)
    data: dict = field(default_factory=dict)
    result: dict = field(default_factory=dict)
    step_seq: int | None = None
    _secrets: set[str] = field(default_factory=set)
    _ssh: SSHConnection | None = None

    @property
    def db(self) -> Database:
        return self.engine.db

    @property
    def secrets(self) -> SecretStore:
        return self.engine.secrets

    def redact(self, value: str) -> None:
        if value and len(value) >= 4:
            self._secrets.add(value)

    def _clean(self, msg: str) -> str:
        for s in self._secrets:
            msg = msg.replace(s, "******")
        # Password hashes (e.g. SHOW GRANTS output) are secret-equivalent for offline cracking.
        msg = _IDENTIFIED_RE.sub(lambda m: _SECRET_TEXT_RE.sub(r"\1\2'******'", m[0]), msg)
        return _NATIVE_RE.sub("'******'", msg)

    def log(self, level: str, message: str) -> None:
        """Never raises: a log line that cannot be stored (full disk) must not stop the remote command that follows it,
        which may be the one that resumes replication or writes."""
        message = self._clean(message)
        if self.job_id is None:
            self.data.setdefault("_planlog", []).append((level, message))
            return
        try:
            self.db.insert("INSERT INTO job_logs(job_id, step_seq, ts, level, message) VALUES (?,?,?,?,?)",
                           (self.job_id, self.step_seq, time.time(), level, message))
        except sqlite3.Error as e:
            log.error("job #%s: log line not stored (%s): %s", self.job_id, e, message[:500])

    def attention(self, why: str, action: str) -> None:
        """The job ends with something left open: say so in the job log, on the cluster screen (via the result) and as an event."""
        why, action = self._clean(why), self._clean(action)
        self.result["attention"] = {"why": why, "action": action}
        self.log("error", why)
        self.log("error", f"다음 행동: {action}")
        try:
            _attention_event(self.db, self.job_id, self.params.get("cluster_id"), "작업 뒤 조치 필요", why, action)
        except sqlite3.Error as e:
            log.error("job #%s: event not stored (%s)", self.job_id, e)

    async def ssh(self) -> SSHConnection:
        if self._ssh is None:
            if not self.host:
                raise StepFailed("이 작업에는 대상 호스트가 필요합니다")
            self.log("info", f"SSH 연결: {self.host['ssh_user']}@{self.host['address']}:{self.host['ssh_port']} "
                             f"(호스트 키 {self.host.get('hostkey_fingerprint')})")
            self._ssh = await self.engine.ssh.connect(self.host, log=self.log)
        return self._ssh

    async def close(self) -> None:
        if self._ssh is not None:
            await self._ssh.close()
            self._ssh = None

    def refresh_host(self) -> None:
        if self.host:
            self.host = self.db.one("SELECT * FROM hosts WHERE id=?", (self.host["id"],))


def _attention_event(db: Database, job_id: int, cluster_id, title: str, why: str, action: str) -> None:
    db.insert("INSERT INTO events(ts, source, severity, scope, title, detail) VALUES (?,?,?,?,?,?)",
              (time.time(), "job", "bad", f"cluster:{cluster_id}" if cluster_id else f"job:{job_id}", f"{title} (작업 #{job_id})", f"{why} 다음 행동: {action}"))


class JobEngine:
    def __init__(self, db: Database, secrets: SecretStore, ssh: SSHManager):
        self.db = db
        self.secrets = secrets
        self.ssh = ssh
        self.definitions: dict[str, JobDefinition] = {}
        self._host_locks: dict[int, asyncio.Lock] = {}
        self._tasks: dict[int, asyncio.Task] = {}
        self._cancel_requested: set[int] = set()
        # Secret params (secret_*) are never persisted; they wait here in memory until approval.
        self._stash: dict[int, dict] = {}

    def register(self, d: JobDefinition) -> None:
        self.definitions[d.type] = d

    def recover_after_restart(self) -> int:
        rows = self.db.all("SELECT * FROM jobs WHERE status IN ('queued','running','verifying')")
        for r in rows:
            started = {s["key"] for s in self.db.all("SELECT key FROM job_steps WHERE job_id=? AND status NOT IN ('pending','cancelled')", (r["id"],))}
            d = self.definitions.get(r["type"])
            left = None
            try:
                if d and d.on_interrupted:
                    left = d.on_interrupted(self.db, {**r, "params": jloads(r["params_json"], {}) or {}}, started)
            except Exception:       # a warning that cannot be written must not keep the Controller from starting
                log.exception("job #%s: on_interrupted failed", r["id"])
            self.db.execute(
                "UPDATE jobs SET status='interrupted', finished_at=?, error=?, result_json=COALESCE(?, result_json) WHERE id=?",
                (time.time(), "Controller 재시작으로 중단됨 — " + (f"{left[0]} 다음 행동: {left[1]}" if left else
                              "원격 서버의 실제 상태를 확인한 뒤 다시 계획하세요."),
                 jdumps({"attention": {"why": left[0], "action": left[1]}}) if left else None, r["id"]))
            self.db.execute("UPDATE job_steps SET status='interrupted' WHERE job_id=? AND status='running'", (r["id"],))
            for msg in ["Controller 재시작 감지: 작업이 'interrupted'로 표시되었습니다."] + ([left[0], f"다음 행동: {left[1]}"] if left else []):
                self.db.insert("INSERT INTO job_logs(job_id, ts, level, message) VALUES (?,?,?,?)", (r["id"], time.time(), "error", msg))
            if left:
                _attention_event(self.db, r["id"], r["cluster_id"], "작업 중단: Controller 재시작", *left)
        self.db.execute("UPDATE backups SET status='failed', finished_at=? WHERE status='running'", (time.time(),))      # nothing runs yet
        return len(rows)

    def scope(self, host_id: int | None, cluster_id: int | None) -> set[int]:
        out = {host_id} if host_id else set()
        if cluster_id:
            out |= {r["host_id"] for r in self.db.all("SELECT host_id FROM services WHERE cluster_id=?", (cluster_id,))}
            # the access layer in front of the cluster: its hosts change together with the cluster's roles
            out |= {r["host_id"] for r in self.db.all("SELECT i.host_id FROM proxy_instances i JOIN proxy_layers l ON l.id=i.layer_id "
                                                      "WHERE l.cluster_id=?", (cluster_id,))}
        return out

    def _lock(self, host_id: int | None) -> asyncio.Lock:
        key = host_id or 0
        if key not in self._host_locks:
            self._host_locks[key] = asyncio.Lock()
        return self._host_locks[key]

    async def create(self, job_type: str, params: dict, actor: str) -> int:
        d = self.definitions[job_type]
        planning_started, roles = time.time(), _roles(self.db)
        host = None
        if params.get("host_id"):
            host = self.db.one("SELECT * FROM hosts WHERE id=?", (params["host_id"],))
            if not host:
                raise PlanBlocked("호스트를 찾을 수 없습니다")
        ctx = JobContext(self, None, params, actor, host=host)
        try:
            plan = await d.plan(ctx)
        finally:
            await ctx.close()
        ctx.plan = plan
        host = ctx.host  # cluster jobs pick their target host while planning (e.g. the promotion candidate)
        steps = d.steps(ctx)
        risk = d.risk(ctx) if callable(d.risk) else d.risk
        needs_approval = d.requires_approval(ctx) if callable(d.requires_approval) else d.requires_approval
        status = "awaiting-approval" if needs_approval else "queued"
        with self.db.transaction() as db:
            # Planning can take seconds (SSH). An unregister that committed meanwhile removed what the plan names, or a new
            # object took its id: refuse here, under the same lock the unregister uses. One that comes after this insert
            # finds the unfinished job and is refused instead.
            named = dict(params)
            if host:
                named.setdefault("host_id", host["id"])
            why = stale_reference(db, {"created_at": planning_started, "params": named})
            if why:
                raise PlanBlocked(why)
            cid = _cluster_of(db, params)
            if cid in roles:            # as they were before planning: a change during the planning counts too
                plan["_roles"] = {"cluster_id": cid, **roles[cid]}
            if d.changes_remote and d.exclusive:
                scope = self.scope(host["id"] if host else None, params.get("cluster_id"))
                for other in db.all("SELECT id, type, host_id, cluster_id FROM jobs WHERE status IN ('queued','running','verifying')"):
                    od = self.definitions.get(other["type"])
                    if od and od.changes_remote and od.exclusive and scope & self.scope(other["host_id"], other["cluster_id"]):
                        raise PlanBlocked(f"같은 서버/클러스터에서 변경 작업 #{other['id']}({other['type']})이 실행 중입니다. "
                                          "끝난 뒤 다시 계획하세요.")
            if d.changes_remote and host:
                busy = db.one("SELECT id FROM jobs WHERE host_id=? AND status IN ('awaiting-approval','queued','running','verifying') "
                              "AND type=?", (host["id"], job_type))
                if busy:
                    raise PlanBlocked(f"같은 호스트에 같은 종류의 작업(#{busy['id']})이 이미 대기/실행 중입니다. 중복 실행을 막았습니다.")
            job_id = db.insert(
                "INSERT INTO jobs(type, title, status, host_id, cluster_id, params_json, plan_json, risk, "
                "requires_approval, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (job_type, d.title(ctx), status, host["id"] if host else None, params.get("cluster_id"),
                 jdumps(_public_params(params)), jdumps(plan), risk, int(bool(needs_approval)), actor, time.time()))
            for i, s in enumerate(steps, 1):
                db.insert("INSERT INTO job_steps(job_id, seq, key, title) VALUES (?,?,?,?)", (job_id, i, s.key, s.title))
        for level, msg in ctx.data.get("_planlog", []):
            self.db.insert("INSERT INTO job_logs(job_id, ts, level, message) VALUES (?,?,?,?)",
                           (job_id, time.time(), level, f"[계획] {msg}"))
        self.db.audit(actor, f"job.create:{job_type}", f"job#{job_id}", {"host": host["name"] if host else None})
        if status == "queued":
            self._start(job_id, params)
        else:
            self._stash[job_id] = {k: v for k, v in params.items() if k.startswith("secret_")}
        return job_id

    def approve(self, job_id: int, actor: str, confirm: str | None) -> None:
        job = self.db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
        if not job:
            raise KeyError("job not found")
        if job["status"] != "awaiting-approval":
            raise PlanBlocked(f"승인 대기 상태가 아닙니다 (현재: {job['status']})")
        why = stale_reference(self.db, {"created_at": job["created_at"], "params": jloads(job["params_json"], {})})
        if why:                                       # defence in depth: the plan names something that is gone or was replaced
            raise PlanBlocked(why)
        if changed := _roles_changed(self.db, jloads(job["plan_json"], {})):
            raise PlanBlocked(f"{ROLES_CHANGED} 이 작업을 취소하고 다시 계획하세요.", changed)
        if job["risk"] in ("medium", "high") and job["host_id"]:
            host = self.db.one("SELECT name FROM hosts WHERE id=?", (job["host_id"],))
            if (confirm or "").strip() != host["name"]:
                raise PlanBlocked("확인을 위해 대상 호스트 이름을 정확히 입력해야 합니다.")
        if not self.db.execute("UPDATE jobs SET status='queued', approved_by=?, approved_at=? WHERE id=? AND status='awaiting-approval'",
                               (actor, time.time(), job_id)).rowcount:
            raise PlanBlocked("이 작업은 방금 다른 곳에서 승인되었거나 취소되었습니다.")
        self.db.audit(actor, "job.approve", f"job#{job_id}", {"type": job["type"]})
        self._start(job_id, self._params(job_id))

    def cancel(self, job_id: int, actor: str) -> str:
        job = self.db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
        if not job:
            raise KeyError("job not found")
        if job["status"] in ("awaiting-approval",):
            self.db.execute("UPDATE jobs SET status='cancelled', finished_at=? WHERE id=?", (time.time(), job_id))
            self.db.execute("UPDATE job_steps SET status='cancelled' WHERE job_id=?", (job_id,))
            self.db.audit(actor, "job.cancel", f"job#{job_id}")
            return "cancelled"
        if job["status"] in ACTIVE:
            self._cancel_requested.add(job_id)
            self.db.insert("INSERT INTO job_logs(job_id, ts, level, message) VALUES (?,?,?,?)",
                           (job_id, time.time(), "warn", f"{actor}: 중단 요청 — 현재 단계가 끝나면 정지합니다 (원격 명령은 중간에 끊지 않음)."))
            self.db.audit(actor, "job.cancel-request", f"job#{job_id}")
            return "cancel-requested"
        raise PlanBlocked(f"이미 종료된 작업입니다 ({job['status']})")

    def _params(self, job_id: int) -> dict:
        p = jloads(self.db.one("SELECT params_json FROM jobs WHERE id=?", (job_id,))["params_json"], {})
        p.update(self._stash.pop(job_id, {}))
        return p

    def _start(self, job_id: int, params: dict) -> None:
        params = {**params, **self._stash.pop(job_id, {})}
        task = asyncio.create_task(self._run(job_id, params))
        self._tasks[job_id] = task
        task.add_done_callback(lambda t: self._tasks.pop(job_id, None))

    async def wait(self, job_id: int, timeout: float | None = None) -> dict:
        t = self._tasks.get(job_id)
        if t:
            await asyncio.wait_for(asyncio.shield(t), timeout)
        return self.db.one("SELECT * FROM jobs WHERE id=?", (job_id,))

    async def _run(self, job_id: int, params: dict) -> None:
        job = self.db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
        d = self.definitions[job["type"]]
        host = self.db.one("SELECT * FROM hosts WHERE id=?", (job["host_id"],)) if job["host_id"] else None
        ctx = JobContext(self, job_id, params, job["approved_by"] or job["created_by"], host=host,
                         plan=jloads(job["plan_json"], {}))
        for k, v in params.items():
            if k.startswith("secret_") and isinstance(v, str):
                ctx.redact(v)
        # Every host the job can touch (its host + all members of its cluster), locked in a fixed order.
        locks = [self._lock(h) for h in sorted(self.scope(job["host_id"], job["cluster_id"]) or {0})] if d.exclusive else []
        if any(lk.locked() for lk in locks):
            ctx.log("info", "같은 호스트/클러스터의 다른 작업이 끝나기를 기다립니다…")
        async with _AllLocks(locks):
            steps = d.steps(ctx)
            seq = step = failed_at = None
            done: list[str] = []
            try:
                if changed := _roles_changed(self.db, ctx.plan):       # again under the locks: the job may have waited for the one that changed them
                    msg = f"{ROLES_CHANGED} ({'; '.join(changed)}) 다시 계획하세요."
                    ctx.log("error", f"✖ {msg}")
                    self._finish(job_id, "failed", msg, ctx)            # no undo: nothing was done
                    return
                self.db.execute("UPDATE jobs SET status='running', started_at=? WHERE id=?", (time.time(), job_id))
                for seq, step in enumerate(steps, 1):
                    if job_id in self._cancel_requested and not ctx.data.get("no_cancel"):
                        self._cancel_requested.discard(job_id)
                        if ctx.data.get("frozen"):
                            ctx.data["cancelled"] = True
                            await self._undo(d, ctx)
                        self._finish(job_id, "cancelled", f"사용자 요청으로 {seq}단계 이전에 정지", ctx)
                        return
                    if step.verify:
                        self.db.execute("UPDATE jobs SET status='verifying' WHERE id=?", (job_id,))
                    ctx.step_seq = seq
                    self.db.execute("UPDATE job_steps SET status='running', started_at=? WHERE job_id=? AND seq=?",
                                    (time.time(), job_id, seq))
                    ctx.log("step", f"▶ [{seq}/{len(steps)}] {step.title}")
                    try:
                        outcome = await step.fn(ctx)
                    except StepFailed as e:
                        failed_at = (seq, step, str(e), e.hint)
                        raise
                    except SSHError as e:
                        failed_at = (seq, step, f"SSH 오류({e.kind}): {e}", None)
                        raise
                    except Exception as e:  # unexpected: keep traceback in the job log
                        failed_at = (seq, step, f"예상하지 못한 오류: {e!r}", None)
                        ctx.log("error", traceback.format_exc(limit=6))
                        raise
                    outcome = outcome or "ok"
                    self.db.execute("UPDATE job_steps SET status='succeeded', outcome=?, finished_at=? WHERE job_id=? AND seq=?",
                                    (outcome, time.time(), job_id, seq))
                    done.append(step.title)
                    ctx.log("ok", f"✔ {step.title} — {outcome}")
                ctx.step_seq = None
                if d.on_success:
                    await d.on_success(ctx)
                self._finish(job_id, "succeeded", None, ctx)
            except Exception as e:
                seq, step, msg, hint = failed_at or (seq, step, f"예상하지 못한 오류: {e!r}", None)
                ctx.step_seq = seq
                ctx.log("error", f"✖ 실패: {msg}" + (f"\n조치 힌트: {hint}" if hint else ""))
                ctx.result["stopped_at"] = {"seq": seq, "step": step.key if step else None, "title": step.title if step else None}
                ctx.result["completed_steps"] = done
                await self._undo(d, ctx)
                # recorded last: with a full disk or a locked file these fail, and the undo above must have run by then
                self._finish(job_id, "failed", ctx._clean(msg), ctx, seq, hint)
            finally:
                await ctx.close()

    async def _undo(self, d: JobDefinition, ctx: JobContext) -> None:
        if d.on_failure:
            try:
                await d.on_failure(ctx)
            except Exception as e:
                ctx.log("error", f"후처리 오류: {e!r}")

    def _finish(self, job_id: int, status: str, error: str | None, ctx: JobContext, failed_seq: int | None = None, hint: str | None = None) -> None:
        try:
            with self.db.transaction() as db:
                if status == "failed":
                    db.execute("UPDATE job_steps SET status='failed', finished_at=?, detail=? WHERE job_id=? AND seq=?",
                               (time.time(), ctx._clean((error or "") + (f"\n조치 힌트: {hint}" if hint else "")), job_id, failed_seq))
                    db.execute("UPDATE job_steps SET status='not-run' WHERE job_id=? AND status='pending'", (job_id,))
                elif status == "cancelled":
                    db.execute("UPDATE job_steps SET status='cancelled' WHERE job_id=? AND status='pending'", (job_id,))
                db.execute("UPDATE jobs SET status=?, finished_at=?, error=?, result_json=? WHERE id=?",
                           (status, time.time(), error, jdumps(ctx.result), job_id))
                db.audit(ctx.actor, f"job.finish:{status}", f"job#{job_id}", {"error": error} if error else None)
        except sqlite3.Error as e:      # a job that never reaches a final state blocks its servers for every later job
            log.error("job #%s: result '%s' not stored (%s), trying again", job_id, status, e)
            asyncio.get_running_loop().call_later(FINISH_RETRY_S, self._finish, job_id, status, error, ctx, failed_seq, hint)
            return
        ctx.step_seq = None
        ctx.log("info" if status == "succeeded" else "error", f"작업 종료: {status}")


class _AllLocks:
    def __init__(self, locks):
        self.locks = locks

    async def __aenter__(self):
        for lk in self.locks:
            await lk.acquire()

    async def __aexit__(self, *exc):
        for lk in reversed(self.locks):
            lk.release()


ROLES_CHANGED = "계획을 만든 뒤 역할이 바뀌었습니다. 아무것도 실행하지 않았습니다."


def _roles(db) -> dict[int, dict]:
    """What a plan relies on, per cluster: the primary, each member's role, and whether a promotion with an unknown result makes them doubtful."""
    from .mariadb.replication import open_promotion
    out = {c["id"]: {"primary": c["p"], "roles": {}, "open": (open_promotion(db, c["id"]) or {}).get("id"), "changes": c["n"] or 0}
           for c in db.all("SELECT id, json_extract(desired_json, '$.primary_service_id') AS p, json_extract(desired_json, '$.role_changes') AS n FROM clusters")}
    for s in db.all("SELECT id, cluster_id, json_extract(desired_json, '$.role') AS role FROM services"):
        if s["cluster_id"] in out:
            out[s["cluster_id"]]["roles"][str(s["id"])] = s["role"]
    return out


def _cluster_of(db, params: dict) -> int | None:
    if params.get("cluster_id"):
        return int(params["cluster_id"])
    for key, table in (("layer_id", "proxy_layers"), ("service_id", "services")):
        if params.get(key) and (r := db.one(f"SELECT cluster_id FROM {table} WHERE id=?", (params[key],))):
            return r["cluster_id"]
    return None


def _roles_changed(db, plan: dict) -> list[str]:
    """What is different from the roles the plan was made for ([] also for plans stored by a version that did not record them)."""
    was = (plan or {}).get("_roles")
    if not was:
        return []
    now = _roles(db).get(was["cluster_id"]) or {"primary": None, "roles": {}}
    names = {str(r["id"]): r["name"] for r in db.all("SELECT s.id, h.name FROM services s JOIN hosts h ON h.id=s.host_id")}
    label = lambda i: names.get(str(i), f"#{i}") if i else "없음"  # noqa: E731
    out = [f"Primary: {label(was['primary'])} → {label(now['primary'])}"] if was["primary"] != now["primary"] else []
    if now.get("open") and now["open"] != was.get("open"):
        cand = (jloads(db.one("SELECT params_json FROM jobs WHERE id=?", (now["open"],))["params_json"], {}) or {}).get("candidate_service_id")
        out.append(f"작업 #{now['open']}이 {label(cand)}에 보낸 승격의 결과가 확인되지 않았습니다 — {label(cand)}가 쓰기를 받고 있을 수 있습니다")
    out += [f"{label(i)}: {was['roles'].get(i) or '없음'} → {now['roles'].get(i) or '없음'}"
            for i in sorted({*was["roles"], *now["roles"]}, key=int) if was["roles"].get(i) != now["roles"].get(i)]
    if not out and "changes" in was and was["changes"] != now.get("changes"):       # there and back again: what the plan read from the servers is from before
        out.append(f"계획한 뒤에 역할 전환이나 재합류가 {now['changes'] - was['changes']}번 있었습니다(지금 역할은 그때와 같음)")
    return out


def _public_params(params: dict) -> dict:
    return {k: v for k, v in params.items() if not k.startswith("secret_")}
