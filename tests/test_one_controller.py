"""One data directory, one Controller: a second one would take the running jobs of the first for its own that were cut off."""
import asyncio

import pytest

from dboc import app as app_mod
from dboc.config import Settings


def make(tmp_path):
    return app_mod.create_app(Settings(data_dir=tmp_path / "data", master_key_path=tmp_path / "master.key", listen_host="127.0.0.1", listen_port=1, controller_ip="192.0.2.10"),
                              start_background=False)


def test_a_second_controller_on_the_same_data_does_not_start_and_touches_no_job(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "LOCK_WAIT_S", 0.2)

    async def go():
        first = make(tmp_path)
        db = first.state.svc.db
        async with first.router.lifespan_context(first):
            jid = db.insert("INSERT INTO jobs(type, title, status, params_json, plan_json, risk, requires_approval, created_by, created_at) VALUES ('switchover','x','running','{}','{}','high',1,'a',1)")
            second = make(tmp_path)
            with pytest.raises(RuntimeError, match="이미"):
                async with second.router.lifespan_context(second):
                    pass
            assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "running"
        third = make(tmp_path)              # the first has ended: its lock is gone, and the job it left is marked
        async with third.router.lifespan_context(third):
            assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "interrupted"
    asyncio.run(go())


def test_two_approvals_of_one_job_start_it_once(tmp_path):
    """Also when they come from two processes: the second one finds the row changed."""
    async def go():
        a, b = make(tmp_path).state.svc, make(tmp_path).state.svc
        jid = a.db.insert("INSERT INTO jobs(type, title, status, params_json, plan_json, risk, requires_approval, created_by, created_at) VALUES ('repl-check','x','awaiting-approval','{}','{}','low',1,'a',1)")
        started = []
        real = b.db.execute

        def execute(sql, params=()):
            if sql.startswith("UPDATE jobs SET status='queued'"):
                a.jobs.approve(jid, "admin1", None)         # in between the check and the change of the other one
            return real(sql, params)
        b.db.execute = execute
        a.jobs._start = b.jobs._start = lambda i, p: started.append(i)
        from dboc.jobs import PlanBlocked
        with pytest.raises(PlanBlocked):
            b.jobs.approve(jid, "admin1", None)
        assert started == [jid]
    asyncio.run(go())


def test_the_data_stays_locked_while_a_job_is_still_at_work(tmp_path, monkeypatch):
    """Found in the review: the lock was let go of at the start of the shutdown, and the next Controller called a job cut off that went on."""
    monkeypatch.setattr(app_mod, "LOCK_WAIT_S", 0.2)

    async def go():
        first = make(tmp_path)
        async with first.router.lifespan_context(first):
            busy = asyncio.create_task(asyncio.sleep(30))
            first.state.svc.jobs._tasks[1] = busy
        second = make(tmp_path)
        with pytest.raises(RuntimeError, match="이미"):
            async with second.router.lifespan_context(second):
                pass
        busy.cancel()
    asyncio.run(go())
