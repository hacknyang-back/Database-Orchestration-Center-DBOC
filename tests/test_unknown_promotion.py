"""A promotion was sent and nobody knows whether it was applied: nothing DBOC does or advises may open a second writer (stand-in nodes, 모의 검증)."""
import json
import time

import pytest

from dboc import collector, dbcert, sqlwire
from dboc.jobs import PlanBlocked, Step
from dboc.mariadb import replication

from fakes import CNF, lab  # noqa: F401

OPEN, FREEZE = "read_only=OFF", "read_only=ON"


def unknown_switch(lab):
    """db-02 is the primary in fact; the Controller lost both the reply and the connection."""
    lab.w.fault("cut-lost", node=lab.n["db-02"], match=OPEN)
    j = lab.switchover()
    assert j["status"] == "failed" and lab.w.writers() == ["db-02"] and lab.primary() == "db-01"
    return j


def unknown_failover(lab):
    lab.n["db-01"].up = False
    lab.w.links()
    lab.w.fault("cut-lost", node=lab.n["db-02"], match=OPEN)
    j = lab.go("failover", cluster_id=lab.cid)
    assert j["status"] == "failed" and lab.w.writers() == ["db-02"] and lab.primary() == "db-01"
    lab.w.max_writers = 1
    return j


def verified_backup(lab):
    b = lab.go("backup", cluster_id=lab.cid)["result"]["backup_id"]
    assert lab.go("backup-verify", backup_id=b)["status"] == "succeeded"
    return b


def open_by_hand(lab):
    """Somebody opens db-01 on the server itself, against the advice: a start by itself leaves it closed since a switchover closes its file first."""
    remove_line(lab, "db-01")
    lab.n["db-01"].restart()
    lab.w.links()


def restart_plan(lab, name="db-01", action="restart"):
    return lab.job(lab.plan("service-control", host_id=lab.hid[name], action=action))


def after_step(lab, monkeypatch, job_type, key, call):
    """Run `call` between two steps, as something that happens on a server by itself."""
    d = lab.svc.jobs.definitions[job_type]
    real = d.steps

    def steps(ctx):
        out = []
        for s in real(ctx):
            async def fn(ctx, s=s):
                r = await s.fn(ctx)
                if s.key == key:
                    call()
                return r
            out.append(Step(s.key, s.title, fn, verify=s.verify))
        return out
    monkeypatch.setattr(d, "steps", steps)


# ---- plans made after it --------------------------------------------------------------------------------------------------------

def test_failover_does_not_pick_another_server_while_the_first_may_be_the_primary(lab):
    lab.cluster(proxies=1)
    unknown_failover(lab)
    r = lab.api("POST", f"/api/clusters/{lab.cid}/failover", {})            # what the button sends
    assert r.status_code == 409 and "db-02" in r.text and "확인되지 않았습니다" in r.text, r.text
    assert lab.w.writers() == ["db-02"] and lab.w.max_writers == 1


def test_a_first_candidate_that_is_proven_to_be_stopped_does_not_block_the_failover(lab):
    lab.cluster(proxies=1)
    unknown_failover(lab)
    lab.n["db-02"].up, lab.n["db-02"].ssh_up = False, True                 # systemd says it does not run
    jid = lab.plan("failover", cluster_id=lab.cid)
    assert "db-02" in lab.job(jid)["plan"]["warning"]
    assert lab.finish(jid)["status"] == "succeeded"
    assert lab.primary() == "db-03" and lab.role("db-02") == lab.role("db-01") == "fenced"
    lab.n["db-02"].reach = True
    lab.n["db-02"].restart()
    assert lab.w.writers() == ["db-03"] == lab.n["px-01"].writers()


def test_naming_another_candidate_is_possible_but_says_what_it_risks(lab):
    """Two servers are gone for good: the operator has to be able to go on."""
    lab.cluster(proxies=1)
    unknown_failover(lab)
    jid = lab.plan("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-03"])
    w = lab.job(jid)["plan"]["warning"]
    assert "db-02" in w and "쓰기 노드가 둘" in w and "잃습니다" in w
    lab.finish(jid)
    lab.w.aftermath()
    lab.n["db-02"].read_only = 0
    assert lab.n["px-01"].writers() == ["db-03"], "whatever db-02 does, the proxies do not send it anything"


def test_a_second_failover_that_fails_early_does_not_let_the_old_primary_back_in(lab):
    lab.cluster(proxies=1)
    unknown_failover(lab)
    lab.w.fault("refused", node=lab.n["db-03"], match="MASTER_GTID_WAIT")
    j = lab.go("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-03"])
    assert j["status"] == "failed" and "그대로 Primary입니다" not in j["log"] and "db-02" in j["result"]["attention"]["action"]
    lab.w.aftermath()                               # db-01 starts again, db-02 answers again
    lab.collect()
    assert lab.primary() == "db-02" and lab.w.writers() == ["db-02"] and lab.role("db-01") == "fenced"
    assert "ONLINE" not in lab.n["px-01"].status(lab.n["db-01"].addr) and lab.n["px-01"].writers() == ["db-02"]


def test_the_replan_after_the_candidate_took_writes_does_not_drop_them(lab):
    lab.cluster()
    lab.n["db-01"].up = False
    lab.w.links()
    lab.n["db-02"].reach = lab.n["db-02"].ssh_up = False                    # so db-03 is chosen
    lab.w.fault("cut-lost", node=lab.n["db-03"], match=OPEN)
    j = lab.go("failover", cluster_id=lab.cid)
    lab.w.app_write(lab.n["db-03"], 500)
    lab.n["db-03"].restart()                                                # its config file still says read_only = ON
    for n in ("db-02", "db-03"):
        lab.n[n].reach = lab.n[n].ssh_up = True
    lab.collect()
    with pytest.raises(PlanBlocked) as e:
        lab.plan("failover", cluster_id=lab.cid)
    assert any("db-03" in r and "errant" in r for r in e.value.reasons)
    assert "db-03" in j["result"]["attention"]["action"] and "read_only = ON 줄을 지우고" in j["result"]["attention"]["action"]
    lab.n["db-03"].files[CNF] = lab.n["db-03"].files[CNF].replace("read_only = ON\n", "")       # as the instruction says
    lab.n["db-03"].restart()
    lab.collect()
    assert lab.primary() == "db-03" and lab.w.lost_writes(lab.n["db-03"]) == [] and lab.w.writers() == ["db-03"]


def test_a_failover_candidate_that_took_writes_before_it_closed_stays_the_primary(lab):
    lab.cluster(proxies=1)
    lab.w.traffic = True
    lab.n["db-01"].up = False
    lab.w.links()
    lab.w.fault("lost", node=lab.n["db-02"], match=OPEN)
    lab.w.fault("call", node=lab.n["db-02"], match="PROCESSLIST", call=lambda: lab.w.set_read_only(lab.n["db-02"], True))
    j = lab.go("failover", cluster_id=lab.cid)
    lab.w.traffic = False
    assert "그대로 Primary입니다" not in j["log"] and lab.role("db-01") == "fenced" and lab.primary() == "db-02"
    assert lab.w.writers() == ["db-02"] and lab.w.lost_writes(lab.n["db-02"]) == []
    lab.n["db-01"].restart()
    assert lab.n["px-01"].writers() == ["db-02"]


def test_replicas_that_follow_somebody_else_are_no_proof_that_the_primary_is_down(lab):
    """db-02 became the primary, db-03 still points to db-01. Only the Controller loses db-02: it lives and holds writes nobody else has."""
    lab.cluster(proxies=1)
    lab.w.fault("refused", node=lab.n["db-01"], match="^STOP ALL")
    assert lab.switchover()["status"] == "failed" and lab.primary() == "db-02"
    lab.w.app_write(lab.n["db-02"], 700)
    lab.n["db-01"].up = False
    lab.n["db-02"].reach = lab.n["db-02"].ssh_up = False
    lab.w.links()
    lab.w.max_writers = 1
    with pytest.raises(PlanBlocked) as e:
        lab.plan("failover", cluster_id=lab.cid)
    assert any("db-03" in r and "db-02에서 복제하고 있지 않" in r for r in e.value.reasons), e.value.reasons
    assert lab.w.writers() == ["db-02"] and lab.w.max_writers == 1
    w = lab.job(lab.plan("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-03"]))["plan"]["warning"]
    assert "db-02에서 복제하고 있지 않" in w and "잃" in w and "둘" in w


# ---- plans made before it -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("what", ["switchover", "restore", "restart"])
def test_a_plan_made_before_it_is_refused(lab, what):
    lab.cluster()
    jid = {"switchover": lambda: lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-03"]),
           "restore": lambda: lab.plan("restore", backup_id=verified_backup(lab)),
           "restart": lambda: restart_plan(lab)["id"]}[what]()
    unknown_switch(lab)
    with pytest.raises(PlanBlocked) as e:
        lab.finish(jid)
    assert any("db-02" in r for r in e.value.reasons), e.value.reasons
    assert lab.w.writers() == ["db-02"] and lab.w.max_writers == 1


@pytest.mark.parametrize("job", ["switchover", "restore"])
def test_a_primary_that_is_already_closed_is_not_opened_by_a_job_that_stops_early(lab, job):
    """Somebody closed it after the plan was made; the undo of this job must not open it."""
    lab.cluster()
    jid = lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"]) if job == "switchover" else lab.plan("restore", backup_id=verified_backup(lab))
    lab.w.set_read_only(lab.n["db-01"], True)
    lab.w.fault("refused", match="MASTER_GTID_WAIT|upload")
    j = lab.finish(jid)
    assert j["status"] == "failed" and "이미 read_only" in j["error"] and lab.w.writers() == []


# ---- what the screens advise ----------------------------------------------------------------------------------------------------

def test_a_later_job_does_not_hide_the_open_question(lab):
    lab.cluster()
    unknown_switch(lab)
    before = lab.n["db-01"].state()
    j = lab.go("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-03"])
    assert j["status"] == "failed" and lab.n["db-01"].state() == before, "the check must not write to a primary that is closed"
    a = next(a for a in lab.alerts() if a["what"] == "쓰기 가능한 노드 없음")
    assert "\ndb-02에 연결되면" in a["action"] and any("db-02에 연결되면" in n for n in restart_plan(lab)["plan"]["notes"])
    lab.w.aftermath()
    lab.w.app_write(lab.n["db-02"], 900)
    lab.collect()
    assert lab.primary() == "db-02"
    assert lab.go("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-01"])["status"] == "succeeded"


def test_the_restart_plan_warns_before_the_next_collection_too(lab):
    lab.cluster()
    unknown_switch(lab)
    assert any("db-02에 연결되면" in n for n in restart_plan(lab)["plan"]["notes"])


def test_starting_the_old_primary_needs_an_approval_while_the_question_is_open(lab):
    lab.cluster()
    unknown_switch(lab)
    lab.n["db-01"].up = False
    j = restart_plan(lab, action="start")
    assert j["status"] == "awaiting-approval" and lab.w.writers() == ["db-02"] and any("db-02에 연결되면" in n for n in j["plan"]["notes"])


def test_there_is_a_way_on_when_the_candidate_never_comes_back(lab):
    lab.cluster()
    j = unknown_switch(lab)
    assert "돌아오지 않으면" in j["result"]["attention"]["action"]
    lab.n["db-02"].up = False                       # confirmed on the server: it is off and stays off
    assert lab.finish(restart_plan(lab)["id"])["status"] == "succeeded"
    lab.collect()
    assert lab.w.writers() == ["db-01"]
    j = lab.switchover("db-03")
    assert j["status"] == "succeeded", (j["error"], j["log"])
    assert lab.w.writers() == ["db-03"] and lab.w.max_writers == 1


