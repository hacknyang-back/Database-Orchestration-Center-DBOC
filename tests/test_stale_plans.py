"""A plan is only valid for the roles it was made for, and a finished deployment is not replayed (stand-in nodes, 모의 검증)."""
import json
import time

import pytest

from dboc.jobs import PlanBlocked
from dboc.mariadb import deploy, replication

from fakes import lab  # noqa: F401

CHANGED = "역할이 바뀌었습니다"
UUID = "aaaaaaaa-1111-2222-3333-444444444444"


def stub_plan(lab, monkeypatch, job_type):
    """Planning these needs a real server; what is under test comes after the plan."""
    d = lab.svc.jobs.definitions[job_type]

    async def plan(ctx):
        ctx.params.update(cluster_id=lab.cid, cluster_name="shop", primary_service_id=lab.sid["db-01"])
        ctx.host = lab.svc.db.one("SELECT * FROM hosts WHERE id=?", (lab.hid["db-01"],))
        return {"summary": job_type}
    monkeypatch.setattr(d, "plan", plan)
    monkeypatch.setattr(d, "title", lambda ctx: job_type)


def restore_plan(lab):
    b = lab.go("backup", cluster_id=lab.cid)["result"]["backup_id"]
    lab.svc.db.execute("UPDATE backups SET verify_status='verified' WHERE id=?", (b,))
    return lab.plan("restore", backup_id=b, databases=["shop"])


JOBS = {
    "restore": restore_plan,
    "drain": lambda lab: lab.plan("proxy-backend", layer_id=lab.layer, service_id=lab.sid["db-02"], action="drain"),
    "proxy-configure": lambda lab: lab.plan("proxy-configure", layer_id=lab.layer),
    "restart-replica": lambda lab: lab.plan("service-control", host_id=lab.hid["db-02"], action="restart"),
    "rejoin": lambda lab: lab.plan("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-02"]),
    "switchover": lambda lab: lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-03"]),
    "galera-create": lambda lab: lab.plan("galera-create", cluster_id=lab.cid),
    "add-replica": lambda lab: lab.plan("add-replica", cluster_id=lab.cid),
}


@pytest.mark.parametrize("job", JOBS)
def test_a_plan_made_before_a_role_change_does_nothing(lab, monkeypatch, job):
    lab.cluster(proxies=1)
    for t in ("galera-create", "add-replica"):
        stub_plan(lab, monkeypatch, t)
    jid = JOBS[job](lab)
    assert lab.switchover("db-02")["status"] == "succeeded"
    before, changes = len(lab.w.trace), len(lab.w.changes)
    with pytest.raises(PlanBlocked, match=CHANGED) as e:
        lab.finish(jid)
    assert "아무것도 실행하지 않았습니다" in str(e.value) and any("db-01" in r and "db-02" in r for r in ["; ".join(e.value.reasons)])
    assert len(lab.w.trace) == before and len(lab.w.changes) == changes and lab.w.max_writers == 1
    assert lab.primary() == "db-02" and lab.job(jid)["status"] == "awaiting-approval"
    assert lab.svc.jobs.cancel(jid, "admin1") == "cancelled", "the way out the message names"


def test_a_job_that_waited_for_the_role_change_does_nothing(lab):
    """Both were approved while the roles still matched: the second one waits for the first one's locks."""
    lab.cluster(proxies=1)
    jid = JOBS["drain"](lab)
    sw = lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])

    async def both():
        lab.svc.jobs.approve(sw, "admin1", "db-02")
        lab.svc.jobs.approve(jid, "admin1", "db-02")
        await lab.svc.jobs.wait(sw)
        await lab.svc.jobs.wait(jid)
    lab.run(both())
    j = lab.job(jid)
    assert lab.job(sw)["status"] == "succeeded" and j["status"] == "failed" and CHANGED in j["error"]
    assert set(j["steps"].values()) == {"not-run"} and lab.n["px-01"].writers() == ["db-02"], "db-02 is the writer now: draining it would stop all writes"


def test_a_mismatch_does_not_run_the_undo_of_a_job_that_did_nothing(lab, monkeypatch):
    lab.cluster()
    jid = restore_plan(lab)
    called = []

    async def undo(ctx):
        called.append(1)
    monkeypatch.setattr(lab.svc.jobs.definitions["restore"], "on_failure", undo)

    async def go():
        lab.svc.jobs.approve(jid, "admin1", "db-01")        # the roles change right after the check in approve()
        lab.svc.db.execute("UPDATE services SET desired_json=json_set(desired_json,'$.role','fenced') WHERE id=?", (lab.sid["db-03"],))
        await lab.svc.jobs.wait(jid)
    lab.run(go())
    j = lab.job(jid)
    assert j["status"] == "failed" and CHANGED in j["error"] and called == [] and lab.w.writers() == ["db-01"]


