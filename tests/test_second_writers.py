"""A server that accepts writes next to the primary: found before a role change, closed when DBOC had isolated it, never called verified.

The stories came out of the role model (role_model.py) in this or a longer form. Stand-in servers (fakes.py)."""
import pytest

from dboc.jobs import PlanBlocked

from fakes import CNF, Lab


@pytest.fixture
def lab(tmp_path, monkeypatch):
    x = Lab(tmp_path, monkeypatch, light=True)
    x.cluster(proxies=1)
    x.w.traffic = True
    yield x
    assert x.w.unscripted == []
    x.close()


def opened_by_hand(lab, name):
    lab.w.set_read_only(lab.n[name], False)


@pytest.mark.parametrize("name", ["db-03", "db-02"], ids=["another replica", "the candidate"])
def test_no_switchover_is_planned_while_another_server_accepts_writes(lab, name):
    opened_by_hand(lab, name)
    with pytest.raises(PlanBlocked) as e:
        lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    assert name in str(e.value.reasons) and "쓰기 가능" in str(e.value.reasons)


def test_a_server_opened_after_the_plan_stops_the_switchover_before_writes_stop(lab):
    jid = lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    opened_by_hand(lab, "db-03")
    j = lab.finish(jid)
    assert j["status"] == "failed" and j["steps"]["precheck"] == "failed" and "db-03" in j["error"]
    assert not lab.n["db-01"].read_only and lab.n["db-02"].read_only


def test_a_server_opened_during_the_switchover_stops_the_promotion_and_the_old_primary_goes_on(lab):
    jid = lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    lab.w.fault("call", node=lab.n["db-02"], match="MASTER_GTID_WAIT", call=lambda: opened_by_hand(lab, "db-03"))
    j = lab.finish(jid)
    assert j["status"] == "failed" and j["steps"]["promote"] == "failed" and "db-03" in j["error"]
    assert not lab.n["db-01"].read_only and lab.n["db-02"].read_only and lab.primary() == "db-01"