def test_there_is_a_way_on_when_the_failed_primary_comes_back_first(lab):
    """The fence made it read-only and the replicas follow it again, so another failover is refused."""
    lab.cluster()
    lab.n["db-01"].up = False
    lab.w.links()
    lab.w.fault("crash", node=lab.n["db-02"], match=OPEN)
    j = lab.go("failover", cluster_id=lab.cid)
    assert j["status"] == "failed"
    lab.w.aftermath()
    a = next(a for a in lab.alerts() if a["what"] == "쓰기 가능한 노드 없음")["action"]
    with pytest.raises(PlanBlocked, match="Failover 조건"):
        lab.plan("failover", cluster_id=lab.cid)
    assert "db-01가 이미 돌아와" in a and "db-02의 '재합류' 계획" in a and "db-01의 " + CNF in a
    jid = lab.plan("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-02"])
    lab.n["db-01"].files[CNF] = lab.n["db-01"].files[CNF].replace("read_only = ON\n", "")
    lab.n["db-01"].restart()
    lab.w.links()
    lab.collect()
    assert lab.finish(jid)["status"] == "succeeded" and lab.w.writers() == ["db-01"] == [lab.primary()] and lab.alerts() == []


def test_a_closed_primary_is_still_reported_when_a_fenced_server_is_writable(lab):
    lab.cluster()
    lab.n["db-01"].up = lab.n["db-01"].ssh_up = False                      # so the fence could not reach its config file
    lab.w.links()
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded"
    jid = lab.plan("restore", backup_id=verified_backup(lab))
    lab.w.fault("lost", node=lab.n["db-02"], match=FREEZE)
    assert lab.finish(jid)["status"] == "failed"
    lab.w.aftermath()
    a = {a["what"]: a["action"] for a in lab.alerts()}
    assert lab.w.writers() == ["db-01"] and "db-02의 MariaDB" not in a["격리된 구 Primary"]
    text = a["Primary가 읽기 전용"]
    assert text.index("db-01의 MariaDB를 DBOC에서 중지") < text.index("db-02의 MariaDB를 DBOC에서 다시 시작") < text.index("db-01에 '재합류'")
    lab.w.max_writers = 0
    for name, action in (("db-01", "stop"), ("db-02", "restart")):
        assert lab.finish(restart_plan(lab, name, action)["id"])["status"] == "succeeded"
    lab.w.links()
    assert lab.go("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-01"])["status"] == "succeeded"
    assert lab.w.writers() == ["db-02"] and lab.w.max_writers == 1


def test_a_recorded_promotion_names_everything_that_is_left(lab, monkeypatch):
    lab.cluster(proxies=1)
    lab.w.fault("died-lost", node=lab.n["db-02"], match=OPEN)
    j = lab.switchover()
    lab.boot()
    lab.collect()
    assert lab.primary() == "db-02"
    said = lab.events("관측으로 확인")[0]["detail"]
    fenced = next(a for a in lab.alerts() if a["what"] == "격리된 구 Primary")
    for text in (said, fenced["action"], lab.job(j["id"])["result"]["attention"]["action"]):
        assert "db-01" in text and "재합류" in text and "db-02의 " + CNF in text and "재구성" in text, text
    assert any("read_only = ON" in n and "막힙니다" in n for n in restart_plan(lab, "db-02")["plan"]["notes"])
    d = lab.svc.jobs.definitions["proxy-configure"]
    real = d.steps
    monkeypatch.setattr(d, "steps", lambda ctx: [s for s in real(ctx) if s.key == "apply"])
    assert lab.go("proxy-configure", layer_id=lab.layer)["status"] == "succeeded"
    lab.n["db-01"].restart()
    assert lab.n["px-01"].writers() == ["db-02"]


def test_reopening_a_primary_whose_config_file_still_closes_it(lab):
    """It was promoted, but its file was never changed: a restart alone does not open it."""
    lab.cluster()
    b = verified_backup(lab)
    lab.w.fault("died-lost", node=lab.n["db-02"], match=OPEN)
    lab.switchover()
    lab.boot()
    lab.collect()
    assert lab.primary() == "db-02" and "read_only = ON" in lab.n["db-02"].files[CNF]
    jid = lab.plan("restore", backup_id=b)
    lab.w.fault("lost", node=lab.n["db-02"], match=FREEZE)
    a = lab.finish(jid)["result"]["attention"]["action"]
    j = lab.finish(restart_plan(lab, "db-02")["id"])
    assert j["status"] == "failed" and "쓰기를 받지 않" in j["error"] and lab.w.writers() == []
    assert "그래도 읽기 전용이면" in a and CNF in a


def test_an_interruption_that_was_settled_long_ago_blocks_nothing(lab):
    """Also one of the previous version, which recorded nothing about it."""
    lab.cluster()
    t = time.time() - 9999
    j = lab.svc.db.insert("INSERT INTO jobs(type, title, status, cluster_id, params_json, created_by, created_at, started_at, finished_at) VALUES ('switchover','s','interrupted',?,?,'a',?,?,?)",
                          (lab.cid, json.dumps({"cluster_id": lab.cid, "old_primary_service_id": lab.sid["db-01"], "candidate_service_id": lab.sid["db-02"]}), t, t, t))
    lab.svc.db.insert("INSERT INTO job_steps(job_id, seq, key, title, status) VALUES (?,1,'promote','p','interrupted')", (j,))
    lab.collect()
    assert replication.open_promotion(lab.svc.db, lab.cid) is None
    lab.n["db-01"].up = False
    lab.w.links()
    lab.collect()
    assert lab.go("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-03"])["status"] == "succeeded"


# ---- the write stop is checked again before the step that cannot be taken back --------------------------------------------------

def test_a_primary_that_was_opened_during_the_catch_up_is_not_replaced(lab):
    lab.cluster()
    lab.w.traffic = True
    lab.w.fault("call", node=lab.n["db-02"], match="MASTER_GTID_WAIT", call=lambda: open_by_hand(lab))
    j = lab.switchover()
    assert j["status"] == "failed" and "다시 쓰기를 받았습니다" in j["error"]
    assert lab.w.writers() == ["db-01"] == [lab.primary()] and lab.w.max_writers == 1 and lab.w.lost_writes(lab.n["db-01"]) == []


def test_an_old_primary_that_restarts_while_it_is_demoted_stays_closed(lab):
    lab.cluster(proxies=1)
    old = lab.n["db-01"]
    lab.w.fault("call", node=old, match="CHANGE MASTER", call=old.restart)
    j = lab.switchover()
    assert lab.w.writers() == ["db-02"] == [lab.primary()] == lab.n["px-01"].writers() and lab.w.max_writers == 1, (j["status"], j["error"])


def test_a_primary_that_restarted_after_the_write_stop_is_not_overwritten(lab, monkeypatch):
    lab.cluster()
    jid = lab.plan("restore", backup_id=verified_backup(lab))

    def crash():
        lab.n["db-01"].restart()
        lab.w.app_write(lab.n["db-01"], 60)
    after_step(lab, monkeypatch, "restore", "freeze", crash)
    j = lab.finish(jid)
    assert j["status"] == "failed" and "쓰기 중지가 풀렸습니다" in j["error"] and 60 in lab.n["db-01"].data["shop"]["orders"]


# ---- the end of a restore -------------------------------------------------------------------------------------------------------

def test_a_lost_reply_at_the_very_end_of_a_restore_is_not_a_failure(lab):
    lab.cluster()
    jid = lab.plan("restore", backup_id=verified_backup(lab))
    lab.w.fault("lost", node=lab.n["db-01"], match=OPEN)
    j = lab.finish(jid)
    assert j["status"] == "succeeded" and lab.w.writers() == ["db-01"], (j["error"], j["log"])


@pytest.mark.parametrize("mode", ["died", "died-lost", "cut"])
def test_a_finished_restore_only_asks_to_open_the_writes(lab, mode):
    lab.cluster()
    b = verified_backup(lab)
    lab.w.app_write(lab.n["db-01"], 77)
    jid = lab.plan("restore", backup_id=b)
    lab.w.fault(mode, node=lab.n["db-01"], match=OPEN)
    lab.finish(jid)
    if mode != "cut":
        lab.boot()
    a = lab.job(jid)["result"]["attention"]
    assert "검증까지 끝났고" in a["why"] and "일부만" not in a["why"] and "사본" not in a["action"] and "다시 시작" in a["action"]


def test_a_replica_that_cannot_be_checked_after_the_load_leaves_both_ways_open(lab):
    lab.cluster()
    b = verified_backup(lab)
    jid = lab.plan("restore", backup_id=b)
    lab.w.fault("refused", node=lab.n["db-03"], match="MASTER_GTID_WAIT", nth=2)
    j = lab.finish(jid)
    a = j["result"]["attention"]
    assert j["status"] == "failed" and "db-01의 데이터는 백업과 같습니다" in a["why"] and "그대로 쓰려면" in a["action"] and "되돌리려면" in a["action"]


def test_a_primary_that_restarts_while_the_dump_is_loaded(lab):
    """Its writes are open again: the instructions must not ask to restart it, and following them brings the copy back."""
    lab.cluster()
    b = verified_backup(lab)
    lab.w.app_write(lab.n["db-01"], 50)
    jid = lab.plan("restore", backup_id=b)
    lab.w.fault("call", node=lab.n["db-01"], match="upload", call=lambda: lab.w.fault("lost", node=lab.n["db-01"], match="upload"))
    lab.w.fault("call", node=lab.n["db-01"], match="upload", call=lab.n["db-01"].restart)
    lab.w.faults.reverse()
    j = lab.finish(jid)
    a = j["result"]["attention"] if "attention" in j["result"] else None
    assert j["status"] == "failed" and a and "쓰기가 이미 열려 있습니다" in a["why"] and "다시 시작" not in a["action"] and "쓰기를 막은 뒤" in a["action"]
    pre = j["result"]["pre_restore_backup_id"]
    assert lab.go("backup-verify", backup_id=pre)["status"] == "succeeded"
    assert lab.go("restore", backup_id=pre)["status"] == "succeeded" and 50 in lab.n["db-01"].data["shop"]["orders"]


# ---- smaller ones of the same kind ----------------------------------------------------------------------------------------------

def test_a_lost_reply_when_the_replica_is_paused_for_a_copy_does_not_leave_it_paused(lab):
    lab.cluster()
    lab.w.fault("lost", match="STOP SLAVE SQL_THREAD")
    assert lab.go("backup", cluster_id=lab.cid)["status"] == "failed"
    assert {n: lab.n[n].channel["sql"] for n in ("db-02", "db-03")} == {"db-02": "Yes", "db-03": "Yes"}


def test_a_fenced_server_is_not_a_switchover_candidate(lab):
    lab.cluster()
    lab.n["db-01"].up = False
    lab.w.links()
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded"
    jid = lab.plan("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-01"])
    lab.w.fault("call", node=lab.n["db-01"], match="CHANGE MASTER", call=lambda: lab.svc.jobs.cancel(jid, "admin1"))
    assert lab.finish(jid)["status"] == "cancelled" and lab.role("db-01") == "fenced"       # connected, but its rejoin did not finish
    with pytest.raises(PlanBlocked) as e:
        lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-01"])
    assert any("격리" in r and "재합류" in r for r in e.value.reasons)


def test_a_proxy_that_does_not_list_a_returned_server_is_reported(lab):
    lab.cluster(proxies=1)
    lab.n["db-01"].up = False
    lab.w.links()
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded"
    p, a = lab.n["px-01"], lab.n["db-01"].addr
    p.memory, p.loaded = ([r for r in rows if r["host"] != a] for rows in (p.memory, p.loaded))
    j = lab.go("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-01"])
    assert j["status"] == "succeeded" and a in j["log"] and "재구성" in j["log"]


# ---- several jobs in a row ------------------------------------------------------------------------------------------------------

def stopped_after_promotion(lab):
    """db-02 was promoted and its config file opened, the Controller died before it recorded that, then db-02's mariadbd stopped (its server answers)."""
    lab.n["db-01"].up = False
    lab.w.links()
    lab.w.fault("died", node=lab.n["db-03"], match="CHANGE MASTER")
    lab.go("failover", cluster_id=lab.cid)
    lab.w.app_write(lab.n["db-02"], 700)
    lab.n["db-02"].up = False
    lab.w.links()
    lab.boot()
    lab.w.max_writers = 0


