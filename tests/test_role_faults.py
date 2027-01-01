"""One fault at every remote statement of a role change: how many nodes accept writes afterwards, and does DBOC know which one?

The operations come from a run without faults, so a statement added to a step later is covered without touching this file.
Stand-in nodes only (see fakes.py): this proves the Controller's decisions, not MariaDB's behaviour (모의 검증)."""
import re

import pytest

from dboc.jobs import PlanBlocked

from fakes import CNF, Lab

FAULTS = {                       # name -> what happens at that statement
    "거절": "refused", "적용됨·응답 없음": "lost", "늦게 적용": "late", "끊김": "cut", "적용 뒤 끊김": "cut-lost",
    "취소": "cancel", "Controller 재시작": "died", "적용 뒤 Controller 재시작": "died-lost",
}


def switch(lab):
    lab.cluster(proxies=1)
    lab.w.traffic = True
    return lab.plan("switchover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])


def operations(tmp_path_factory, start=switch) -> list[tuple[int, str, str, str]]:
    """(offset after approval, step, node, statement), the first and the last time each one is used."""
    with pytest.MonkeyPatch.context() as mp:
        lab = Lab(tmp_path_factory.mktemp("clean"), mp, light=True)
        jid = start(lab)
        n0 = len(lab.w.trace)
        assert lab.finish(jid)["status"] == "succeeded"
        ops, seen = [], {}
        for i, (node, text, step) in enumerate(lab.w.trace[n0:]):
            seen.setdefault((step, node, text[:60]), []).append((i, step, node, text))
        lab.close()
    for hits in seen.values():
        ops += [hits[0]] + ([hits[-1]] if len(hits) > 1 else [])
    return sorted(ops)


def failover(lab):
    lab.cluster(proxies=1)
    lab.w.traffic = True
    lab.n["db-01"].up = False
    lab.w.links()
    lab.w.max_writers = 0
    return lab.plan("failover", cluster_id=lab.cid, candidate_service_id=lab.sid["db-02"])


def verdict(lab, jid, settled=False) -> str:
    """'' when the state is acceptable, else what is wrong with it."""
    w, bad = lab.w, []
    if w.max_writers > 1:
        bad.append(f"쓰기 노드 {w.max_writers}개")
    now = w.writers()
    if len(now) == 1:
        node = lab.n[now[0]]
        if lab.primary() != node.name and (settled or node.reach):
            bad.append(f"DBOC 기록 {lab.primary()} ≠ 실제 {node.name}")
        elif lab.primary() != node.name and "다음 행동" not in lab.job(jid)["log"]:
            bad.append("쓰기 노드에 연결할 수 없는데 다음 행동 없음")
        if w.lost_writes(node):
            bad.append("확인된 쓰기 손실")
        if "read_only = ON" in node.files[CNF] and CNF not in lab.job(jid)["log"]:
            bad.append("쓰기 노드가 다음 시작에 읽기 전용이 되는데 알리지 않음")
    elif not now:
        # a failover that ended before its first change leaves the outage it found: the cluster screen already says what to do
        untouched = lab.job(jid)["type"] == "failover" and lab.job(jid)["steps"]["fence"] in ("not-run", "cancelled", "pending")
        if "다음 행동" not in lab.job(jid)["log"] and not untouched:
            bad.append("쓰기 노드 0, 작업 기록에 다음 행동 없음")
        if not any(a["level"] == "bad" and a.get("action") for a in lab.alerts()):
            bad.append("쓰기 노드 0, 클러스터 화면에 안내 없음")
    return "; ".join(bad)


def way_out(lab, start) -> str:
    """With no writer left, do what the job log says. '' when that brings back exactly one writer that DBOC knows."""
    said = lab.job(lab.svc.db.one("SELECT MAX(id) AS n FROM jobs")["n"])["log"]
    took_writes = lab.primary() == "db-02"
    if not took_writes:
        try:
            if start is failover:
                lab.go("failover", cluster_id=lab.cid)
            else:
                lab.plan("rejoin", cluster_id=lab.cid, service_id=lab.sid["db-02"])
                lab.go("service-control", host_id=lab.hid["db-01"], action="restart")
        except PlanBlocked:
            took_writes = True
    if took_writes:                 # by hand on the server, as described
        if CNF not in said:
            return "후보가 쓰기를 받았는데 여는 방법이 적혀 있지 않음"
        lab.n["db-02"].files[CNF] = lab.n["db-02"].files[CNF].replace("read_only = ON\n", "")
        lab.n["db-02"].restart()
    lab.collect()
    ok = lab.w.writers() == [lab.primary()] and lab.w.max_writers <= 1 and not lab.w.lost_writes(lab.n[lab.primary()])
    return "" if ok else f"안내대로 했지만 쓰기 {lab.w.writers()}, 기록 {lab.primary()}"


def inject(tmp, op, mode, start=switch):
    """Run the job with one fault. Returns (what is wrong right after it, what is wrong once links and late statements settled, summary)."""
    with pytest.MonkeyPatch.context() as mp:
        lab = Lab(tmp, mp, light=True)
        jid = start(lab)
        at = len(lab.w.trace) + op[0]
        if mode == "cancel":
            lab.w.fault("call", at=at, call=lambda: lab.svc.jobs.cancel(jid, "admin1"))
        elif mode in ("old restarts", "old stops"):         # the old primary, whatever server this statement is for
            lab.w.fault("call", at=at, call=lambda: by_itself(lab, mode == "old restarts"))
        else:
            lab.w.fault(mode, at=at)
        j = lab.finish(jid)
        if j["status"] == "controller-died":
            lab.boot()
            j = lab.job(jid)
        lab.collect()
        first = verdict(lab, jid)
        lab.w.aftermath(stay_down=("db-01",) if start is failover else ())
        lab.collect()
        later, summary = verdict(lab, jid, settled=True), f"{j['status']}, 쓰기 {lab.w.writers()}"
        if not first and not later and not lab.w.writers():
            later, summary = way_out(lab, start), summary + " → 안내대로 회복"
        unscripted = list(lab.w.unscripted)
        lab.close()
        assert unscripted == []
        return first, later, summary


def by_itself(lab, again):
    """The old primary stops, and its service manager starts it again: at once, or after the job (World.aftermath)."""
    old = lab.n["db-01"]
    old.up = False
    lab.w.changed(old, "crash")
    if again:
        old.restart()
    lab.w.links()


READS = re.compile(r"^(SELECT|SHOW|ssh: (cat|systemctl (is-active|show)))")


def sweep(tmp_path_factory, mode, start=switch):
    out = []
    for op in operations(tmp_path_factory, start):
        if mode in ("lost", "late", "cut-lost", "died-lost") and READS.match(op[3]):
            continue                # nothing to apply: the same as refused, cut or died at this statement
        first, later, summary = inject(tmp_path_factory.mktemp("f"), op, mode, start)
        out.append((op, first, later, summary))
    return out


@pytest.mark.parametrize("name", FAULTS, ids=FAULTS.values())
@pytest.mark.parametrize("start", [switch, failover], ids=["switchover", "failover"])
def test_a_fault_anywhere_leaves_one_known_writer_or_a_reason_and_a_way_out(tmp_path_factory, start, name):
    bad = [f"{op[1]} / {op[2]} / {op[3][:70]!r}: {first or later} ({summary})"
           for op, first, later, summary in sweep(tmp_path_factory, FAULTS[name], start) if first or later]
    assert not bad, "\n" + "\n".join(bad)


@pytest.mark.parametrize("mode", ["old restarts", "old stops", "crash"])
def test_an_old_primary_that_starts_again_by_itself_is_no_second_writer(tmp_path_factory, mode):
    """At every statement of a switchover. "crash": the server that statement is for."""
    two = [f"{op[1]} / {op[2]} / {op[3][:70]!r}: {first or later} ({summary})"
           for op, first, later, summary in sweep(tmp_path_factory, mode) if "쓰기 노드 2개" in first + later]
    assert not two, "\n" + "\n".join(two)


def test_simulated_death_serializes_sqlite_close_with_inflight_reads(tmp_path, monkeypatch):
    """Avoid crashing the interpreter by closing SQLite inside a concurrent db.one()."""
    from contextlib import contextmanager

    lab = Lab(tmp_path, monkeypatch, light=True)
    lock = lab.svc.db._lock
    acquired = []

    @contextmanager
    def tracked():
        with lock:
            acquired.append(True)
            yield

    monkeypatch.setattr(lab.svc.db, "_lock", tracked())
    lab.w.dead = True
    lab.w.on_death()
    lab.close()
    assert acquired