def failed_over(lab):
    """db-01 is cut off, alive and unchanged: its config file cannot be reached. db-03 does not find it again (or it would take its writes over)."""
    old = lab.n["db-01"]
    lab.n["db-03"].channel["blocked"] = True
    old.reach = old.ssh_up = False
    old.island = True
    lab.w.links()
    return lab.plan("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])


def back(lab):
    n = lab.n["db-01"]
    n.reach = n.ssh_up = True
    n.island = False
    lab.w.links()


@pytest.mark.parametrize("when", ["SET GLOBAL read_only=OFF", "INSERT INTO dboc_meta.deploy_check"], ids=["with the promotion", "during the verification"])
def test_the_old_primary_that_returns_during_the_failover_is_closed(lab, when):
    jid = failed_over(lab)
    lab.w.fault("call", node=lab.n["db-02"], match=when, call=lambda: back(lab))
    j = lab.finish(jid)
    assert lab.w.writers() == ["db-02"] and j["status"] == "succeeded"
    assert "db-01" in j["log"] and "쓰기를 닫" in j["log"]


def test_a_failover_is_not_verified_while_the_old_primary_cannot_be_closed(lab):
    jid = failed_over(lab)
    lab.w.fault("call", node=lab.n["db-02"], match="SET GLOBAL read_only=OFF", call=lambda: back(lab))
    lab.w.fault("refused", node=lab.n["db-01"], match="SET GLOBAL read_only=ON", times=99)
    j = lab.finish(jid)
    assert j["status"] == "failed" and "db-01" in j["error"] and "쓰기" in j["error"]
    assert lab.primary() == "db-02" and lab.role("db-01") == "fenced"


def isolated(lab):
    assert lab.finish(failed_over(lab))["status"] == "succeeded"
    assert lab.role("db-01") == "fenced" and lab.n["db-01"].writable


def test_an_isolated_server_that_returns_writable_is_closed_by_the_next_round(lab):
    isolated(lab)
    back(lab)
    assert lab.w.writers() == ["db-01", "db-02"]
    lab.collect()
    assert lab.w.writers() == ["db-02"]
    ev = lab.svc.db.one("SELECT * FROM events WHERE title LIKE '%격리%' AND title LIKE '%닫%'")
    assert "db-01" in ev["title"] + ev["detail"] and "재합류" in ev["detail"]
    lab.collect()
    assert lab.svc.db.one("SELECT COUNT(*) AS n FROM events WHERE title LIKE '%격리%' AND title LIKE '%닫%'")["n"] == 1


def test_it_stays_an_alert_while_it_cannot_be_closed(lab):
    isolated(lab)
    back(lab)
    lab.w.fault("refused", node=lab.n["db-01"], match="SET GLOBAL read_only=ON", times=99)
    lab.collect()
    assert [a["host"] for a in lab.alerts() if a["level"] == "bad"] == ["db-01"]


def test_the_only_open_server_is_left_alone(lab):
    """The recorded primary takes no writes: closing the isolated one would leave nobody, and a person has to look anyway."""
    isolated(lab)
    lab.n["db-02"].up = False
    back(lab)
    lab.collect()
    assert lab.w.writers() == ["db-01"]


def test_a_replica_that_a_person_opened_is_reported_and_not_touched(lab):
    opened_by_hand(lab, "db-03")
    lab.collect()
    assert lab.w.writers() == ["db-01", "db-03"] and "db-03" in [a["host"] for a in lab.alerts() if a["level"] == "bad"]


def test_a_plan_from_before_two_switchovers_is_out_of_date_even_when_the_roles_look_the_same(lab):
    stop = lab.plan("service-control", host_id=lab.hid["db-01"], action="stop")
    assert lab.switchover("db-02")["status"] == lab.switchover("db-01")["status"] == "succeeded"
    with pytest.raises(PlanBlocked) as e:
        lab.svc.jobs.approve(stop, "admin1", "db-01")
    assert "역할" in str(e.value) and lab.n["db-01"].up


def test_a_plan_of_the_version_before_is_still_accepted(lab):
    """1.3 stored no generation: the roles alone decide, as they did."""
    jid = lab.plan("service-control", host_id=lab.hid["db-03"], action="stop")
    lab.svc.db.execute("UPDATE jobs SET plan_json=json_remove(plan_json, '$._roles.changes') WHERE id=?", (jid,))
    assert lab.finish(jid)["status"] == "succeeded"


def test_a_failover_plan_names_the_replica_that_could_not_be_asked(lab):
    """It may hold writes that nobody else received, and those are lost when another one is promoted: the plan has to say so."""
    lab.n["db-01"].up = False
    lab.w.links()
    lab.n["db-02"].reach = lab.n["db-02"].ssh_up = False
    plan = lab.job(lab.plan("failover", cluster_id=lab.cid))["plan"]
    assert "db-02" in plan["warning"] and "잃" in plan["warning"] and "db-03" in plan["summary"]


def test_and_says_nothing_of_the_kind_when_all_of_them_answered(lab):
    lab.n["db-01"].up = False
    lab.w.links()
    assert not lab.job(lab.plan("failover", cluster_id=lab.cid))["plan"]["warning"]


def in_doubt(lab):
    """The promotion of db-02 was applied, its reply lost, and the operator went on with db-01: db-02 comes back accepting writes."""
    jid = lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    lab.w.fault("cut-lost", node=lab.n["db-02"], match="SET GLOBAL read_only=OFF")
    assert lab.finish(jid)["result"]["promotion"] == "unknown"
    lab.collect()
    lab.n["db-01"].files[CNF] = lab.n["db-01"].files[CNF].replace("read_only = ON\n", "")
    assert lab.go("service-control", host_id=lab.hid["db-01"], action="restart")["status"] == "succeeded"
    lab.collect()
    lab.n["db-02"].reach = lab.n["db-02"].ssh_up = True
    assert lab.w.writers() == ["db-01", "db-02"]


def test_a_candidate_in_doubt_is_reported_with_the_question_and_not_touched(lab):
    """Closing it would be an answer to the question whose data counts. (Tried for 1.4 and dropped: it made the way back longer for those who choose it.)"""
    in_doubt(lab)
    lab.collect()
    assert lab.w.writers() == ["db-01", "db-02"]
    assert any("db-02" in a["action"] and "어느 쪽을 쓸지" in a["action"] for a in lab.alerts()), [a["action"] for a in lab.alerts()]


def test_a_switchover_to_a_third_server_closes_the_candidate_in_doubt_before_writes_stop(lab):
    in_doubt(lab)
    lab.collect()
    jid, n = lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-03"]), len(lab.w.history)
    lab.finish(jid)
    first = lab.w.history[n]
    assert first.startswith("db-02: read_only=ON") and lab.w.writers() == ["db-03"], lab.w.history[n:]


def test_a_close_that_still_waits_on_the_server_does_not_undo_a_promotion(lab):
    n = lab.n["db-02"]
    n.waiting[9999] = ("SET GLOBAL read_only=ON", lambda: lab.w.set_read_only(n, True))
    assert lab.switchover("db-02")["status"] == "succeeded"
    lab.w.aftermath()
    assert lab.w.writers() == ["db-02"]


def test_a_rejoin_does_not_close_the_only_writer(lab):
    """Found by a thirty-minute hunt of the role model: planned while the candidate of an unknown promotion was closed, run after it had been opened and took writes.
    The plan refuses that; the job closed it, refused its history, and nobody accepted writes any more."""
    jid = lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    lab.w.fault("died", node=lab.n["db-02"], match="SET GLOBAL read_only=OFF")
    assert lab.finish(jid)["status"] == "controller-died"
    lab.boot()
    rejoin = lab.plan("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-02"])
    opened_by_hand(lab, "db-02")
    lab.n["db-02"].write()
    j = lab.finish(rejoin)
    assert j["status"] == "failed" and "db-02" in j["error"] and "읽기 전용" in j["error"]
    assert lab.w.writers() == ["db-02"]