@pytest.mark.parametrize("sql,how", [(OPEN, "refused"), ("RESET SLAVE ALL", "refused"), ("MASTER_GTID_WAIT", "refused"), ("MASTER_GTID_WAIT", "died")])
def test_a_second_failover_that_ends_without_a_promotion_leaves_the_first_question_open(lab, sql, how):
    lab.cluster(proxies=1)
    stopped_after_promotion(lab)
    jid = lab.plan("failover", cluster_id=lab.cid)
    lab.w.fault(how, node=lab.n["db-03"], match=sql)
    lab.finish(jid)
    if how == "died":
        lab.boot()
    a = lab.job(jid)["result"]["attention"]["action"]
    assert "그대로 Primary입니다" not in a and "구 Primary db-01를 켜지 마세요" in a
    lab.n["db-01"].restart()
    assert lab.w.writers() == [] and "read_only = ON" in lab.n["db-01"].files[CNF]
    lab.n["db-02"].files[CNF] = lab.n["db-02"].files[CNF].replace("read_only = ON\n", "")            # as the instruction says
    lab.n["db-02"].restart()
    lab.w.links()
    lab.collect()
    assert lab.primary() == "db-02" and lab.w.writers() == ["db-02"] and lab.w.max_writers == 1
    if how == "died":                       # nobody took back what the fence did to the access layer: closed, and said so
        assert lab.n["px-01"].writers() == [] and "재구성" in replication.open_action(lab.svc.db, lab.cid)
    else:
        assert lab.n["px-01"].writers() == ["db-02"]


def test_a_server_that_was_set_aside_starts_read_only(lab):
    lab.cluster(proxies=1)
    stopped_after_promotion(lab)
    assert "read_only = ON" not in lab.n["db-02"].files[CNF]
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded" and lab.primary() == "db-03"
    lab.n["db-02"].restart()
    assert lab.w.writers() == ["db-03"] and lab.w.max_writers == 1


def abandoned(lab, ssh=True):
    """db-02 was promoted, then lost; the operator went on with db-01 as documented. ssh=False: db-02's config file could not be closed."""
    lab.w.fault("died-lost", node=lab.n["db-01"], match="^START SLAVE")
    lab.switchover()
    lab.n["db-02"].up = False
    lab.w.links()
    lab.boot()
    lab.collect()
    lab.n["db-02"].ssh_up = ssh             # False: its config file cannot be closed
    assert lab.finish(restart_plan(lab)["id"])["status"] == "succeeded"
    lab.n["db-02"].ssh_up = True
    lab.w.links()
    lab.collect()
    for row in range(800, 805):
        lab.w.app_write(lab.n["db-01"], row)


def test_an_abandoned_candidate_is_not_recorded_as_the_primary_later(lab):
    lab.cluster()
    b = verified_backup(lab)
    abandoned(lab, ssh=False)               # it can still come back writable
    jid = lab.plan("restore", backup_id=b)
    lab.w.fault("lost", node=lab.n["db-01"], match=FREEZE)
    lab.finish(jid)
    lab.n["db-02"].restart()
    lab.w.links()
    assert any(a["what"] == "Primary가 아닌 노드가 쓰기 가능" and a["host"] == "db-02" for a in lab.alerts())
    assert lab.primary() == "db-01" and lab.role("db-01") == "primary"


def test_the_advice_of_a_settled_question_does_not_come_back(lab):
    lab.cluster()
    b = verified_backup(lab)
    unknown_switch(lab)
    lab.n["db-02"].up = False
    assert lab.finish(restart_plan(lab)["id"])["status"] == "succeeded"
    lab.collect()
    jid = lab.plan("restore", backup_id=b)
    lab.w.fault("lost", node=lab.n["db-01"], match=FREEZE)
    own = lab.finish(jid)["result"]["attention"]["action"]
    a = next(a for a in lab.alerts() if a["what"] == "쓰기 가능한 노드 없음")["action"]
    assert a.startswith(own) and "db-02" not in a


def test_a_candidate_seen_following_the_primary_settles_the_question_for_good(lab):
    lab.cluster()
    lab.w.fault("died", node=lab.n["db-02"], match="STOP ALL")
    lab.switchover()
    lab.boot()
    lab.w.aftermath()
    lab.collect()
    assert lab.finish(restart_plan(lab)["id"])["status"] == "succeeded"
    lab.w.links()
    lab.collect()
    lab.n["db-01"].up = False
    lab.n["db-02"].reach = lab.n["db-02"].ssh_up = False
    lab.w.links()
    lab.collect()
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded" and lab.primary() == "db-03"


def test_a_primary_that_was_opened_by_hand_does_not_settle_the_question(lab):
    """Nobody made sure that db-02 is off."""
    lab.cluster()
    unknown_switch(lab)
    open_by_hand(lab)
    lab.collect()
    lab.n["db-01"].up = False
    lab.w.links()
    lab.collect()
    with pytest.raises(PlanBlocked) as e:
        lab.plan("failover", cluster_id=lab.cid)
    assert e.value.reasons == [replication._both_action("db-01", "db-02")]


def test_retrying_an_automatic_choice_chooses_again(lab):
    lab.cluster()
    lab.n["db-01"].up = False
    lab.w.links()
    lab.n["db-02"].reach = lab.n["db-02"].ssh_up = False
    lab.w.fault("refused", node=lab.n["db-03"], match="MASTER_GTID_WAIT")
    first = lab.go("failover", cluster_id=lab.cid)
    lab.n["db-02"].reach = lab.n["db-02"].ssh_up = True
    lab.w.links()
    lab.collect()
    lab.w.fault("cut-lost", node=lab.n["db-02"], match=OPEN)
    assert lab.go("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])["status"] == "failed"
    r = lab.api("POST", f"/api/jobs/{first['id']}/retry", {})
    assert r.status_code == 409 and "확인되지 않았습니다" in r.text, r.text


def test_a_first_candidate_that_is_closed_and_behind_does_not_block_the_better_one(lab):
    lab.cluster()
    lab.n["db-02"].channel["io"] = "Connecting"
    for row in (11, 12, 13):
        lab.w.app_write(lab.n["db-01"], row)
    lab.w.replicate()
    lab.n["db-01"].up = False
    lab.n["db-03"].reach = lab.n["db-03"].ssh_up = False
    lab.w.links()
    lab.w.fault("cut", node=lab.n["db-02"], match=OPEN)
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "failed"
    for n in ("db-02", "db-03"):
        lab.n[n].reach = lab.n[n].ssh_up = True
    lab.w.links()
    lab.collect()
    j = lab.go("failover", cluster_id=lab.cid)
    assert j["status"] == "succeeded", (j["error"], j["log"])
    assert lab.primary() == "db-03" and lab.w.writers() == ["db-03"] and lab.w.lost_writes(lab.n["db-03"]) == []
    assert lab.n["db-02"].channel["master"] == lab.n["db-03"].addr


def test_two_attempts_that_stopped_early_leave_both_candidates_usable(lab):
    lab.cluster()
    lab.n["db-01"].up = False
    lab.w.links()
    for name in ("db-02", "db-03"):
        lab.w.fault("refused", node=lab.n[name], match=OPEN)
        assert lab.go("failover", cluster_id=lab.cid, candidate_service_id=lab.sid[name])["status"] == "failed"
    j = lab.go("failover", cluster_id=lab.cid)
    assert j["status"] == "succeeded", (j["error"], j["log"])
    w = j["plan"]["warning"]                # both lost their channel, nothing else is wrong
    assert w.endswith("그 뒤 db-01가 받은 쓰기가 있으면 잃습니다.") and "확인되지 않" not in w and lab.w.max_writers == 1


def test_a_write_stop_that_is_applied_late_is_not_reported_as_open(lab):
    lab.cluster()
    jid = lab.plan("restore", backup_id=verified_backup(lab))
    lab.w.fault("late", node=lab.n["db-01"], match=FREEZE)
    j = lab.finish(jid)
    lab.w.aftermath()
    assert lab.w.writers() == ["db-01"] if "쓰기는 열려 있습니다" in j["log"] else "다시 시작" in j["result"]["attention"]["action"]


def test_advice_that_was_followed_is_not_shown_again(lab):
    lab.cluster()
    lab.w.fault("refused", node=lab.n["db-03"], match="CHANGE MASTER")
    assert lab.switchover()["result"]["left"] == ["db-03"]
    assert "db-03에 '재합류'" in replication.open_action(lab.svc.db, lab.cid)
    assert lab.go("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-03"])["status"] == "succeeded"
    lab.w.set_read_only(lab.n["db-02"], True)
    a = next(a for a in lab.alerts() if a["what"] == "쓰기 가능한 노드 없음")["action"]
    assert "재합류" not in a and "db-02의 MariaDB를 DBOC에서 다시 시작" in a


def test_only_the_servers_that_are_left_are_named(lab):
    lab.cluster()
    lab.w.fault("died-lost", node=lab.n["db-02"], match=OPEN)
    lab.switchover()
    lab.boot()
    lab.collect()
    assert "db-01, db-03에 '재합류'" in replication.open_action(lab.svc.db, lab.cid)
    for name, left in (("db-01", "db-03에 '재합류'"), ("db-03", CNF)):
        assert lab.go("rejoin", cluster_id=lab.cid, service_id=lab.sid[name])["status"] == "succeeded"
        a = replication.open_action(lab.svc.db, lab.cid)
        assert left in a and "db-01" not in a and CNF in a


@pytest.mark.parametrize("fence_reached", [True, False])
def test_a_failed_primary_that_comes_back_before_the_promotion_stays_the_primary(lab, fence_reached):
    """The first check found it down; applying the relay log can take a minute."""
    lab.cluster(proxies=1)
    old = lab.n["db-01"]
    old.up, old.ssh_up = False, fence_reached
    lab.w.links()
    lab.w.fault("call", node=lab.n["db-02"], match="MASTER_GTID_WAIT", call=old.restart)
    j = lab.go("failover", cluster_id=lab.cid)
    assert j["status"] == "failed" and "다시 응답합니다" in j["error"]
    lab.collect()
    assert lab.w.writers() == ["db-01"] == [lab.primary()] == lab.n["px-01"].writers() and lab.w.max_writers == 1
    assert "read_only = ON" not in old.files[CNF]
    if fence_reached:
        assert "attention" not in j["result"]
        return
    # it started with a new certificate and SSH cannot confirm that: DBOC does not go in, says so, and is content when SSH is back
    assert "인증서" in j["result"]["attention"]["why"] and replication.open_action(lab.svc.db, lab.cid)
    old.ssh_up = True
    lab.w.clock.offset += dbcert.REFUSED_S + 1
    lab.collect()
    lab.collect()
    assert lab.alerts() == [] and not replication.open_action(lab.svc.db, lab.cid) and lab.w.writers() == ["db-01"] and lab.w.max_writers == 1


@pytest.mark.parametrize("advice,first", [(replication._unknown_switch, "db-01를 다른 방법으로 열지 마세요"), (replication._unknown_failover, "구 Primary db-01를 켜지 마세요")])
def test_the_advice_starts_with_what_must_not_be_done_and_has_one_case_per_line(advice, first):
    lines = advice("db-01", "db-02")[1].split("\n")
    assert first in lines[0] and "db-02에 연결되면 —" in lines[1] and any(x.startswith("db-02가 돌아오지 않으면 —") for x in lines)
    assert all(len(x) < 260 for x in lines), [len(x) for x in lines]


# ---- what an old attempt proves later ---------------------------------------------------------------------------------------

def cut_off(lab, *names):
    """Alive and in use, but the Controller cannot reach them."""
    for name in names:
        lab.n[name].reach = lab.n[name].ssh_up = False


