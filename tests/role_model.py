"""The rules about who accepts writes, and a player that tries to break them with several troubles at once.

A story is a list of steps, plain data: ["job", "switchover", "db-02", [[12, "crash", "db-01"], [20, "died"]]] and so on (see Play.step). test_role_model.py lets Hypothesis
make up stories and shorten the ones that break a rule; `replay` plays a written one again, without Hypothesis. Three things are looked at separately, never one for another:
what DBOC has recorded, where each ProxySQL sends writes, and which servers accept them (World.writers, from the servers themselves).

    python -m tests.role_model --minutes 50 --workers 4 --out broken/        # the long run before a release
    python -m tests.role_model --replay broken/story.json

Stand-in servers (fakes.py): this proves the decisions of the Controller, not how MariaDB or ProxySQL behave."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from fakes import CNF, ControllerDied, Lab  # noqa: E402

from dboc.db import jloads  # noqa: E402
from dboc.jobs import FINAL, PlanBlocked, StepFailed  # noqa: E402
from dboc.ssh import SSHError  # noqa: E402

NODES = ("db-01", "db-02", "db-03")
ROLE_KINDS = ("switchover", "failover", "failover-named", "rejoin")
KINDS = (*ROLE_KINDS, "start", "stop", "restart")
FAULTS = ("refused", "lost", "late", "cut", "cut-lost", "died", "died-lost")        # what happens to the statement itself (World.fault)
WORLD = ("crash", "boot", "island", "blind", "hang", "heal", "late-now")               # what happens to a server, whoever is talking to it
READS = re.compile(r"^(SELECT|SHOW|ssh: (cat|systemctl (is-active|show)|date|sh -s|ss |look)|connect)")
TWO = "쓰기 노드가 둘"


class Broken(AssertionError):
    """A rule does not hold. The text says which, the story how to get there."""


async def _in_turn(f, *args, **kw):
    """asyncio.to_thread without the thread: a story that is played again takes the same course."""
    await asyncio.sleep(0)
    return f(*args, **kw)


class Play:
    def __init__(self, tmp: Path, proxies: int = 1):
        self.mp = pytest.MonkeyPatch()
        self.mp.setattr(asyncio, "to_thread", _in_turn)
        self.lab = Lab(tmp, self.mp, light=True)
        self.lab.cluster(NODES, proxies=proxies)
        self.w, self.story, self.held = self.lab.w, [], []
        self.w.traffic, self.w.on_change = True, self._changed
        self.open_since: dict[str, int] = {}            # accepts writes and is within reach, since this length of the trace
        self.known_open: dict[str, bool] = {}           # the Controller turned to it while it was
        self.away_at_plan: set[str] = set()             # not within reach when the job was planned
        self.count: dict[str, int] = {}                 # what the story went through, to see how deep the stories get
        self.job_from, self.running, self.epoch = 0, [], 0
        self.moved = False
        self.shut_by_us = False                 # the last server that stopped accepting writes did so because of a statement of the running job
        self.found: list[str] = []
        self._mark()

    def close(self):
        self.w.on_change = None
        try:
            self.lab.close()
        finally:
            self.mp.undo()

    # ---- the story --------------------------------------------------------------------------------------
    def step(self, what: str, *args):
        self.story.append([what, *args])
        if what in WORLD:
            self._world(what, *args)
        else:
            {"job": self._job, "hold": self._hold, "run-held": self._run_held, "both": self._both, "again": self._again, "cancel-held": self._cancel_held, "by-hand": self._by_hand,
             "file-by-hand": self._file_by_hand, "controller-restarts": self._restart, "look": lambda: None}[what](*args)
        self._mark()
        self.look()

    def _world(self, what, name):
        n, w = self.lab.n[name], self.w
        if what == "crash" and n.up:
            n.up = False
            w.changed(n, "crash")
        elif what == "boot" and not n.up:
            n.restart()
        elif what == "island":              # its network is gone: it runs on, and nobody reaches it but an application next to it
            n.island, n.reach, n.ssh_up = True, False, False
        elif what == "blind":               # only the Controller does not reach it
            n.reach = n.ssh_up = False
        elif what == "hang":                # it answers nobody, its server can be reached with SSH; later it goes on where it was
            n.island, n.reach = True, False
        elif what == "heal":
            n.island, n.reach, n.ssh_up = False, True, True
        elif what == "late-now":
            waiting, n.waiting = n.waiting, {}
            for _, apply in waiting.values():
                try:
                    apply()
                except Exception:  # noqa: BLE001 — it failed on the server, nobody is left to hear about it
                    pass
        w.links()
        self._mark()

    def _by_hand(self, name, on):
        """Somebody changes read_only on the server itself."""
        if self.lab.n[name].up:
            self.w.set_read_only(self.lab.n[name], on == "on")

    def _file_by_hand(self, name, on):
        n = self.lab.n[name]
        n.files[CNF] = n.files[CNF].replace("read_only = ON\n", "") + ("read_only = ON\n" if on == "on" else "")

    def _restart(self):
        if not self.w.dead:
            self.w.dead = True
            self.w.on_death()
        self.lab.boot()

    # ---- jobs -------------------------------------------------------------------------------------------
    def _params(self, kind, name):
        lab = self.lab
        if kind in ("start", "stop", "restart"):
            return "service-control", dict(host_id=lab.hid[name], action=kind)
        if kind == "rejoin":
            return "rejoin", dict(cluster_id=lab.cid, service_id=lab.sid[name])
        return kind.split("-")[0], dict(cluster_id=lab.cid, **({} if kind == "failover" else {"candidate_service_id": lab.sid[name]}))

    def _trouble(self, events):
        for at, what, *who in events:
            where = len(self.w.trace) + at
            if what == "cancel":
                self.w.fault("call", at=where, call=lambda: self._cancel_running())
            elif what in FAULTS:
                self.w.fault(what, at=where)
            else:
                self.w.fault("call", at=where, call=lambda what=what, who=who: self._world(what, *who))

    def _cancel_running(self):
        for jid in self.running:
            try:
                self.lab.svc.jobs.cancel(jid, "admin1")
            except PlanBlocked:
                pass

    def _plan(self, kind, name) -> int | None:
        type_, params = self._params(kind, name)
        self.away_at_plan = {n for n in NODES if not self.lab.n[n].reach}
        try:
            return self.lab.run(self.lab.svc.jobs.create(type_, params, "admin1"))
        except (PlanBlocked, StepFailed, SSHError):
            return None

    def _hold(self, kind, name):
        """A plan that waits for its approval while other things happen."""
        self._begin()
        jid = self._plan(kind, name)
        if jid and self._status(jid) == "awaiting-approval":
            self.held.append((jid, self.epoch))
        elif jid:
            self._run([jid], [])

    def _begin(self):
        self.job_from, self.running, self.shut_by_us = len(self.w.trace), [], False

    def _job(self, kind, name, events):
        self._begin()
        needs_no_approval = kind in ("start",)
        if needs_no_approval:
            self._trouble(events)
        jid = None
        try:
            jid = self._plan(kind, name)
        except ControllerDied:
            pass
        if self.w.dead:
            self.w.faults.clear()
            return self.lab.boot()
        if not jid:
            self.w.faults.clear()
            return
        self._run([jid], [] if needs_no_approval else events)

    def _run_held(self, i, events):
        if self.held:
            jid, epoch = self.held.pop(i % len(self.held))
            self._begin()
            self._run([jid], events, planned=epoch)

    def _both(self, i, k, events):
        """Two approvals at the same moment."""
        if len(self.held) > 1:
            (a, ea), (b, eb) = self.held.pop(i % len(self.held)), self.held.pop(k % (len(self.held) - 1 or 1))
            self._begin()
            self._run([a, b], events, planned=max(ea, eb))        # refused for certain only when both are out of date

    def _again(self, i):
        """The same approval arrives a second time."""
        done = [r["id"] for r in self.lab.svc.db.all("SELECT id FROM jobs WHERE status NOT IN ('awaiting-approval') ORDER BY id")]
        if done:
            jid, before = done[i % len(done)], len(self.w.trace)
            try:
                self._approve(jid)
            except PlanBlocked:
                pass
            else:
                self._fail(f"작업 #{jid}이 두 번 승인됨")
            if len(self.w.trace) != before:
                self._fail(f"작업 #{jid}이 두 번 실행됨")

    def _cancel_held(self, i):
        if self.held:
            self.lab.svc.jobs.cancel(self.held.pop(i % len(self.held))[0], "admin1")

    def _status(self, jid):
        return self.lab.svc.db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"]

    def _approve(self, jid):
        j = self.lab.svc.db.one("SELECT h.name FROM jobs j JOIN hosts h ON h.id=j.host_id WHERE j.id=?", (jid,))
        self.lab.svc.jobs.approve(jid, "admin1", j["name"])

    def _run(self, jids, events, planned=None):
        lab, w, before = self.lab, self.w, len(self.w.trace)
        stale = planned is not None and planned != self.epoch
        old_primary, roles = lab.primary(), self._record()
        isolated = {n for n in NODES if lab.role(n) == "fenced"}
        self.running, self.moved = list(jids), False
        self._trouble(events)

        async def go():
            for jid in jids:
                if self._status(jid) == "awaiting-approval":
                    try:
                        self._approve(jid)
                    except PlanBlocked:
                        pass
            while lab.svc.jobs._tasks:
                await asyncio.gather(*lab.svc.jobs._tasks.values(), return_exceptions=True)
        try:
            lab.run(go())
        except BaseException:
            if not w.dead:
                raise
        w.faults.clear()
        self.running = []
        if w.dead:
            lab.boot()
        for jid in jids:
            if self._status(jid) == "awaiting-approval":          # refused: the operator gives it up
                lab.svc.jobs.cancel(jid, "admin1")
            elif self._status(jid) not in FINAL:
                self._fail(f"작업 #{jid}이 끝나지 않음: {self._status(jid)}")
        changes = [t for t in w.trace[before:] if not READS.match(t[1])]
        if stale and changes:
            self._fail(f"역할이 바뀐 뒤에 옛 계획(#{jids})이 실행됨: {changes[0]}")
        if self._record() != roles or self.moved:
            self.epoch += 1
        for jid in jids:
            j = lab.svc.db.one("SELECT type, status FROM jobs WHERE id=?", (jid,))
            self._count(f"{j['type']} {j['status']}")
        if len(jids) == 1:
            self._after(lab.job(jids[0]), old_primary, changes, isolated, quiet=not events)

    def _count(self, what):
        self.count[what] = self.count.get(what, 0) + 1

    def _after(self, j, old_primary, changes, isolated, quiet):
        """What the job says, against the servers."""
        lab = self.lab
        if sum("RESET SLAVE ALL" in t[1] for t in changes) > 1:
            self._fail(f"작업 #{j['id']}이 승격을 두 번 보냄")
        new = lab.primary()
        if j["type"] == "switchover" and j["status"] == "succeeded":
            old, now = lab.n[old_primary], lab.n[new]
            gone = [g for g in self.w.acked if g in set(old.log) and g not in set(now.log) and g[1] != now.sid]
            if gone and not old.writable:
                self._fail(f"계획된 교대가 확인된 쓰기를 잃음: {gone[:3]}")
        if j["status"] == "succeeded" and j["type"] in ("switchover", "failover", "rejoin"):
            have, said = set(lab.n[new].log), json.dumps([j["plan"], j["result"], j["log"]], ensure_ascii=False, default=str)
            for name in NODES:
                n, only = lab.n[name], [g for g in self.w.acked if g in set(lab.n[name].log) and g not in have]
                if not only or name == new or name in isolated:
                    continue
                if j["type"] == "rejoin" and lab.sid[name] != json.loads(j["params_json"]).get("service_id"):
                    continue            # it speaks for the server that it brought back; another one that somebody opened has its alert
                if lab.role(name) == "replica" and n.channel and n.reach and name not in (j["result"].get("left") or []):
                    self._fail(f"{j['type']} 성공이라는데 Replica {name}에만 있는 확인된 쓰기 {only[:2]}")
                if j["type"] == "failover" and name != old_primary and name not in said:
                    self._fail(f"Failover가 {new}를 골라 {name}가 가진 쓰기 {only[:2]}를 버리는데 {name}에 대한 말이 없음")
            if quiet and j["type"] != "rejoin":
                if not lab.n[new].writable:
                    self._fail(f"{j['type']} 성공이라는데 Primary {new}가 쓰기를 받지 않음")
                for p in self.w.proxies.values():
                    if p.up and p.reach and p.writers() != [new] and "미확인" not in said:
                        self._fail(f"{j['type']} 성공이라는데 {p.name}은 쓰기를 {p.writers()}로 보냄(Primary {new})")
        if j["type"] in ("switchover", "failover", "rejoin") and j["status"] in ("failed", "cancelled", "interrupted") and not self.w.writers() and self.shut_by_us and "다음 행동" not in j["log"] + str(j["error"]):
            self._fail(f"작업 #{j['id']}({j['type']}, {j['status']}) 뒤에 쓰기 노드가 없는데 다음 행동이 없음")

    def _record(self):
        return self.lab.primary(), tuple(self.lab.role(n) for n in NODES)

    # ---- the rules --------------------------------------------------------------------------------------
    def _fail(self, text):
        raise Broken(text)

    def _mark(self):
        for n in self.lab.n.values():
            if n.name in NODES:
                if not n.writable:
                    self.known_open.pop(n.name, None)
                elif self.w.looks.get(n.name, 0) > self.open_since.get(n.name, float("inf")):       # looked at while it was open and within reach
                    self.known_open[n.name] = True
                if n.writable and n.reach:
                    self.open_since.setdefault(n.name, len(self.w.trace))
                else:
                    self.open_since.pop(n.name, None)

    def _changed(self, node):
        """A server opened or closed. When the Controller opened it: could it know that another one was open?"""
        if not node.writable and node.name in self.open_since:
            self.shut_by_us = bool(self.w.by)
        if self.w.by and node.writable and not self.w.dead and node.name != self.lab.primary():
            self.moved = True                   # another server than the recorded primary was opened, whatever became of it
        by, others = self.w.by, [n for n in self.w.writers() if n != node.name]
        if by and node.writable and others and node.name not in self.open_since:
            accepted = self._accepted()
            for x in others:
                n, lab_role = self.lab.n[x], None if self.w.dead else self.lab.role(x)
                if TWO in accepted:         # the plan said so, and a person approved it
                    continue
                if lab_role == "fenced" and not n.reach:            # isolated earlier with the warning that it may come back like this
                    continue
                if not n.reach:
                    if x not in accepted and (self.known_open.get(x) or x in self.away_at_plan):
                        self.found.append(f"DBOC이 {node.name}를 여는 동안 {x}도 쓰기 가능(연결 안 됨), 계획에 {x}에 대한 말이 없음 — {by}")
                elif self.w.looks.get(x, 0) >= max(self.open_since.get(x, 0), 1) or self.w.looks.get(x, 0) <= self.job_from:
                    self.found.append(f"DBOC이 {x}가 쓰기 가능한데 {node.name}를 엶(볼 수 있었음) — {by}")
        self._mark()

    def _accepted(self) -> str:
        """Everything that the plans of the running jobs warned of."""
        if self.w.dead:
            return ""
        rows = [self.lab.svc.db.one("SELECT plan_json FROM jobs WHERE id=?", (i,)) for i in self.running]
        rows += self.lab.svc.db.all("SELECT plan_json FROM jobs WHERE status IN ('queued','running','verifying')")
        plans = [jloads(r["plan_json"], {}) or {} for r in rows]
        return json.dumps([[p.get("warning"), p.get("warnings"), p.get("notes")] for p in plans], ensure_ascii=False)

    def look(self):
        """What holds after every step, once the collector has been round."""
        if self.found:
            self._fail(self.found[0])
        lab, w = self.lab, self.w
        w.clock.offset += 90            # a certificate that could not be checked is looked at again a minute later
        alerts = lab.alerts()
        self._mark()
        bad = {a["host"] for a in alerts if a["level"] == "bad"}
        if len(w.writers()) > 1:
            self._count("쓰기 가능 2대")
            prim = lab.n[lab.primary()]
            if again := [n for n in NODES if lab.role(n) == "fenced" and lab.n[n].writable and lab.n[n].reach and prim.writable and prim.reach]:
                self._fail(f"격리한 {again[0]}가 돌아와 Primary {prim.name}와 함께 쓰기를 받는데, 수집이 돈 뒤에도 열려 있음")
        if not w.writers():
            self._count("쓰기 가능 0대")
        if any(lab.role(n) == "fenced" for n in NODES):
            self._count("격리된 서버 있음")
        prim, seen = lab.primary(), {n: self._observed(n) for n in NODES}
        for name in NODES:
            n = lab.n[name]
            if (n.up and n.reach) != bool(seen[name].get("sql_ok")):
                self._fail(f"{name}: 연결 {'됨' if n.up and n.reach else '안 됨'}인데 DBOC의 관측은 sql_ok={seen[name].get('sql_ok')}")
            if n.writable and n.reach and name != prim and name not in bad:
                self._fail(f"{name}가 쓰기를 받는데(기록된 Primary는 {prim}) 경보가 없음. 경보: {[(a['host'], a['what']) for a in alerts]}")
        if not any(lab.n[n].writable and lab.n[n].reach for n in NODES) and not bad:
            self._fail(f"쓰기를 받는 서버가 보이지 않는데 경보가 없음: {[(a['host'], a['level'], a['what']) for a in alerts]}")
        for a in alerts:
            if a["level"] == "bad" and not a.get("action"):
                self._fail(f"경보에 다음 행동이 없음: {a}")
        for p in w.proxies.values():
            for name in p.writers() if p.up else []:
                if name != prim and name not in bad:
                    self._fail(f"{p.name}이 쓰기를 {name}로 보내는데(기록된 Primary는 {prim}) 경보가 없음")
        if w.unscripted:
            self._fail(f"대역이 모르는 문장: {w.unscripted[:2]}")

    def _observed(self, name):
        return jloads(self.lab.svc.db.one("SELECT observed_json FROM services WHERE id=?", (self.lab.sid[name],))["observed_json"], {}) or {}

    def end(self):
        """All links come back and nothing new happens: whatever is wrong now is on the screen, and with one writer DBOC knows it."""
        for n in NODES:
            self._world("heal", n)
            self._world("late-now", n)
        for p in self.w.proxies.values():
            p.reach = p.ssh_up = True
        self.look()


def replay(story, tmp: Path | None = None) -> str:
    """'' when every rule holds to the end, else what broke."""
    own = tmp or Path(tempfile.mkdtemp(prefix="dboc-model-"))
    play = Play(own)
    try:
        for s in story:
            play.step(*s)
        play.end()
        return ""
    except Broken as e:
        return str(e)
    finally:
        play.close()
        if not tmp:
            shutil.rmtree(own, ignore_errors=True)


# ---- stories made up by Hypothesis ------------------------------------------------------------------------

COUNTS: dict[str, int] = {}


def machine():
    from hypothesis import strategies as st
    from hypothesis.stateful import RuleBasedStateMachine, rule

    node, few = st.sampled_from(NODES), st.integers(0, 3)
    event = st.one_of(st.tuples(st.integers(0, 45), st.sampled_from(FAULTS + ("cancel",))).map(list),
                      st.tuples(st.integers(0, 45), st.sampled_from(WORLD), node).map(list))
    events = st.lists(event, max_size=3, unique_by=lambda e: e[0])

    other, sound = st.integers(0, 1), st.sampled_from(("switchover", "switchover", "rejoin", "rejoin", "failover", "failover-named"))

    class Roles(RuleBasedStateMachine):
        def __init__(self):
            super().__init__()
            self.dir = Path(tempfile.mkdtemp(prefix="dboc-model-"))
            self.play = Play(self.dir)

        def go(self, *step):
            try:
                self.play.step(*step)
            except Broken as e:
                self.tell(e)

        def tell(self, e):
            raise Broken(f"{e}\nstory = {json.dumps(self.play.story, ensure_ascii=False)}") from None

        @rule(kind=st.sampled_from(KINDS), name=node, events=events)
        def job(self, kind, name, events):
            self.go("job", kind, name, events)

        def not_primary(self, i):
            return [n for n in NODES if n != self.play.lab.primary()][i]

        @rule(kind=sound, i=other, events=events)
        def role_job(self, kind, i, events):
            self.go("job", kind, self.not_primary(i), events)

        @rule(kind=sound, i=other)
        def hold_role_job(self, kind, i):
            self.go("hold", kind, self.not_primary(i))

        @rule(what=st.sampled_from(("crash", "island", "blind", "hang")), i=other, named=st.booleans(), events=events)
        def primary_fails(self, what, i, named, events):
            """Failover needs a primary that does not answer."""
            self.go(what, self.play.lab.primary())
            self.go("job", "failover-named" if named else "failover", self.not_primary(i), events)

        @rule(name=node)
        def comes_back(self, name):
            self.go("boot", name)
            self.go("heal", name)

        @rule(kind=st.sampled_from(KINDS), name=node)
        def hold(self, kind, name):
            self.go("hold", kind, name)

        @rule(i=few, events=events)
        def run_held(self, i, events):
            self.go("run-held", i, events)

        @rule(i=few, k=few, events=events)
        def both(self, i, k, events):
            self.go("both", i, k, events)

        @rule(i=st.integers(0, 9))
        def again(self, i):
            self.go("again", i)

        @rule(what=st.sampled_from(WORLD), name=node)
        def world(self, what, name):
            self.go(what, name)

        @rule(name=node, on=st.sampled_from(("on", "off")), file=st.booleans())
        def outside(self, name, on, file):
            self.go("file-by-hand" if file else "by-hand", name, on)

        @rule()
        def controller_restarts(self):
            self.go("controller-restarts")

        def teardown(self):
            for k, v in self.play.count.items():
                COUNTS[k] = COUNTS.get(k, 0) + v
            try:
                self.play.end()
            except Broken as e:
                self.tell(e)
            finally:
                self.play.close()
                shutil.rmtree(self.dir, ignore_errors=True)
    return Roles


def settings_for(examples: int, steps: int = 12, **more):
    from hypothesis import HealthCheck, settings
    return settings(max_examples=examples, stateful_step_count=steps, deadline=None, database=None, suppress_health_check=list(HealthCheck), **more)


def kind_of(broke: str) -> str:
    """The same rule broken in the same way, whatever the servers and numbers."""
    return re.sub(r"db-\d+|#\d+|\d+", "N", broke)[:60]


def shorten(story: list, until: float = float("inf")) -> tuple[list, str]:
    """Leave out steps, and troubles within a step, for as long as the same kind of thing breaks."""
    broke = replay(story)
    kind = kind_of(broke)

    def fewer(s):
        for i in range(len(s) - 1, -1, -1):
            yield s[:i] + s[i + 1:]
        for i, x in enumerate(s):
            if isinstance(x[-1], list):
                for k in range(len(x[-1])):
                    yield s[:i] + [[*x[:-1], x[-1][:k] + x[-1][k + 1:]]] + s[i + 1:]
    again = True
    while again and time.time() < until:
        again = False
        for shorter in fewer(story):
            if kind_of(out := replay(shorter)) == kind:
                story, broke, again = shorter, out, True
                break
    return story, broke


def hunt(seconds: float, seed_: int, out: Path) -> dict:
    """Stories until the time is over. What breaks is shortened and written to `out`, the shortest one of each kind, and the search goes on."""
    from hypothesis import Phase, seed
    from hypothesis.stateful import run_state_machine_as_test
    end, runs, kinds, stories = time.time() + seconds, 0, {}, [0]
    out.mkdir(exist_ok=True, parents=True)

    class Enough(Exception):
        pass

    class Counted(machine()):
        def __init__(self):
            if time.time() > end:
                raise Enough
            stories[0] += 1
            super().__init__()
    while time.time() < end:
        try:
            run_state_machine_as_test(seed(seed_ + runs)(Counted), settings=settings_for(300, phases=[Phase.generate], print_blob=False))
        except Enough:
            break
        except Exception as e:  # noqa: BLE001 — several different ones come as a group
            if time.time() > end:                   # stopped in the middle of a story: Hypothesis calls that inconsistent
                break
            for one in getattr(e, "exceptions", None) or [e]:
                if not isinstance(one, Broken):
                    raise
                story, broke = shorten(json.loads(str(one).rsplit("story = ", 1)[1]), end + 60)
                key = kind_of(broke)
                kinds[key] = kinds.get(key, 0) + 1
                f = out / (hashlib.sha256(key.encode()).hexdigest()[:10] + ".json")
                if broke and (not f.exists() or len(json.dumps(story)) < len(json.dumps(json.loads(f.read_text())["story"]))):
                    f.write_text(json.dumps({"broke": broke, "story": story}, ensure_ascii=False, indent=1))
        runs += 1
    return {"stories": stories[0], "broke": kinds, "went through": dict(sorted(COUNTS.items()))}


def main():
    import logging
    logging.disable(logging.CRITICAL)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--minutes", type=float, default=50)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", type=Path, default=Path("broken"))
    ap.add_argument("--replay", type=Path)
    a = ap.parse_args()
    if a.replay:
        print(replay(json.loads(a.replay.read_text())["story"]) or "모든 규칙이 지켜짐")
        return
    from concurrent.futures import ProcessPoolExecutor
    with ProcessPoolExecutor(a.workers) as pool:
        for r in pool.map(hunt, [a.minutes * 60] * a.workers, [a.seed + 100000 * i for i in range(a.workers)], [a.out] * a.workers):
            print(r)


if __name__ == "__main__":
    main()