def test_a_role_change_while_the_plan_is_being_made_is_noticed(lab, monkeypatch):
    lab.cluster()
    d = lab.svc.jobs.definitions["restore"]
    real = d.plan

    async def slow(ctx):
        plan = await real(ctx)              # read everything, then the switchover finishes before the job is stored
        with lab.svc.db.transaction() as db:
            db.execute("UPDATE services SET desired_json=json_set(desired_json,'$.role','fenced') WHERE id=?", (lab.sid["db-03"],))
        return plan
    monkeypatch.setattr(d, "plan", slow)
    jid = restore_plan(lab)
    with pytest.raises(PlanBlocked, match=CHANGED):
        lab.finish(jid)


def test_unchanged_roles_and_plans_from_the_previous_version_still_run(lab):
    lab.cluster(proxies=1)
    assert lab.finish(JOBS["drain"](lab))["status"] == "succeeded"
    jid = lab.plan("proxy-backend", layer_id=lab.layer, service_id=lab.sid["db-02"], action="online")
    old = {k: v for k, v in lab.job(jid)["plan"].items() if not k.startswith("_")}
    lab.svc.db.execute("UPDATE jobs SET plan_json=? WHERE id=?", (json.dumps(old), jid))        # as 1.1.0 stored it
    assert lab.finish(jid)["status"] == "succeeded"


# ---- retry of a deployment ----------------------------------------------------------------------------------------------------

def deployment(lab, monkeypatch, job_type, status, state):
    """A job of this type that ended as `status`, on a server whose service is now in `state`. Preflight and marker are this deployment's."""
    now, db = time.time(), lab.svc.db

    async def facts(ctx):
        return {"os_id": "ubuntu", "os_version": "22.04", "os_codename": "jammy", "mem_kb": 4_000_000}

    async def marker(ssh):
        return {"deployment_uuid": UUID}
    for m in (deploy, replication):
        monkeypatch.setattr(m, "gather_facts", facts)
        monkeypatch.setattr(m, "read_marker", marker)
        monkeypatch.setattr(m, "evaluate", lambda *a, **k: [])
    host, params = ("solo", {"cluster_name": "solo"}) if job_type == "deploy-standalone" else ("db-03", {"cluster_id": lab.cid})
    params |= {"host_id": lab.hid[host], "deployment_uuid": UUID, "server_id": 1003, "gtid_domain_id": 0}
    db.execute("UPDATE services SET desired_json=json_set(desired_json,'$.status',?), monitor_secret_ref=? WHERE id=?",
               (state, f"db:{UUID}:dboc_monitor", lab.sid[host]))
    if job_type == "deploy-standalone":
        db.execute("UPDATE clusters SET desired_json=json_set(desired_json,'$.deployment_uuid',?) WHERE name='solo'", (UUID,))
    return db.insert("INSERT INTO jobs(type, title, status, host_id, params_json, created_by, created_at, started_at, finished_at) VALUES (?,?,?,?,?,?,?,?,?)",
                     (job_type, "d", status, lab.hid[host], json.dumps(params), "admin1", now, now, now))


@pytest.fixture()
def two_clusters(lab):
    lab.cluster()
    lab.cluster(("solo",), name="solo")
    return lab


@pytest.mark.parametrize("job_type", ["deploy-standalone", "add-replica"])
@pytest.mark.parametrize("state", ["deploying", "deploy-failed"])
def test_an_unfinished_deployment_can_still_be_retried(two_clusters, monkeypatch, job_type, state):
    r = two_clusters.api("POST", f"/api/jobs/{deployment(two_clusters, monkeypatch, job_type, 'failed', state)}/retry", {})
    assert r.status_code == 200 and r.json()["status"] == "awaiting-approval", r.text


@pytest.mark.parametrize("job_type", ["deploy-standalone", "add-replica"])
def test_an_old_failed_job_does_not_replay_a_deployment_that_succeeded_later(two_clusters, monkeypatch, job_type):
    """Replaying it would rewrite the role and the configuration of a server that is in use."""
    r = two_clusters.api("POST", f"/api/jobs/{deployment(two_clusters, monkeypatch, job_type, 'failed', 'deployed')}/retry", {})
    assert r.status_code == 409 and "이미 끝난" in r.text, r.text


def test_a_deployment_that_succeeded_is_not_retried_through_the_api(two_clusters, monkeypatch):
    jid = deployment(two_clusters, monkeypatch, "deploy-standalone", "succeeded", "deployed")
    for body in ({}, {"rotate_credentials": True}):
        assert two_clusters.api("POST", f"/api/jobs/{jid}/retry", body).status_code == 409