@pytest.mark.parametrize("seen", [True, False])
@pytest.mark.parametrize("kind", ["switchover", "failover"])
def test_a_candidate_left_without_a_channel_says_nothing_about_a_primary_that_worked_since(lab, kind, seen):
    lab.cluster(proxies=1)
    lab.w.fault("refused", node=lab.n["db-02"], match=OPEN)
    if kind == "failover":
        lab.n["db-01"].up = False
        lab.w.links()
        if not seen:                        # back before the job looks at it once more
            lab.w.fault("call", node=lab.n["db-02"], match="RESET SLAVE ALL", call=lab.n["db-01"].restart)
    assert lab.go(kind, cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])["status"] == "failed"
    lab.n["db-01"].up or lab.n["db-01"].restart()
    lab.w.links()
    assert lab.w.writers() == ["db-01"] and lab.n["db-02"].channel is None
    if seen:
        lab.collect()
    for row in (900, 901, 902):
        lab.w.app_write(lab.n["db-01"], row)
    cut_off(lab, "db-01", "db-03")
    lab.collect()
    with pytest.raises(PlanBlocked) as e:
        lab.plan("failover", cluster_id=lab.cid)
    assert any("candidate_service_id" in r and "db-01" in r for r in e.value.reasons), e.value.reasons
    warning = lab.job(lab.plan("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"]))["plan"]["warning"]
    assert "살아 있으면 쓰기 노드가 둘이 되고" in warning


@pytest.mark.parametrize("when", ["before", "after the check", "ssh lost"])
def test_a_server_set_aside_because_it_was_stopped_must_still_be_stopped(lab, when):
    lab.cluster(proxies=1)
    stopped_after_promotion(lab)
    jid = lab.plan("failover", cluster_id=lab.cid)
    aside = lab.n["db-02"]

    def back():
        aside.restart()
        aside.reach = aside.ssh_up = False
    if when == "before":
        back()
    elif when == "ssh lost":
        lab.w.fault("call", node=lab.n["px-01"], match="LOAD MYSQL SERVERS", call=lambda: setattr(aside, "ssh_up", False))
    else:
        lab.w.fault("call", node=lab.n["px-01"], match="LOAD MYSQL SERVERS", call=back)
    j = lab.finish(jid)
    assert j["status"] == "failed" and "db-02" in j["error"], (j["error"], j["log"])
    assert lab.w.max_writers <= 1 and "db-03" not in lab.w.writers()


def test_a_promotion_whose_writes_reached_a_replica_is_not_called_off(lab):
    lab.cluster()
    lab.n["db-01"].up = False
    lab.w.links()
    lab.w.fault("died-lost", node=lab.n["db-03"], match="START SLAVE|START ALL")
    lab.go("failover", cluster_id=lab.cid)
    lab.w.links()
    lab.w.app_write(lab.n["db-02"], 700)
    lab.w.replicate()
    lab.n["db-02"].up = False
    lab.w.links()
    lab.boot()
    lab.w.fault("refused", node=lab.n["db-03"], match=OPEN)
    assert lab.go("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-03"])["status"] == "failed"
    lab.n["db-02"].restart()                # read-only: the second job closed its config file
    lab.w.links()
    lab.collect()
    j = lab.go("failover", cluster_id=lab.cid)
    assert j["status"] == "succeeded" and lab.primary() == "db-02" and lab.w.lost_writes(lab.n["db-02"]) == []


def test_a_retry_of_a_job_from_the_released_version_chooses_again(lab):
    lab.cluster()
    lab.n["db-01"].up = False
    lab.w.links()
    cut_off(lab, "db-02")
    lab.w.fault("refused", node=lab.n["db-03"], match="MASTER_GTID_WAIT")
    first = lab.go("failover", cluster_id=lab.cid)
    lab.svc.db.execute("UPDATE jobs SET params_json=json_remove(params_json, '$.named') WHERE id=?", (first["id"],))
    lab.n["db-02"].reach = lab.n["db-02"].ssh_up = True
    lab.w.links()
    lab.collect()
    lab.w.fault("cut-lost", node=lab.n["db-02"], match=OPEN)
    lab.go("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    assert lab.api("POST", f"/api/jobs/{first['id']}/retry", {}).status_code == 409


# ---- both servers took writes: the operator chooses ---------------------------------------------------------------------------

def both_took_writes(lab, kind):
    """The promotion of db-02 is unknown, db-01 comes back writable (by itself, or opened by hand after a switchover), then db-02 answers."""
    lab.cluster(proxies=1)
    if kind == "failover":
        lab.n["db-01"].ssh_up = False       # its config file could not be closed
        unknown_failover(lab)
        lab.n["db-01"].ssh_up = True
    else:
        unknown_switch(lab)
    lab.w.app_write(lab.n["db-02"], 700)
    open_by_hand(lab)
    lab.collect()
    lab.n["db-02"].reach = lab.n["db-02"].ssh_up = True
    lab.collect()


@pytest.mark.parametrize("kind", ["switchover", "failover"])
def test_the_operator_can_keep_the_candidate_when_both_took_writes(lab, kind):
    both_took_writes(lab, kind)
    assert lab.primary() == "db-01"
    a = replication.open_action(lab.svc.db, lab.cid)
    assert "관측되면 DBOC가 새 Primary로 기록합니다" not in a and "db-02를 계속 쓰려면 — db-01의 MariaDB를 멈" in a
    lab.n["db-01"].up = False
    lab.w.links()
    lab.collect()
    for cand in ({}, {"candidate_service_id": lab.sid["db-03"]}):
        with pytest.raises(PlanBlocked) as e:
            lab.plan("failover", cluster_id=lab.cid, **cand)
        assert "기록했습니다" not in str(e.value) and "db-02를 계속 쓰려면" in e.value.reasons[0] and lab.primary() == "db-01"
    with pytest.raises(PlanBlocked, match="Primary로 기록했습니다"):
        lab.plan("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    assert lab.primary() == "db-02" and lab.role("db-01") == "fenced" and lab.w.lost_writes(lab.n["db-02"]) == []


@pytest.mark.parametrize("kind", ["switchover", "failover"])
def test_the_operator_can_keep_the_old_primary_when_both_took_writes(lab, kind):
    both_took_writes(lab, kind)
    a = replication.open_action(lab.svc.db, lab.cid)
    assert "db-01를 계속 쓰려면 — db-02의 MariaDB를 멈" in a and "db-01의 MariaDB를 DBOC에서 다시 시작" in a
    lab.n["db-02"].up = lab.n["db-02"].ssh_up = False
    assert lab.finish(restart_plan(lab)["id"])["status"] == "succeeded"
    lab.w.links()
    lab.collect()
    assert lab.primary() == "db-01" and lab.w.writers() == ["db-01"] and only_the_candidate_is_left(lab)


def test_a_rejoin_that_finds_the_writer_on_the_wrong_side_says_how_to_go_on(lab):
    both_took_writes(lab, "switchover")
    lab.w.set_read_only(lab.n["db-01"], True)
    with pytest.raises(PlanBlocked) as e:
        lab.plan("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-02"])
    assert "db-02를 계속 쓰려면" in e.value.reasons[0]


# ---- the advice leads to the end ------------------------------------------------------------------------------------------------

def remove_line(lab, name):
    lab.n[name].files[CNF] = lab.n[name].files[CNF].replace("read_only = ON\n", "")


def only_the_candidate_is_left(lab):
    return replication.open_promotion(lab.svc.db, lab.cid) is None and replication.open_action(lab.svc.db, lab.cid).startswith("db-01를 계속 쓰기로 했습니다")


def back_to_normal(lab, rejoined=False):
    state = lab.svc.db.one("SELECT state FROM hosts WHERE id=?", (lab.hid["db-01"],))["state"]
    assert lab.primary() == "db-01" and lab.w.writers() == ["db-01"] and state != "fenced", state
    assert replication.open_action(lab.svc.db, lab.cid) is None if rejoined else only_the_candidate_is_left(lab)
    assert restart_plan(lab)["status"] == "awaiting-approval"


def test_after_a_failover_the_returned_primary_can_go_on_without_the_candidate(lab):
    lab.cluster(proxies=1)
    unknown_failover(lab)
    lab.n["db-02"].up = lab.n["db-02"].ssh_up = False
    lab.n["db-01"].restart()
    lab.w.links()
    lab.collect()
    a = next(a for a in lab.alerts() if a["what"] == "쓰기 가능한 노드 없음")["action"].split("\n")[-1]
    assert "db-01가 이미 돌아와 있고 db-02가 돌아오지 않으면" in a and "DBOC에서 다시 시작" in a and "재구성" in a
    remove_line(lab, "db-01")
    assert lab.finish(restart_plan(lab)["id"])["status"] == "succeeded"
    lab.w.links()
    lab.collect()
    back_to_normal(lab)


def test_after_a_switchover_the_demoted_primary_can_go_on_without_the_candidate(lab):
    lab.cluster()
    lab.w.fault("died", node=lab.n["db-03"], match="CHANGE MASTER")
    lab.switchover()
    lab.n["db-02"].up = lab.n["db-02"].ssh_up = False
    lab.w.links()
    lab.boot()
    lab.collect()
    a = replication.open_action(lab.svc.db, lab.cid).split("\n")[-1]
    assert "db-02가 돌아오지 않으면" in a and "그래도 읽기 전용이면" in a and CNF in a
    remove_line(lab, "db-01")
    assert lab.finish(restart_plan(lab)["id"])["status"] == "succeeded"
    lab.w.links()
    lab.collect()
    back_to_normal(lab)


def test_the_mark_of_a_failover_is_lifted_when_the_old_primary_stays(lab):
    lab.cluster()
    lab.n["db-01"].up = False
    lab.w.links()
    lab.w.fault("crash", node=lab.n["db-02"], match=OPEN)
    lab.go("failover", cluster_id=lab.cid)
    lab.w.aftermath()
    lab.collect()
    jid = lab.plan("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-02"])
    remove_line(lab, "db-01")
    lab.n["db-01"].restart()                # on the server itself, not through DBOC
    lab.w.links()
    lab.collect()
    assert lab.finish(jid)["status"] == "succeeded"
    lab.collect()
    back_to_normal(lab, rejoined=True)


def test_a_host_blocked_for_its_key_is_not_released(lab):
    lab.cluster()
    lab.svc.db.execute("UPDATE hosts SET state='fenced', state_reason='호스트 키 불일치 — 연결 차단' WHERE id=?", (lab.hid["db-01"],))
    collector._repl_pass(lab.svc.collector)
    assert lab.svc.db.one("SELECT state FROM hosts WHERE id=?", (lab.hid["db-01"],))["state"] == "fenced"
    with pytest.raises(PlanBlocked):
        restart_plan(lab)


# ---- what counts as proof that the primary is down ------------------------------------------------------------------------------

@pytest.mark.parametrize("when", ["planning", "running"])
def test_a_failover_does_not_open_a_writer_next_to_an_isolated_server_that_came_back_writable(lab, when):
    lab.cluster(proxies=1)
    lab.n["db-01"].up = lab.n["db-01"].ssh_up = False       # its config file cannot be closed
    lab.w.links()
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded" and lab.role("db-01") == "fenced"
    lab.n["db-02"].up = False
    lab.w.links()
    lab.collect()

    def back():
        lab.n["db-01"].ssh_up = True
        lab.n["db-01"].restart()
    if when == "planning":
        back()
        with pytest.raises(PlanBlocked) as e:
            lab.plan("failover", cluster_id=lab.cid)
        assert any("db-01의 MariaDB를 DBOC에서 중지" in r for r in e.value.reasons), e.value.reasons
    else:
        jid = lab.plan("failover", cluster_id=lab.cid)
        back()
        j = lab.finish(jid)
        assert j["status"] == "failed" and "db-01" in j["error"]
    assert lab.w.writers() == ["db-01"]
    assert lab.finish(restart_plan(lab, "db-01", "stop")["id"])["status"] == "succeeded"
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded" and lab.w.writers() == ["db-03"] == [lab.primary()]


def test_naming_a_server_that_is_no_replica_is_refused(lab):
    lab.cluster()
    lab.n["db-01"].up = False
    lab.w.links()
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded"
    lab.n["db-02"].up = False
    lab.w.links()
    with pytest.raises(PlanBlocked, match="Replica가 아닙니다"):
        lab.plan("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-01"])


def stop_io(lab, *names):
    for name in names:
        lab.n[name].channel.update(io="No", sql="No")