def test_a_rejoin_still_closes_first_when_the_primary_cannot_be_asked(lab):
    """It may be accepting writes: closing the other one is the safe side."""
    lab.n["db-02"].channel["blocked"] = True
    rejoin = lab.plan("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-02"])
    opened_by_hand(lab, "db-02")
    lab.n["db-01"].reach = False
    lab.finish(rejoin)
    assert lab.w.writers() == ["db-01"]


def test_a_healthy_replica_is_not_called_diverged_while_writes_go_on(lab):
    """The primary was read first: what it committed and sent on until the replica was read counted as the replica's own."""
    lab.w.fault("call", node=lab.n["db-02"], match="gtid_binlog_state", call=lambda: lab.n["db-01"].write())
    assert lab.plan("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-02"])


@pytest.mark.parametrize("line", ["", "read_only = ON\nread_only = OFF\n"], ids=["the line is gone", "a later line says the opposite"])
def test_a_replica_whose_file_was_opened_after_the_plan_is_not_started(lab, line):
    """Found by the hunt: the file was looked at for the plan only, and DBOC's own restart opened the second writer."""
    jid = lab.plan("service-control", host_id=lab.hid["db-02"], action="restart")
    lab.n["db-02"].files[CNF] = "[mariadb]\nserver_id = 1002\n" + line
    j = lab.finish(jid)
    assert j["status"] == "failed" and "read_only" in j["error"] and "다시 계획" in j["error"]
    assert lab.w.writers() == ["db-01"]


def test_it_is_started_when_the_plan_said_so(lab):
    lab.n["db-02"].files[CNF] = "[mariadb]\nserver_id = 1002\n"
    jid = lab.plan("service-control", host_id=lab.hid["db-02"], action="restart")
    assert "쓰기 노드가 둘" in str(lab.job(jid)["plan"]["notes"])
    assert lab.finish(jid)["steps"]["act"] == "succeeded"           # started; that it does not replicate any more is said by the next step


def test_a_plan_of_an_earlier_version_is_refused_without_a_false_reason(lab):
    lab.n["db-02"].files[CNF] = "[mariadb]\nserver_id = 1002\n"
    jid = lab.plan("service-control", host_id=lab.hid["db-02"], action="restart")
    lab.svc.db.execute("UPDATE jobs SET params_json=json_remove(params_json, '$.starts_open') WHERE id=?", (jid,))
    j = lab.finish(jid)
    assert j["status"] == "failed" and "다시 계획" in j["error"] and "계획 때와 달리" not in j["error"]


def test_the_collector_does_not_pile_up_statements_that_wait(lab):
    """Found in the review: closing an isolated server waits behind a lock, the client gives up, and the next round sent one more."""
    jid = failed_over(lab)
    assert lab.finish(jid)["status"] == "succeeded"
    back(lab)
    lab.w.fault("late", node=lab.n["db-01"], match="SET GLOBAL read_only=ON", times=9)
    for _ in range(3):
        lab.collect()
    assert len(lab.n["db-01"].waiting) == 1


# ---- ProxySQL: MEMORY is what is edited, RUNTIME is what routes

