"""Scheduler: runs backup policies (phase 4). It only CREATES ordinary jobs — the same plan/lock/log/audit path as
a click in the UI — so a scheduled backup is indistinguishable from a manual one except for its actor and policy.

- A due policy creates a `backup` job (actor "scheduler:policy#<id>"). A plan refusal (e.g. replica broken) is
  recorded as an event and retried at the next interval, not in a tight loop.
- With verify on, the newest successful backup of the policy gets a `backup-verify` job once.
- After a Controller outage a policy runs once, not once per missed interval.
"""
from __future__ import annotations

import asyncio
import logging
import time

from .jobs import PlanBlocked
from .proxysql.adapter import next_run
from .ssh import SSHError

log = logging.getLogger("dboc.scheduler")
TICK = 30.0


class Scheduler:
    def __init__(self, db, jobs):
        self.db, self.jobs = db, jobs
        self._task: asyncio.Task | None = None
        self.last_tick: float | None = None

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
            await self._policy(pol, now)

    async def _policy(self, pol: dict, now: float):
        busy = self.db.one("SELECT id FROM jobs WHERE type IN ('backup','backup-verify') AND status IN "
                           "('awaiting-approval','queued','running','verifying') AND json_extract(params_json, '$.policy_id')=?",
                           (pol["id"],))
        if busy:
            return
        due = pol["next_run_at"] or next_run(pol["last_run_at"], pol["created_at"], pol["interval_min"], now)
        if now >= due:
            await self.run_now(pol, now)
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

    async def run_now(self, pol: dict, now: float | None = None, actor: str | None = None) -> int | None:
        now = now or time.time()
        jid = None
        try:
            jid = await self.jobs.create("backup", {"cluster_id": pol["cluster_id"], "policy_id": pol["id"]},
                                         actor or f"scheduler:policy#{pol['id']}")
        except (PlanBlocked, SSHError) as e:
            reasons = getattr(e, "reasons", None)
            self._event("bad", f"cluster:{pol['cluster_id']}", f"예약 백업 계획 거부 (정책 #{pol['id']})",
                        str(e) + (": " + "; ".join(reasons) if reasons else ""))
        self.db.execute("UPDATE backup_policies SET last_run_at=?, last_job_id=COALESCE(?, last_job_id), next_run_at=? WHERE id=?",
                        (now, jid, now + pol["interval_min"] * 60, pol["id"]))
        return jid