@pytest.mark.parametrize("when", ["planning", "running"])
def test_a_replica_whose_replication_is_stopped_is_no_proof_that_the_primary_is_down(lab, when):
    lab.cluster()
    if when == "planning":
        stop_io(lab, "db-02", "db-03")
        cut_off(lab, "db-01")
        with pytest.raises(PlanBlocked) as e:
            lab.plan("failover", cluster_id=lab.cid)
        assert any("candidate_service_id" in r and "db-01" in r for r in e.value.reasons), e.value.reasons
        warning = lab.job(lab.plan("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"]))["plan"]["warning"]
        assert "살아 있으면 쓰기 노드가 둘이 되고" in warning
    else:
        lab.n["db-01"].up = lab.n["db-01"].ssh_up = False
        lab.w.links()
        jid = lab.plan("failover", cluster_id=lab.cid)
        lab.n["db-01"].restart()
        cut_off(lab, "db-01")
        stop_io(lab, "db-02", "db-03")
        assert lab.finish(jid)["status"] == "failed"
    assert lab.w.writers() == ["db-01"] and lab.w.max_writers == 1


def test_a_primary_that_its_own_server_reports_stopped_needs_no_other_proof(lab):
    lab.cluster()
    stop_io(lab, "db-02", "db-03")
    lab.n["db-01"].up = False
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded" and lab.w.writers() == ["db-02"]


def test_a_stopped_replica_that_received_more_is_still_the_better_candidate(lab):
    lab.cluster()
    lab.n["db-02"].channel["io"] = "Connecting"
    lab.w.app_write(lab.n["db-01"], 11)
    lab.w.replicate()
    lab.n["db-01"].up = lab.n["db-01"].ssh_up = False
    lab.w.links()
    stop_io(lab, "db-03")
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded" and lab.primary() == "db-03"


def connecting(lab, errno):
    """The replicas try again and again and get this error."""
    real = lab.w.links

    def links():
        real()
        for name in ("db-02", "db-03"):
            lab.n[name].channel.update(io="Connecting", io_errno=errno)
    lab.w.links = links
    links()


@pytest.mark.parametrize("errno,proof", [(2003, True), (2013, True), (1045, False), (1040, False), (2026, False)])
def test_only_a_link_that_fails_is_proof_not_a_primary_that_refuses(lab, errno, proof):
    lab.cluster()
    connecting(lab, errno)
    cut_off(lab, "db-01")
    if proof:
        assert lab.plan("failover", cluster_id=lab.cid)
    else:
        with pytest.raises(PlanBlocked) as e:
            lab.plan("failover", cluster_id=lab.cid)
        said = "정말 멈췄는지 확인되지 않습니다" if errno == 2026 else "실행 중인 것으로 보입니다"
        assert any(said in r for r in e.value.reasons), e.value.reasons


def test_a_primary_that_answers_the_controller_with_an_error_is_running(lab, monkeypatch):
    lab.cluster()
    connecting(lab, 2003)
    real = replication.query

    async def full(host, *a, **k):
        if host == lab.n["db-01"].addr:
            raise replication.SQLError("Too many connections", 1040)
        return await real(host, *a, **k)
    monkeypatch.setattr(replication, "query", full)
    with pytest.raises(PlanBlocked) as e:
        lab.plan("failover", cluster_id=lab.cid)
    assert any("응답합니다" in r and "Too many connections" in r for r in e.value.reasons), e.value.reasons


def one_replica(lab):
    lab.cluster(names=("db-01", "db-02"))


def test_a_candidate_without_a_channel_cannot_prove_that_the_primary_is_down(lab):
    one_replica(lab)
    lab.n["db-01"].up = lab.n["db-01"].ssh_up = False
    lab.w.links()
    lab.w.fault("refused", node=lab.n["db-02"], match=OPEN)
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "failed"
    lab.n["db-01"].restart()                # back in use, but not for the Controller
    cut_off(lab, "db-01")
    with pytest.raises(PlanBlocked) as e:
        lab.plan("failover", cluster_id=lab.cid)
    assert any("정말 멈췄는지 확인되지 않습니다" in r and "candidate_service_id" in r for r in e.value.reasons), e.value.reasons


def test_a_candidate_of_an_unknown_switchover_lacks_nothing(lab):
    one_replica(lab)
    lab.w.fault("cut", node=lab.n["db-02"], match=OPEN)
    lab.switchover()
    lab.n["db-02"].reach = lab.n["db-02"].ssh_up = True
    lab.collect()                           # db-01 is read, but it stays closed
    lab.n["db-01"].up = False
    j = lab.go("failover", cluster_id=lab.cid)
    assert j["status"] == "succeeded" and lab.w.writers() == ["db-02"] == [lab.primary()] and lab.w.max_writers == 1


def test_a_server_set_aside_whose_file_cannot_be_closed_stops_the_failover(lab):
    lab.cluster(proxies=1)
    stopped_after_promotion(lab)
    jid = lab.plan("failover", cluster_id=lab.cid)
    lab.w.fault("refused", node=lab.n["db-02"], match=CNF)
    j = lab.finish(jid)
    assert j["status"] == "failed" and "db-02" in j["error"] and lab.w.writers() == []


def test_an_isolated_server_that_returns_during_the_failover_stops_it(lab):
    lab.cluster(proxies=1)
    lab.n["db-01"].up = lab.n["db-01"].ssh_up = False
    lab.w.links()
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded"
    lab.n["db-02"].up = False
    lab.w.links()
    lab.w.fault("call", node=lab.n["db-03"], match="MASTER_GTID_WAIT", call=lab.n["db-01"].restart)
    j = lab.go("failover", cluster_id=lab.cid)
    assert j["status"] == "failed" and "db-01" in j["error"] and lab.w.writers() == ["db-01"]


def test_a_retry_does_not_repeat_the_decision_for_a_candidate(lab):
    lab.cluster()
    lab.n["db-01"].up = lab.n["db-01"].ssh_up = False
    lab.w.links()
    lab.w.fault("cut-lost", node=lab.n["db-02"], match=OPEN)
    first = lab.go("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    lab.n["db-01"].ssh_up = True
    lab.n["db-01"].restart()
    lab.w.links()
    lab.collect()
    lab.w.app_write(lab.n["db-01"], 900)
    lab.n["db-01"].up = False
    lab.n["db-02"].reach = lab.n["db-02"].ssh_up = True
    lab.w.links()
    lab.collect()
    r = lab.api("POST", f"/api/jobs/{first['id']}/retry", {})
    assert r.status_code == 409 and "db-02를 계속 쓰려면" in r.text and lab.primary() == "db-01"
    with pytest.raises(PlanBlocked) as e:
        lab.plan("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    assert lab.primary() == "db-02" and any("db-01가 받은 쓰기는 db-01에만" in r for r in e.value.reasons)
    assert any("db-02" in x["detail"] and "Primary로 기록" in x["detail"] for x in lab.svc.db.all("SELECT detail FROM events"))


@pytest.mark.parametrize("kind", ["switchover", "failover"])
def test_a_job_of_the_released_version_that_failed_after_its_promotion_is_a_question(lab, kind):
    """1.1.0 stored neither the state of the promotion nor an advice, and left the record as it was."""
    lab.cluster(proxies=1)
    if kind == "failover":
        lab.n["db-01"].up = lab.n["db-01"].ssh_up = False
        lab.w.links()
    lab.w.fault("cut-lost", node=lab.n["db-02"], match=OPEN)
    jid = lab.go(kind, cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])["id"]
    lab.svc.db.execute("UPDATE jobs SET result_json=json_remove(result_json, '$.promotion', '$.attention') WHERE id=?", (jid,))
    lab.n["db-01"].ssh_up = True
    lab.collect()
    j = restart_plan(lab, action="start")
    assert j["status"] == "awaiting-approval" and any("db-02가 돌아오지 않으면" in n for n in j["plan"]["notes"])


@pytest.mark.parametrize("own", [True, False])
@pytest.mark.parametrize("kind", ["switchover", "failover"])
def test_keeping_the_old_primary_ends_with_one_writer_everywhere(lab, monkeypatch, kind, own):
    lab.cluster(proxies=1)
    (unknown_failover if kind == "failover" else unknown_switch)(lab)
    if own:
        lab.w.app_write(lab.n["db-02"], 700)
    open_by_hand(lab)
    lab.collect()
    lab.n["db-02"].reach = lab.n["db-02"].ssh_up = True
    lab.collect()
    line = next(x for x in replication.open_action(lab.svc.db, lab.cid).split("\n") if x.startswith("db-01를 계속 쓰려면"))
    assert line.index("db-02의 MariaDB를 멈추") < line.index("DBOC에서 다시 시작") < line.index("'재구성'") < line.index("'재합류'") < line.index("재시딩")
    assert lab.finish(restart_plan(lab, "db-02", "stop")["id"])["status"] == "succeeded"
    assert lab.finish(restart_plan(lab)["id"])["status"] == "succeeded"
    lab.w.links()
    lab.collect()
    d = lab.svc.jobs.definitions["proxy-configure"]
    real = d.steps
    monkeypatch.setattr(d, "steps", lambda ctx: [x for x in real(ctx) if x.key == "apply"])
    assert lab.go("proxy-configure", layer_id=lab.layer)["status"] == "succeeded"
    j = lab.go("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-02"])
    assert (j["status"] == "succeeded") is not own
    lab.collect()
    assert lab.w.writers() == ["db-01"] == [lab.primary()] == lab.n["px-01"].writers()
    assert "db-02를 계속" not in (replication.open_action(lab.svc.db, lab.cid) or "")


# ---- what says that the old primary runs, and what an operator may start ----------------------------------------------------------

def file_opened(lab):
    return "read_only = ON" not in lab.n["db-02"].files[CNF]


@pytest.mark.parametrize("ssh", ["file read", "file not read"])
@pytest.mark.parametrize("action", ["start", "restart"])
def test_a_replica_whose_file_starts_it_writable_is_not_started_without_an_approval(lab, action, ssh):
    lab.cluster(proxies=1)
    abandoned(lab, ssh=False)               # db-02's file was opened by a promotion that was never recorded, db-01 goes on
    lab.collect()
    assert file_opened(lab)
    if ssh == "file not read":
        lab.w.fault("refused", node=lab.n["db-02"], match="cat " + CNF)
    j = restart_plan(lab, "db-02", action)
    assert j["status"] == "awaiting-approval" and any("쓰기 노드가 둘" in n and "'재합류'" in n for n in j["plan"]["notes"]), j["plan"]["notes"]
    assert lab.w.writers() == ["db-01"]


def test_an_ordinary_replica_is_started_without_an_approval(lab):
    lab.cluster()
    assert lab.finish(restart_plan(lab, "db-02", "stop")["id"])["status"] == "succeeded"
    jid = lab.plan("service-control", host_id=lab.hid["db-02"], action="start")
    assert lab.svc.db.one("SELECT requires_approval FROM jobs WHERE id=?", (jid,))["requires_approval"] == 0
    j = lab.finish(jid)
    assert j["status"] == "succeeded" and not any("쓰기 노드가 둘" in n for n in j["plan"]["notes"]) and lab.w.writers() == ["db-01"]


@pytest.mark.parametrize("names", [("db-01", "db-02"), ("db-01", "db-02", "db-03")])
def test_a_primary_that_is_back_for_its_replicas_only_is_not_replaced(lab, names):
    lab.cluster(names, proxies=1)
    lab.n["db-01"].up = lab.n["db-01"].ssh_up = False
    lab.w.links()
    jid = lab.plan("failover", cluster_id=lab.cid)

    def back():
        lab.n["db-01"].restart()
        cut_off(lab, "db-01")
        lab.w.links()
    lab.w.fault("call", node=lab.n["db-02"], match="MASTER_GTID_WAIT", call=back)
    j = lab.finish(jid)
    assert j["status"] == "failed" and "연결" in j["error"] and lab.w.writers() == ["db-01"]