def test_a_fence_that_reached_only_the_memory_of_proxysql_is_loaded_by_the_next_job(lab):
    """Found by the role model: the Controller died between UPDATE and LOAD. Every later look at MEMORY said 'fenced', while applications were still sent there.
    A real ProxySQL 3.0.9 shows the same: MEMORY OFFLINE_HARD, RUNTIME ONLINE."""
    old, px = lab.n["db-01"], next(iter(lab.w.proxies.values()))
    old.up = False
    lab.w.links()
    lab.w.fault("died", node=px, match="LOAD MYSQL SERVERS TO RUNTIME")
    jid = lab.plan("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    assert lab.finish(jid)["status"] == "controller-died"
    lab.boot()
    assert {r["status"] for r in px.loaded if r["host"] == old.addr} == {"ONLINE"}, "as it was left"
    j = lab.go("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    assert j["status"] == "succeeded", j["error"]
    assert px.status(old.addr) == {"OFFLINE_HARD"} and px.writers() == ["db-02"]


def test_a_switchover_that_proxysql_does_not_follow_says_what_to_do(lab):
    px = next(iter(lab.w.proxies.values()))
    px.memory = [r for r in px.memory if r["host"] != lab.n["db-02"].addr]      # somebody took the candidate out of it
    px.loaded = [dict(r) for r in px.memory]
    j = lab.go("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])
    assert j["status"] == "succeeded" and "px-01" in j["log"] and "재구성" in j["log"].split("다음 행동")[1]


# ---- found by the long hunt before the release

def dead_primary(lab):
    lab.n["db-01"].up = False
    lab.w.links()
    return lab.plan("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])


def test_the_file_of_a_stopped_primary_is_closed_at_the_second_try(lab):
    """One dropped SSH channel was enough to promote beside a server that starts open."""
    jid = dead_primary(lab)
    lab.w.fault("refused", node=lab.n["db-01"], match="60-dboc.cnf")
    j = lab.finish(jid)
    assert j["status"] == "succeeded", j["error"]
    lab.n["db-01"].restart()
    assert lab.w.writers() == ["db-02"]


def test_a_stopped_primary_whose_file_stays_open_is_looked_at_again_and_said(lab):
    """A disk that takes no writes: the failover goes on (that may be why the server died), and says what is left to do."""
    jid = dead_primary(lab)
    lab.w.fault("refused", node=lab.n["db-01"], match="60-dboc.cnf", times=9)
    j = lab.finish(jid)
    assert j["status"] == "succeeded", j["error"]
    assert "db-01" in j["result"]["attention"]["why"] and "켜지 마세요" in j["result"]["attention"]["action"]


def test_a_stopped_primary_whose_file_stays_open_and_that_starts_meanwhile_is_not_passed_over(lab):
    old, cand = lab.n["db-01"], lab.n["db-02"]
    jid = dead_primary(lab)
    lab.w.fault("refused", node=old, match="60-dboc.cnf", times=9)

    def hung_start():                                   # it runs again and answers nobody yet
        old.up, old.read_only, old.reach, old.island = True, 0, False, True
    lab.w.fault("call", node=cand, match="MASTER_GTID_WAIT", call=hung_start)
    j = lab.finish(jid)
    assert j["status"] == "failed" and not cand.writable
    assert "멈춰 있는 것을 다시 확인하지 못했습니다" in j["error"]


def test_a_rejoin_that_closed_a_server_and_cannot_ask_the_primary_says_that_nobody_may_take_writes(lab):
    jid = lab.plan("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-03"])
    lab.w.set_read_only(lab.n["db-03"], False)
    lab.n["db-01"].up = False
    lab.w.links()
    j = lab.finish(jid)
    assert j["status"] == "failed" and lab.w.writers() == []
    assert "db-03" in j["result"]["attention"]["why"] and "Failover" in j["result"]["attention"]["action"]


def test_a_rejoin_that_could_not_close_the_server_does_not_say_that_it_did(lab):
    jid = lab.plan("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-03"])
    lab.w.set_read_only(lab.n["db-03"], False)
    lab.n["db-01"].up = False
    lab.w.links()
    lab.w.fault("refused", node=lab.n["db-03"], match="SET GLOBAL read_only=ON", times=9)
    j = lab.finish(jid)
    assert j["status"] == "failed" and lab.w.writers() == ["db-03"]
    assert "닫았고" not in j["log"] + str(j["result"])
