"""Scheduler: runs backup policies (phase 4). It only CREATES ordinary jobs — the same plan/lock/log/audit path as
a click in the UI — so a scheduled backup is indistinguishable from a manual one except for its actor and policy.

- A due policy creates a `backup` job (actor "scheduler:policy#<id>"). A plan refusal (e.g. replica broken) is
  recorded as an event and retried at the next interval, not in a tight loop.
- A source that does not answer is not a refusal: the policy stays due and is tried again every RETRY_S, with one event
  per outage. A database that is switched off every night is backed up when it comes back.
- With verify on, the newest successful backup of the policy gets a `backup-verify` job once.
- After a Controller outage a policy runs once, not once per missed interval.
"""
from __future__ import annotations

import asyncio
import logging
import time

from .jobs import PlanBlocked, StepFailed
from .proxysql.adapter import next_run
from .ssh import SSHError

log = logging.getLogger("dboc.scheduler")
TICK = 30.0
RETRY_S = 420.0     # pause between attempts at a source that does not answer (planning can wait 10 s for a connection)


class Scheduler:
    def __init__(self, db, jobs):
        self.db, self.jobs = db, jobs
        self._task: asyncio.Task | None = None
        self.last_tick: float | None = None
        self._retry_at: dict[int, float] = {}

    def start(self):
        self._task = asyncio.create_task(self._loop())

    async def stop(self):
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _loop(self):
        await asyncio.sleep(5)
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("scheduler tick failed")
            self.last_tick = time.time()
            await asyncio.sleep(TICK)

    def _event(self, sev, scope, title, detail=None):
        self.db.insert("INSERT INTO events(ts, source, severity, scope, title, detail) VALUES (?,?,?,?,?,?)",
                       (time.time(), "scheduler", sev, scope, title, detail))

    async def tick(self, now: float | None = None):
        now = now or time.time()
        for pol in self.db.all("SELECT * FROM backup_policies WHERE enabled=1"):
            try:
                await self._policy(pol, now)
            except Exception:       # one policy's problem must not keep the ones after it from running
                log.exception("backup policy #%s failed", pol["id"])

    async def _policy(self, pol: dict, now: float):
        busy = self.db.one("SELECT id FROM jobs WHERE type IN ('backup','backup-verify') AND status IN "
                           "('awaiting-approval','queued','running','verifying') AND json_extract(params_json, '$.policy_id')=?",
                           (pol["id"],))
        if busy:
            return
        due = pol["next_run_at"] or next_run(pol["last_run_at"], pol["created_at"], pol["interval_min"], now)
        if now >= due:
            if now >= self._retry_at.get(pol["id"], 0):
                try:
                    await self.run_now(pol, now)
                    self._retry_at.pop(pol["id"], None)
                except (StepFailed, SSHError) as e:
                    self._retry_at[pol["id"]] = now + RETRY_S
                    self._waiting(pol, e)
            return
        if pol["verify"]:
            b = self.db.one("SELECT id FROM backups WHERE policy_id=? AND status='ok' AND pruned_at IS NULL AND verify_status='unverified' "
                            "AND verify_job_id IS NULL ORDER BY id DESC LIMIT 1", (pol["id"],))
            if b:
                try:
                    jid = await self.jobs.create("backup-verify", {"backup_id": b["id"], "policy_id": pol["id"]}, f"scheduler:policy#{pol['id']}")
                    self.db.execute("UPDATE backups SET verify_job_id=? WHERE id=? AND verify_job_id IS NULL", (jid, b["id"]))
                except (PlanBlocked, SSHError) as e:
                    self.db.execute("UPDATE backups SET verify_job_id=-1 WHERE id=?", (b["id"],))
                    self._event("warn", f"cluster:{pol['cluster_id']}", f"예약 복원 검증을 만들지 못함 (백업 #{b['id']})", str(e))

    def _waiting(self, pol: dict, e: Exception) -> None:
        """One event per outage: the last run is what ends an outage, and it survives a Controller restart."""
        title = f"예약 백업 대기 (정책 #{pol['id']})"
        last = self.db.one("SELECT detail FROM events WHERE source='scheduler' AND scope=? AND title=? ORDER BY id DESC LIMIT 1",
                           (f"cluster:{pol['cluster_id']}", title))
        since = f"마지막 실행 {pol['last_run_at'] or '없음'}"
        if not last or not (last["detail"] or "").endswith(since):
            self._event("warn", f"cluster:{pol['cluster_id']}", title,
                        f"백업 원천이 응답하지 않습니다: {e}. 차례를 그대로 두고 {RETRY_S / 60:.0f}분마다 다시 시도합니다 — {since}")

    async def run_now(self, pol: dict, now: float | None = None, actor: str | None = None) -> int | None:
        """Create the backup job. None: the plan was refused (event). StepFailed/SSHError: the source did not answer, nothing moved."""
        now = now or time.time()
        jid = None
        try:
            jid = await self.jobs.create("backup", {"cluster_id": pol["cluster_id"], "policy_id": pol["id"]},
                                         actor or f"scheduler:policy#{pol['id']}")
        except PlanBlocked as e:
            self._event("bad", f"cluster:{pol['cluster_id']}", f"예약 백업 계획 거부 (정책 #{pol['id']})",
                        str(e) + (": " + "; ".join(e.reasons) if e.reasons else ""))
        self.db.execute("UPDATE backup_policies SET last_run_at=?, last_job_id=COALESCE(?, last_job_id), next_run_at=? WHERE id=?",
                        (now, jid, now + pol["interval_min"] * 60, pol["id"]))
        return jid