def errors(lab, **errno):
    """db-01 runs and answers these replicas with an error of its own, or not at all (2003)."""
    real = lab.w.links

    def links():
        real()
        for name, e in errno.items():
            if (ch := lab.n[name.replace("_", "-")].channel) and ch["master"] == lab.n["db-01"].addr:
                ch.update(io="Connecting", io_errno=e if lab.n["db-01"].up else 2003)
    lab.w.links = links
    links()


@pytest.mark.parametrize("ssh", [True, False])
@pytest.mark.parametrize("errno", [1040, 1045])
def test_an_answer_to_one_replica_outweighs_the_lost_link_of_another(lab, errno, ssh):
    lab.cluster(proxies=1)
    errors(lab, db_02=errno, db_03=2003)
    cut_off(lab, "db-01")
    lab.n["db-01"].ssh_up = ssh
    for named in ({}, {"candidate_service_id": lab.sid["db-02"]}, {"candidate_service_id": lab.sid["db-03"]}):
        with pytest.raises(PlanBlocked) as e:
            lab.plan("failover", cluster_id=lab.cid, **named)
        assert any("db-02" in r and "실행 중" in r and "끈 뒤" in r for r in e.value.reasons), e.value.reasons
    lab.n["db-01"].up = lab.n["db-01"].ssh_up = False           # as the text says: switched off
    lab.w.links()
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded" and len(lab.w.writers()) == 1


@pytest.mark.parametrize("other", ["isolated", "replica"])
def test_nothing_slow_happens_between_the_last_look_and_the_promotion(lab, monkeypatch, other):
    """Every server that does not answer costs 3 seconds: the old primary could be back by then."""
    lab.cluster(proxies=1)
    old = "db-01"
    if other == "isolated":
        lab.n["db-01"].up = lab.n["db-01"].reach = lab.n["db-01"].ssh_up = False
        lab.w.links()
        assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded"
        lab.collect()
        old = "db-02"
    else:
        lab.n["db-03"].reach = lab.n["db-03"].ssh_up = False
    lab.n[old].up = lab.n[old].ssh_up = False
    lab.w.links()
    jid, at = lab.plan("failover", cluster_id=lab.cid), {}
    answers, send = replication._answers, replication._send_promotion

    async def look(ctx, m):
        r = await answers(ctx, m)
        if m["host_name"] == old:
            at["look"] = lab.w.clock.offset
        return r

    async def sent(ctx, m):
        at["sent"] = lab.w.clock.offset
        return await send(ctx, m)
    monkeypatch.setattr(replication, "_answers", look)
    monkeypatch.setattr(replication, "_send_promotion", sent)
    assert lab.finish(jid)["status"] == "succeeded"
    assert at["sent"] - at["look"] < 1


def test_the_plan_says_that_a_candidate_without_a_channel_misses_later_writes(lab):
    one_replica(lab)
    lab.n["db-01"].up = False
    lab.w.links()
    lab.w.fault("refused", node=lab.n["db-02"], match=OPEN)
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "failed"
    lab.n["db-01"].restart()                # up for a moment between two collections
    lab.w.app_write(lab.n["db-01"], 900)
    lab.n["db-01"].up = False
    lab.collect()
    warning = lab.job(lab.plan("failover", cluster_id=lab.cid))["plan"]["warning"] or ""
    assert "db-02" in warning and "복제하지 않" in warning and "잃" in warning


def full(lab, monkeypatch, name):
    """The server runs and answers every new connection of the Controller with "too many connections"."""
    import pymysql
    real = sqlwire.Wire

    def connect(*a, **k):
        if k.get("host") == lab.n[name].addr and lab.n[name].up:
            raise pymysql.err.OperationalError(1040, "Too many connections")
        return real(*a, **k)
    monkeypatch.setattr(sqlwire, "Wire", connect)


@pytest.mark.parametrize("when", ["planning", "running"])
def test_an_isolated_server_that_only_sends_errors_is_running(lab, monkeypatch, when):
    lab.cluster(proxies=1)
    lab.n["db-01"].up = lab.n["db-01"].ssh_up = False
    lab.w.links()
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded"
    lab.n["db-02"].up = False
    lab.w.links()
    full(lab, monkeypatch, "db-01")
    if when == "planning":
        lab.n["db-01"].restart()
        with pytest.raises(PlanBlocked) as e:
            lab.plan("failover", cluster_id=lab.cid)
        said = " ".join(e.value.reasons)
    else:
        jid = lab.plan("failover", cluster_id=lab.cid)
        lab.w.fault("call", node=lab.n["db-03"], match="MASTER_GTID_WAIT", call=lab.n["db-01"].restart)
        j = lab.finish(jid)
        assert j["status"] == "failed"
        said = j["error"]
    assert "db-01" in said and "Too many connections" in said and lab.w.writers() == ["db-01"]
    lab.n["db-01"].up = False               # as the text says: stopped or switched off
    assert "중지" in said and lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded" and lab.w.writers() == ["db-03"]


def test_a_primary_that_refuses_connections_can_be_replaced_after_it_was_stopped(lab, monkeypatch):
    lab.cluster(proxies=1)
    full(lab, monkeypatch, "db-01")
    errors(lab, db_02=1040, db_03=1040)
    with pytest.raises(PlanBlocked) as e:
        lab.plan("failover", cluster_id=lab.cid)
    assert any("Too many connections" in r and "중지" in r and "끈 뒤" in r for r in e.value.reasons), e.value.reasons
    assert lab.finish(restart_plan(lab, "db-01", "stop")["id"])["status"] == "succeeded"
    lab.w.links()
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded" and lab.w.writers() == ["db-02"]


def test_there_is_a_way_on_when_the_file_of_the_first_candidate_cannot_be_written(lab):
    lab.cluster(proxies=1)
    stopped_after_promotion(lab)
    jid = lab.plan("failover", cluster_id=lab.cid)
    lab.w.fault("refused", node=lab.n["db-02"], match=CNF)
    said = lab.finish(jid)["error"]
    assert "db-02" in said and "서버를 끄" in said and "candidate_service_id" in said
    lab.n["db-02"].ssh_up = False
    j = lab.go("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-03"])
    assert j["status"] == "succeeded" and lab.w.writers() == ["db-03"]


@pytest.mark.parametrize("seen", [True, False])
def test_an_old_failure_of_the_released_version_is_no_question_once_the_candidate_followed_again(lab, seen):
    lab.cluster(proxies=1)
    lab.w.fault("refused", node=lab.n["db-02"], match=OPEN)
    jid = lab.go("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])["id"]
    lab.n["db-02"].channel = {"master": lab.n["db-01"].addr, "io": "Yes", "sql": "Yes"}
    lab.w.links()
    if seen:
        lab.collect()
    cut_off(lab, "db-02")
    lab.svc.db.execute("UPDATE jobs SET result_json=json_remove(result_json, '$.promotion', '$.attention', '$.reopened', '$.over') WHERE id=?", (jid,))
    lab.boot()                              # the new version starts, db-02 is gone
    lab.collect()
    lab.n["db-01"].up = False
    lab.w.links()
    if seen:
        assert replication.open_promotion(lab.svc.db, lab.cid) is None and replication.open_action(lab.svc.db, lab.cid) is None
        assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded" and lab.w.writers() == ["db-03"]
    else:                                   # nobody ever saw what became of db-02
        assert replication.open_promotion(lab.svc.db, lab.cid)["id"] == jid


@pytest.mark.parametrize("file", ["open", "closed"])
@pytest.mark.parametrize("kind", ["switchover", "failover"])
def test_the_rest_of_the_order_stays_on_the_screen_until_the_candidate_is_back(lab, monkeypatch, kind, file):
    both_took_writes(lab, kind)
    lab.w.set_read_only(lab.n["db-02"], True)
    remove_line(lab, "db-01")
    foreign = "read_only = ON\n"            # a line of somebody else: DBOC leaves it
    if file == "closed":
        lab.n["db-01"].files[CNF] += foreign

    def shown():
        return [a["action"] for a in lab.alerts() if "db-02에 '재합류'" in (a["action"] or "")]
    assert any("어느 쪽을 쓸지" in a["action"] for a in lab.alerts())
    assert lab.finish(restart_plan(lab, "db-02", "stop")["id"])["status"] == "succeeded"
    assert any("어느 쪽을 쓸지" in a["action"] for a in lab.alerts())
    if file == "closed":                    # it was started and is not open: nothing is settled by that
        assert lab.finish(restart_plan(lab)["id"])["status"] == "failed" and lab.w.writers() == []
        assert any("어느 쪽을 쓸지" in a["action"] for a in lab.alerts())
        remove_line(lab, "db-01")
    assert lab.finish(restart_plan(lab)["id"])["status"] == "succeeded"
    if file == "closed":
        lab.n["db-01"].files[CNF] += foreign
        lab.n["db-01"].restart()
    lab.w.links()
    said = shown()
    assert len(said) == 1 and "'재구성'" in said[0] and "db-02의 MariaDB를 시작하지 마세요" in said[0], said
    assert "켜지 마세요" not in said[0] and "새 Primary로 기록" not in said[0]
    if file == "closed":
        assert lab.w.writers() == [] and f"db-01의 {CNF}에서 read_only = ON 줄을 지우고" in said[0]
        remove_line(lab, "db-01")
        assert lab.finish(restart_plan(lab)["id"])["status"] == "succeeded"
        lab.w.links()
        assert len(shown()) == 1
    assert lab.w.writers() == ["db-01"]
    lab.n["db-02"].log = [g for g in lab.n["db-02"].log if g in lab.n["db-01"].log]         # stands for the reseeding
    assert lab.go("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-02"])["status"] == "succeeded"
    assert shown() == [] and replication.open_action(lab.svc.db, lab.cid) is None and lab.w.writers() == ["db-01"]


def test_a_primary_that_is_back_but_full_is_not_reported_as_down(lab, monkeypatch):
    lab.cluster(proxies=1)
    lab.n["db-01"].up = lab.n["db-01"].ssh_up = False
    lab.w.links()
    jid = lab.plan("failover", cluster_id=lab.cid)

    def back():
        lab.n["db-01"].ssh_up = True
        lab.n["db-01"].restart()
    lab.w.fault("call", node=lab.n["db-02"], match="MASTER_GTID_WAIT", call=back)
    full(lab, monkeypatch, "db-01")
    j = lab.finish(jid)
    assert j["status"] == "failed" and lab.w.writers() == ["db-01"]
    a = j["result"]["attention"]
    assert "쓰기 가능한 노드가 없습니다" not in a["why"] and "다시 응답함" in a["why"] and j["result"]["reopened"]


@pytest.mark.parametrize("ssh", [True, False])
def test_the_plan_says_when_nobody_could_look_at_the_failed_server_itself(lab, ssh):
    """Cut off from the Controller and from every replica it can ask, a running primary looks exactly like a dead one: the approval decides."""
    lab.cluster()
    lab.n["db-01"].up, lab.n["db-01"].ssh_up = False, ssh
    lab.w.links()
    cut_off(lab, "db-03")
    warning = lab.job(lab.plan("failover", cluster_id=lab.cid))["plan"]["warning"]
    if ssh:                                 # its server says that MariaDB is stopped: the only doubt is about the replica that did not answer
        assert "db-01" not in warning and "db-03에 연결되지 않아 어디까지 받았는지" in warning
    else:
        assert "db-01의 서버에 연결되지 않아" in warning and "꺼졌는지 확인" in warning and "db-03" in warning


def test_an_approval_that_rested_on_the_word_of_the_server_needs_that_word_again(lab):
    lab.cluster()
    lab.n["db-01"].up = False
    lab.w.links()
    jid = lab.plan("failover", cluster_id=lab.cid)          # its server says stopped: no warning
    assert lab.job(jid)["plan"]["warning"] is None
    lab.n["db-01"].restart()                                # approved late: it runs again, and nobody who can be asked reaches it
    cut_off(lab, "db-01", "db-03")
    errors(lab, db_02=2003, db_03=1040)
    j = lab.finish(jid)
    assert j["status"] == "failed" and "다시 계획하세요" in j["error"] and lab.w.writers() == ["db-01"]


# ---- after the operator went on with the old primary ------------------------------------------------------------------------------

@pytest.mark.parametrize("names", [("db-01", "db-02"), ("db-01", "db-02", "db-03")])
def test_going_on_with_the_old_primary_closes_the_file_of_the_candidate_first(lab, names):
    lab.cluster(names, proxies=1)
    abandoned(lab)
    assert not file_opened(lab)
    lab.n["db-02"].restart()                # its server reboots
    lab.w.links()
    assert lab.w.writers() == ["db-01"] and lab.w.max_writers == 1


@pytest.mark.parametrize("kind", ["switchover", "failover"])
@pytest.mark.parametrize("ssh", [True, False])
def test_a_candidate_whose_file_could_not_be_closed_is_isolated_by_the_next_role_change(lab, kind, ssh):
    lab.cluster(proxies=1)
    abandoned(lab, ssh=False)
    assert file_opened(lab)
    lab.n["db-02"].up, lab.n["db-02"].ssh_up = True, ssh
    lab.n["db-02"].read_only = True         # reachable by SQL and closed for now
    lab.w.links()
    if kind == "failover":
        lab.n["db-01"].up = False
        lab.w.links()
    j = lab.go(kind, cluster_id=lab.cid, **({"candidate_service_id": lab.sid["db-03"]} if kind == "switchover" else {}))
    assert j["status"] == "succeeded" and lab.primary() == "db-03", j["error"]
    if ssh:                                 # closed now, and it follows the new primary: an ordinary replica
        assert lab.role("db-02") == "replica" and not file_opened(lab)
        lab.n["db-02"].restart()
        lab.w.links()
        assert lab.w.writers() == ["db-03"]
        return
    assert lab.role("db-02") == "fenced"
    with pytest.raises(PlanBlocked, match="격리된 노드"):
        restart_plan(lab, "db-02", "start")
    assert any(a["host"] == "db-02" and "'재합류'" in a["action"] for a in lab.alerts())
    assert lab.w.writers() == ["db-03"] == lab.n["px-01"].writers()


def kept_and_back(lab, closed=True):
    """db-01 was kept while db-02 could not be reached; now db-02, promoted and with writes of its own, answers again."""
    unknown_switch(lab)
    lab.w.app_write(lab.n["db-02"], 700)
    remove_line(lab, "db-01")
    assert lab.finish(restart_plan(lab)["id"])["status"] == "succeeded"
    lab.w.links()
    lab.collect()
    if closed:                              # and db-01 does not accept writes
        lab.w.set_read_only(lab.n["db-01"], True)
    lab.n["db-02"].reach = lab.n["db-02"].ssh_up = True
    lab.w.max_writers = len(lab.w.writers())


@pytest.mark.parametrize("closed", [True, False])
def test_a_candidate_that_answers_as_a_writer_again_reopens_the_decision(lab, closed):
    lab.cluster(proxies=1)
    kept_and_back(lab, closed)
    if closed:                              # nothing starts db-01 next to it, before and after the next collection
        for _ in range(2):
            with pytest.raises(PlanBlocked) as e:
                restart_plan(lab)
            assert any("db-02가 쓰기 가능" in r for r in e.value.reasons), e.value.reasons
            lab.collect()
    a = [x["action"] for x in lab.alerts() if "어느 쪽을 쓸지" in (x["action"] or "")]
    assert a and not any("계속 쓰기로 했습니다" in (x["action"] or "") for x in lab.alerts())
    assert lab.finish(restart_plan(lab, "db-02", "stop")["id"])["status"] == "succeeded"
    if closed:
        assert lab.finish(restart_plan(lab)["id"])["status"] == "succeeded"
    lab.w.links()
    lab.collect()                           # stopped through DBOC: decided again, db-01 need not be restarted a second time
    assert only_the_candidate_is_left(lab) and lab.w.writers() == ["db-01"] and lab.w.max_writers == (1 if closed else 2)


def test_a_writer_that_shows_up_after_the_approval_stops_the_start(lab):
    lab.cluster()
    kept_and_back(lab)
    cut_off(lab, "db-02")
    lab.n["db-01"].up = False
    lab.w.links()
    j = restart_plan(lab, action="start")
    assert j["status"] == "awaiting-approval" and any("db-02의 MariaDB를 시작하지 마세요" in n for n in j["plan"]["notes"])
    lab.n["db-02"].reach = True
    j = lab.finish(j["id"])
    assert j["status"] == "failed" and "db-02가 쓰기 가능" in j["error"] and lab.w.writers() == ["db-02"]


def test_an_ordinary_primary_is_restarted_as_before(lab):
    lab.cluster()
    lab.w.set_read_only(lab.n["db-02"], False)              # somebody opened a replica: a restart of the open primary changes nothing about that
    assert lab.finish(restart_plan(lab)["id"])["status"] == "succeeded"


@pytest.mark.parametrize("source,blocked", [("192.0.2.21", False), ("db-02.example", True)])
def test_a_link_to_another_replica_does_not_say_that_the_primary_runs(lab, source, blocked):
    """db-03 missed a switchover: it still follows db-01, which follows db-02 now. An unknown name may be the primary."""
    lab.cluster()
    cut_off(lab, "db-03")
    assert lab.switchover()["status"] == "succeeded"
    lab.n["db-03"].reach = lab.n["db-03"].ssh_up = True
    lab.n["db-02"].up = False
    lab.w.links()
    assert lab.n["db-03"].channel["io"] == "Yes" and lab.n["db-01"].channel["io"] == "Connecting"
    if blocked:
        lab.n["db-03"].channel["master"] = source
        lab.w.links = lambda: None
        lab.n["db-03"].channel["io"] = "Yes"
        with pytest.raises(PlanBlocked) as e:
            lab.plan("failover", cluster_id=lab.cid)
        assert any("db-03" in r and "아직 Primary와 연결" in r for r in e.value.reasons)
        return
    assert not any("Failover 금지" in (a["action"] or "") for a in lab.alerts())
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded"
    assert lab.primary() == "db-01" and lab.w.writers() == ["db-01"] and lab.w.lost_writes(lab.n["db-01"]) == []


@pytest.mark.parametrize("state", ["writable", "closed"])
def test_a_kept_candidate_can_still_become_the_primary_when_the_operator_names_it(lab, state):
    one_replica(lab)
    kept_and_back(lab, closed=False)
    lab.n["db-01"].up = lab.n["db-01"].ssh_up = False       # for good
    named = {"candidate_service_id": lab.sid["db-02"]}
    if state == "closed":
        lab.n["db-02"].files[CNF] = lab.n["db-02"].files[CNF].replace("read_only = ON\n", "") + "read_only = ON\n"
        lab.n["db-02"].restart()
        lab.collect()
        with pytest.raises(PlanBlocked) as e:
            lab.plan("failover", cluster_id=lab.cid, **named)
        assert any("errant" in r and f"db-02의 {CNF}에서 read_only = ON 줄을 지우고" in r for r in e.value.reasons), e.value.reasons
        remove_line(lab, "db-02")
        lab.n["db-02"].restart()
    with pytest.raises(PlanBlocked, match="Primary로 기록했습니다"):
        lab.plan("failover", cluster_id=lab.cid, **named)
    assert lab.primary() == "db-02" and lab.w.writers() == ["db-02"] and lab.role("db-01") == "fenced"


def test_the_advice_of_another_job_does_not_replace_what_is_left_of_the_promotion(lab):
    lab.cluster()
    b = verified_backup(lab)
    abandoned(lab)
    lab.w.fault("cut", node=lab.n["db-01"], match=OPEN)     # a restore that cannot reopen the primary at its very end
    assert lab.go("restore", backup_id=b)["status"] != "succeeded"
    lab.n["db-01"].reach = lab.n["db-01"].ssh_up = True
    lab.n["db-01"].restart()
    lab.w.links()
    lab.collect()
    a = [x["action"] for x in lab.alerts() if x["what"] == "끝나지 않은 역할 전환"]
    assert len(a) == 1 and "db-02의 MariaDB를 시작하지 마세요" in a[0] and lab.w.writers() == ["db-01"], a


def test_a_failover_stopped_by_a_link_to_the_primary_does_not_call_it_down(lab):
    lab.cluster()
    lab.n["db-01"].up = lab.n["db-01"].ssh_up = False
    lab.w.links()
    jid = lab.plan("failover", cluster_id=lab.cid)

    def back():
        lab.n["db-01"].restart()
        cut_off(lab, "db-01")
        lab.w.links()
    lab.w.fault("call", node=lab.n["db-02"], match="MASTER_GTID_WAIT", call=back)
    a = lab.finish(jid)["result"]["attention"]
    assert "쓰기 가능한 노드가 없습니다" not in a["why"] and "실행 중" in a["why"] and "네트워크" in a["action"] and "Failover 계획을 다시" not in a["action"]


def test_an_isolated_server_is_not_given_the_advice_about_two_others(lab):
    lab.cluster()
    lab.n["db-01"].up = lab.n["db-01"].ssh_up = False
    lab.w.links()
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded"
    lab.w.fault("cut-lost", node=lab.n["db-03"], match=OPEN)
    assert lab.switchover("db-03")["status"] == "failed"
    a = next(x for x in lab.alerts() if x["host"] == "db-01" and x["what"] == "격리된 구 Primary")["action"]
    assert "'재합류'" in a and "db-03" not in a, a


@pytest.mark.parametrize("kind", ["switchover", "failover"])
def test_what_is_left_survives_a_controller_that_dies_while_it_handles_the_failure(lab, monkeypatch, kind):
    """The new primary is recorded, the list of what is left is not: ProxySQL still sends writes to the old one."""
    lab.cluster(proxies=1)
    if kind == "failover":
        lab.n["db-01"].up = lab.n["db-01"].ssh_up = False
        lab.w.links()
    lab.w.fault("refused", node=lab.n["db-02"], match="cat " + CNF)          # fails after the promotion
    real = replication.record_promotion

    def record(*a, **k):
        real(*a, **k)
        lab.w.fault("died", node=lab.n["db-03"])
    monkeypatch.setattr(replication, "record_promotion", record)
    lab.go(kind, cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    lab.boot()
    lab.collect()
    assert lab.primary() == "db-02" and lab.role("db-01") == "fenced"
    a = replication.open_action(lab.svc.db, lab.cid)
    assert a and "db-01, db-03에 '재합류'" in a and "'재구성'" in a and f"db-02의 {CNF}에 read_only = ON이 남아" in a, a
    assert any("'재구성'" in x["action"] for x in lab.alerts() if x["host"] == "db-01")


# ---- a candidate that runs but refuses connections, and what a later role change does with a candidate ------------------------------

def back_but_full(lab, monkeypatch):
    """db-02 is connected again and takes writes, but its connections are used up."""
    lab.n["db-02"].reach = lab.n["db-02"].ssh_up = True
    full(lab, monkeypatch, "db-02")
    lab.w.links()
    lab.collect()


@pytest.mark.parametrize("kind", ["switchover", "failover"])
@pytest.mark.parametrize("action", ["start", "restart"])
def test_a_candidate_that_refuses_connections_is_not_taken_for_a_stopped_one(lab, monkeypatch, kind, action):
    lab.cluster()
    if kind == "switchover":
        unknown_switch(lab)
        lab.n["db-01"].up = action == "restart"
    else:
        unknown_failover(lab)
        if action == "restart":
            lab.n["db-01"].restart()
        remove_line(lab, "db-01")
    lab.w.max_writers = 1
    approved = restart_plan(lab, action=action)["id"]       # planned while db-02 did not answer at all
    back_but_full(lab, monkeypatch)
    j = lab.finish(approved)
    assert j["status"] == "failed" and "db-02가 실행 중이지만" in j["error"] and lab.w.writers() == ["db-02"]
    with pytest.raises(PlanBlocked) as e:
        restart_plan(lab, action=action)
    assert any("db-02가 실행 중이지만 접속을 거절해" in r for r in e.value.reasons), e.value.reasons
    assert lab.finish(restart_plan(lab, "db-02", "stop")["id"])["status"] == "succeeded"        # the way on
    assert lab.finish(restart_plan(lab, action=action)["id"])["status"] == "succeeded"
    lab.w.links()
    assert lab.w.writers() == ["db-01"] and lab.w.max_writers == 1


@pytest.mark.parametrize("planned", [True, False])
def test_no_other_server_is_promoted_next_to_a_candidate_that_refuses_connections(lab, monkeypatch, planned):
    lab.cluster()
    unknown_failover(lab)
    other = {"cluster_id": lab.cid, "candidate_service_id": lab.sid["db-03"]}
    jid = planned and lab.plan("failover", **other)
    back_but_full(lab, monkeypatch)
    if planned:
        j = lab.finish(jid)
        assert j["status"] == "failed" and "db-02가 실행 중이지만" in j["error"]
    else:
        with pytest.raises(PlanBlocked) as e:
            lab.plan("failover", **other)
        assert "실행 중" in str(e.value) and any("중지하거나 서버를 끈 뒤" in r for r in e.value.reasons)
    assert lab.w.writers() == ["db-02"] and lab.w.max_writers == 1


def test_a_switchover_whose_old_primary_never_returns_shows_the_way_to_the_new_one(lab):
    lab.cluster()
    lab.w.fault("died-lost", node=lab.n["db-01"], match="^START SLAVE")
    lab.switchover()
    lab.n["db-01"].up = lab.n["db-01"].ssh_up = False
    lab.w.links()
    lab.boot()
    lab.collect()
    assert lab.primary() == "db-01" and lab.w.writers() == ["db-02"]
    a = lab.alerts()
    assert not any("Failover 금지" in (x["action"] or "") or "아직 Primary와 연결됨" in (x["why"] or "") for x in a)
    assert any("db-01가 돌아오지 않으면 — Failover 계획을 만드세요" in (x["action"] or "") for x in a)
    with pytest.raises(PlanBlocked, match="Primary로 기록했습니다"):
        lab.plan("failover", cluster_id=lab.cid)
    assert lab.primary() == "db-02" and lab.w.writers() == ["db-02"]


def test_a_refused_promotion_does_not_forbid_the_next_failover(lab):
    lab.cluster()
    lab.n["db-01"].up = lab.n["db-01"].ssh_up = False
    lab.w.links()
    lab.w.fault("refused", node=lab.n["db-02"], match=OPEN)
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "failed"
    assert not any("Failover 금지" in (x["action"] or "") for x in lab.alerts())
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded" and lab.w.max_writers == 1


def test_the_replicas_that_are_linked_still_forbid_a_failover(lab):
    lab.cluster()
    cut_off(lab, "db-01")
    assert any("Failover 금지" in (x["action"] or "") for x in lab.alerts())


def test_taking_the_candidate_after_all_shows_what_is_left_and_its_closed_file(lab):
    lab.cluster(proxies=1)
    lab.w.fault("died-lost", node=lab.n["db-01"], match="^START SLAVE")
    lab.switchover()
    lab.n["db-02"].reach = False            # SQL only: its config file is closed when the operator goes on with db-01
    lab.w.links()
    lab.boot()
    lab.collect()
    assert lab.finish(restart_plan(lab)["id"])["status"] == "succeeded" and not file_opened(lab)
    lab.w.links()
    lab.collect()
    lab.n["db-02"].reach = True
    assert lab.finish(restart_plan(lab, action="stop")["id"])["status"] == "succeeded"
    lab.w.links()
    lab.collect()
    with pytest.raises(PlanBlocked, match="Primary로 기록했습니다"):
        lab.plan("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    lab.collect()
    a = replication.open_action(lab.svc.db, lab.cid)
    assert a and "db-01, db-03에 '재합류'" in a and "'재구성'" in a and "db-01의 MariaDB를 서버에서 직접 다시 시작하지 마세요" in a, a
    assert f"db-02의 {CNF}에 read_only = ON이 남아" in a
    assert any("'재구성'" in (x["action"] or "") for x in lab.alerts() if x["host"] == "db-01")


def move_on(lab):
    """The operator goes from db-01 to db-03 although it is open what db-02 did."""
    jid = lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-03"])
    w = lab.job(jid)["plan"]["warnings"]
    assert any("db-01의 데이터를 계속 쓰기로" in x and "db-02만 받은 쓰기" in x for x in w), w
    return lab.finish(jid)


@pytest.mark.parametrize("why", [None, "no SSH", "disk"])
def test_a_switchover_away_from_an_open_question_closes_the_file_of_the_candidate(lab, why):
    """db-02 was promoted, the Controller died, db-01 was opened by hand."""
    lab.cluster()
    lab.w.fault("died-lost", node=lab.n["db-01"], match="^START SLAVE")
    lab.switchover()
    open_by_hand(lab)
    lab.boot()
    lab.collect()
    lab.n["db-02"].ssh_up, lab.n["db-02"].disk_ro = why != "no SSH", why == "disk"
    assert file_opened(lab) and move_on(lab)["status"] == "succeeded"
    assert lab.primary() == "db-03" and lab.w.writers() == ["db-03"]
    assert (lab.role("db-02"), file_opened(lab)) == (("fenced", True) if why else ("replica", False))
    if not why:
        lab.w.max_writers = 1
        lab.n["db-02"].restart()            # its server reboots
        lab.w.links()
        assert lab.w.writers() == ["db-03"] and lab.w.max_writers == 1


@pytest.mark.parametrize("ssh", [True, False])
def test_a_switchover_away_from_an_open_question_names_the_writes_it_leaves_behind(lab, ssh):
    both_took_writes(lab, "switchover")
    lab.n["db-02"].ssh_up = ssh
    j = move_on(lab)
    assert lab.primary() == "db-03" and lab.w.writers() == ["db-03"]
    assert not ssh or (j["status"] == "failed" and "db-02" in j["error"])
    assert any(a["host"] == "db-02" and "0-1002-" in (a["why"] or "") for a in lab.alerts()), lab.alerts()


def test_a_reading_taken_while_the_candidate_is_being_stopped_does_not_reopen_the_decision(lab, monkeypatch):
    lab.cluster()
    kept_and_back(lab, closed=False)
    lab.collect()
    d = lab.svc.jobs.definitions["service-control"]
    real = d.steps

    def steps(ctx):
        out = real(ctx)
        first = out[0].fn

        async def fn(c):
            r = await first(c)
            await lab.svc.collector.collect_sql_all()
            return r
        out[0].fn = fn
        return out
    monkeypatch.setattr(d, "steps", steps)
    assert lab.finish(restart_plan(lab, "db-02", "stop")["id"])["status"] == "succeeded"
    lab.w.links()
    lab.collect()
    assert only_the_candidate_is_left(lab)


# ---- files that could not be written, or are written too late -------------------------------------------------------------------------

def test_a_file_that_could_not_be_written_is_an_error():
    import asyncio
    from types import SimpleNamespace

    from dboc.ssh import SSHConnection, SSHError

    class Conn:
        async def run(self, *a, **k):
            return SimpleNamespace(stdout=b"", stderr=b"sh: 1: cannot create /etc/x.dboc-tmp.7: Read-only file system", exit_status=2)
    with pytest.raises(SSHError, match="/etc/x.*Read-only file system"):
        asyncio.run(SSHConnection(Conn(), {}, None).write_file("/etc/x", "read_only = ON\n"))


def test_a_failover_says_when_the_old_primary_could_not_be_closed(lab):
    """Its file system went read-only: MariaDB died, SSH still works."""
    lab.cluster()
    lab.n["db-01"].up, lab.n["db-01"].disk_ro = False, True
    lab.w.links()
    j = lab.go("failover", cluster_id=lab.cid)
    fence = lab.svc.db.one("SELECT outcome FROM job_steps WHERE job_id=? AND key='fence'", (j["id"],))["outcome"]
    assert j["status"] == "succeeded" and "노드 설정 변경 불가" in fence and "쓰기 가능 상태로 시작할 수 있으니" in fence


@pytest.mark.parametrize("kind", ["switchover", "failover"])
def test_a_new_primary_whose_file_could_not_be_written_is_recorded_with_what_is_left(lab, kind):
    lab.cluster()
    lab.n["db-02"].disk_ro = True
    if kind == "failover":
        lab.n["db-01"].up = False
        lab.w.links()
    j = lab.go(kind, cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    assert j["status"] == "failed" and lab.primary() == "db-02" and lab.w.writers() == ["db-02"]
    assert f"db-02의 {CNF}에 read_only = ON이 남아" in j["result"]["attention"]["action"]


def both_write(lab):
    """The Controller died right after db-02's file was opened, db-02 took writes, db-01 was opened by hand."""
    lab.w.fault("died-lost", node=lab.n["db-02"], match="write ")
    lab.switchover()
    for row in range(700, 703):
        lab.w.app_write(lab.n["db-02"], row)
    open_by_hand(lab)
    lab.w.app_write(lab.n["db-01"], 600)
    lab.boot()
    lab.collect()
    assert file_opened(lab) and lab.primary() == "db-01"


@pytest.mark.parametrize("why", ["it cannot follow", "SQL is cut"])
def test_a_candidate_that_does_not_follow_the_new_primary_is_closed_all_the_same(lab, why):
    lab.cluster()
    both_write(lab)
    if why == "it cannot follow":           # it has writes of its own, and so has the new primary
        lab.w.fault("call", node=lab.n["db-02"], match="CHANGE MASTER", call=lambda: [lab.w.app_write(lab.n["db-03"], 900 + i) for i in range(2)])
    lab.n["db-02"].reach = why != "SQL is cut"
    move_on(lab)
    assert lab.primary() == "db-03" and lab.role("db-02") == "fenced" and not file_opened(lab)
    lab.w.max_writers = 2
    lab.n["db-02"].restart()                # its server reboots
    lab.w.links()
    assert lab.w.writers() == ["db-03"]


def test_a_failover_is_refused_at_once_while_the_kept_candidate_refuses_connections(lab, monkeypatch):
    lab.cluster()
    abandoned(lab)
    back_but_full(lab, monkeypatch)
    lab.n["db-02"].restart()
    lab.n["db-01"].up = False
    lab.w.links()
    lab.collect()
    with pytest.raises(PlanBlocked) as e:
        lab.plan("failover", cluster_id=lab.cid)
    assert any("db-02가 실행 중이지만 접속을 거절해" in r and "중지하거나 서버를 끈 뒤 다시 계획" in r and "격리된" not in r for r in e.value.reasons), e.value.reasons
    assert lab.finish(restart_plan(lab, "db-02", "stop")["id"])["status"] == "succeeded"
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded" and lab.primary() == "db-03" and lab.w.writers() == ["db-03"]


@pytest.mark.parametrize("why", ["disk", "SSH is cut"])
def test_a_rejoin_closes_the_returned_server_before_it_touches_its_file(lab, why):
    """The failed primary came back writable: a file that cannot be written must not leave it that way."""
    lab.cluster()
    lab.n["db-01"].up = lab.n["db-01"].ssh_up = False       # its file could not be closed
    lab.w.links()
    assert lab.go("failover", cluster_id=lab.cid)["status"] == "succeeded"
    lab.n["db-01"].ssh_up, lab.n["db-01"].disk_ro = True, why == "disk"
    lab.n["db-01"].restart()
    lab.w.links()
    lab.w.fault("refused", node=lab.n["db-01"], match="SET GLOBAL read_only=ON")    # the collector could not close it
    lab.collect()
    assert lab.w.writers() == ["db-01", "db-02"]            # shown with the rejoin as the way out
    jid = lab.plan("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-01"])
    if why != "disk":
        lab.w.fault("refused", node=lab.n["db-01"], match="write ")
    j = lab.finish(jid)
    assert j["status"] == "failed" and lab.w.writers() == ["db-02"] and lab.role("db-01") == "fenced"
    lab.n["db-01"].disk_ro = False          # repaired
    assert lab.go("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-01"])["status"] == "succeeded" and lab.role("db-01") == "replica"
