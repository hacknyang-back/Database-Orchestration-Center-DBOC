"""Which certificate each registered database server has, as that server itself says over SSH.

TLS alone does not tell who answers on the SQL port: anybody can make a certificate, and those of MariaDB and ProxySQL are self-signed. The SSH host key
of every server is pinned already, so the certificate is read there (openssl on the server asks its own SQL port) and its fingerprint is pinned here.

- MariaDB 11.4 and later make a new certificate at every start when none is configured (seen on 11.8.10). So another certificate than the pinned one is
  an ordinary thing after a restart, and also what somebody in the middle looks like. SSH tells the two apart: only what the server confirms is taken,
  with an event and an audit row. Nothing about the account is sent before that.
- A server that was verified once is never used without verification again, unless the server says over SSH that it has no TLS any more.
- A server without TLS, and one that could not be read yet, still work, so that an update cuts nobody off: with the sign-ins that do not show the
  password (sqlwire.CHALLENGE), without statements that carry one, and with a warning on the screen.
- While a server is refused, its SQL port is left alone until SSH answers: MariaDB blocks an address after max_connect_errors broken sign-ins.

Everything here runs in the threads that wait for SQL, never on the event loop."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import sqlite3
import threading
import time

from .db import Database
from .secrets import SecretStore
from .sqlwire import OtherCertificate, Untrusted
from .ssh import SSHError, SSHManager

log = logging.getLogger("dboc.dbcert")

ASK_S = 15              # one question over SSH, connection included
REFUSED_S = 30          # between two questions about a server that is refused
UNREAD_S = 60           # between two about one that could not be read yet
NO_TLS_S = 60           # between two about one that has no TLS by its own word, and shows a certificate
ROUNDS = 2              # a server that starts again while its certificate is being read shows a third one
AT_ONCE = 4             # questions at the same time, besides the connections of jobs and the collector
TURN_S = 45             # how long a question waits for its turn. Nobody waits that long for the answer

# The address first that the Controller itself used: another server can listen on 127.0.0.1. No sudo. PORT is a number.
SCRIPT = r"""
command -v openssl >/dev/null 2>&1 || { echo no-openssl; exit 0; }
set -- $SSH_CONNECTION
why=
for a in "$3" 127.0.0.1; do
  [ -n "$a" ] || continue
  case $a in *:*) a="[$a]";; esac
  out=$(timeout 5 openssl s_client -starttls mysql -connect "$a:PORT" </dev/null 2>&1)
  fp=$(printf '%s\n' "$out" | openssl x509 -noout -fingerprint -sha256 2>/dev/null)
  [ -n "$fp" ] && { echo "$fp"; exit 0; }
  case $out in *"does not support SSL"*) echo no-tls; exit 0;; esac
  why="$why $a: $(printf '%s\n' "$out" | grep -im1 'error\|refused\|errno' | cut -c1-120)"
done
echo "unread$why"
"""
_PRINT = re.compile(r"^sha256 Fingerprint=((?:[0-9A-F]{2}:){31}[0-9A-F]{2})\s*$", re.I)
NO_TLS = ""             # in place of a fingerprint: the server says that it has no TLS

RESTART = "MariaDB 11.4부터는 인증서를 따로 설정하지 않으면 시작할 때마다 새로 만듭니다."
BY_SSH, BY_PORT = "이 서버의 SSH 연결을 고치세요", "이 서버의 DB 서비스가 실행 중이고 이 포트에서 접속을 받는지 확인하세요"


class Unread(Exception):
    """The server could not be asked, or its answer says nothing. todo: what a person can do about it."""
    def __init__(self, why: str, todo: str = BY_SSH):
        super().__init__(why)
        self.todo = todo


class Busy(Exception):
    """The question was not asked: too many others are under way. That says nothing about the server."""


class Question:
    """One question to one server. It has its own time: whoever needs the answer waits for it as long as he can, and leaves it to the others then."""
    def __init__(self):
        self.answered = threading.Event()
        self.answer: str | Untrusted = Untrusted("서버의 인증서를 확인하지 못했습니다. 다음에 접속할 때 다시 확인합니다")     # until there is a fingerprint, whatever happens


class Trust:
    def __init__(self, db: Database, secrets: SecretStore, connect_timeout: float = 10.0):
        self.db, self.secrets, self.connect_timeout = db, secrets, connect_timeout
        self._open: dict[tuple, Question] = {}
        self._guard, self._slots = threading.Lock(), threading.BoundedSemaphore(AT_ONCE)

    # ---- connecting ------------------------------------------------------------------------------------
    def connect(self, make, host: str, port: int, until: float | None = None):
        """make(pin, met) opens the connection, and calls met() once the certificate is the pinned one. until: the last moment for all of it (time.monotonic)."""
        r = self._row(host, port)
        if r is None:                   # not a registered server
            return make(None, None)
        pin = self._expected(r, until)
        met = (lambda: self._cleared(r)) if r["error"] else None
        for left in range(ROUNDS, -1, -1):
            try:
                wire = make(pin, met)
                break
            except OtherCertificate as e:
                new = pin if not left else self._ask(r, until, not_=pin)
                if new == pin:
                    raise self._refuse(r, self._stranger(e.seen, pin)) from None
                pin, met = new or None, lambda: self._cleared(r)
        if r["fingerprint"] == NO_TLS and wire.seen and time.time() - r["checked_at"] > NO_TLS_S:      # it may have TLS now
            self._later(r)
        return wire

    def _expected(self, r: dict, until) -> str | None:
        if r["fingerprint"]:            # refused, and SSH has read the certificate since: that one is as good as any pin
            return r["fingerprint"] if not r["error"] or r["checked_at"] > r["error_at"] else self._ask(r, until) or None
        if r["fingerprint"] is None:
            if r["error_at"] is None or not r["known"]:     # the first time (what an attempt to register it left says nothing about now): worth waiting for
                with contextlib.suppress(Untrusted):
                    return self._ask(r, until) or None
            elif time.time() - r["error_at"] > UNREAD_S:    # it works without, so nobody waits
                self._later(r)
        elif r["error"] and time.time() - r["error_at"] > UNREAD_S:
            self._later(r)
        return None

    def _later(self, r):
        self._put(r, None)

    # ---- asking the server -----------------------------------------------------------------------------
    def _ask(self, r: dict, until: float | None, not_: str | None = None) -> str:
        """The fingerprint the server has now (NO_TLS: none), read over SSH and stored. Many connections meet the same change: the first one asks,
        all take the answer. not_: the pin that did not fit. Raises Untrusted when there is none, or none in time: that holds for this connection only."""
        ends = time.monotonic() + (ASK_S if until is None else min(ASK_S, (until - time.monotonic()) / 2))      # the rest is for the connection itself
        for _ in range(2):
            if ends <= time.monotonic():
                break
            q, joined = self._put(r, not_)
            if not q.answered.wait(ends - time.monotonic()):
                break
            if joined and not_ is not None and q.answer == not_:       # it may have been asked before the certificate changed
                continue
            if not isinstance(q.answer, str):
                raise Untrusted(str(q.answer))
            return q.answer
        else:
            return not_
        raise Untrusted("서버의 인증서를 SSH로 확인하는 중입니다. 이 접속은 기다릴 시간이 짧아 하지 않았습니다. 확인이 끝나면 다시 접속합니다")

    def _put(self, r: dict, not_: str | None) -> tuple[Question, bool]:
        """The question that is under way (True), or a new one, or one that has its answer already."""
        key = (r["host_id"], r["port"])
        with self._guard:
            if key in self._open:
                return self._open[key], True
            q, now = Question(), self._row(r["address"], r["port"]) or r
            if now["fingerprint"] is not None and not now["error"] and now["fingerprint"] != (r["fingerprint"] if not_ is None else not_):
                q.answer = now["fingerprint"]
            elif now["error"] and now["known"] and time.time() - now["error_at"] < (REFUSED_S if now["fingerprint"] else UNREAD_S):
                q.answer = Untrusted(now["error"])
            else:
                threading.Thread(target=self._find_out, args=(q, key, now), name="db-cert", daemon=True).start()
                self._open[key] = q
                return q, False
            q.answered.set()
            return q, False

    def _find_out(self, q: Question, key: tuple, r: dict):
        try:
            try:
                fp = self._read(r, ASK_S)
            except Busy:
                q.answer = Untrusted("다른 서버들의 인증서를 확인하느라 이 서버의 차례가 오지 않았습니다. 다음에 접속할 때 다시 확인합니다")
            except Unread as e:
                q.answer = Untrusted(f"서버의 인증서를 확인하지 못했습니다({e})")        # holds also when the database cannot be read below
                q.answer = self._refuse(r, f"서버의 인증서가 고정한 것과 다르거나 달랐는데, 지금 것을 서버에서 확인하지 못해 접속하지 않습니다({e}). {'' if self._proxy(r) else RESTART + ' '}"
                                           f"할 일: {e.todo}. {_AGAIN}" if r["fingerprint"] else f"인증서를 읽지 못했습니다({e}). 할 일: {e.todo}. {_AGAIN}")
            else:
                self._store(r, r, fp)
                q.answer = fp
        except Exception as e:          # noqa: BLE001 — also a Controller that is stopping
            log.warning("certificate of %s:%s not found out: %r", r["address"], r["port"], e)
        finally:
            with self._guard:
                self._open.pop(key, None)
            q.answered.set()

    def _read(self, r: dict, limit: float) -> str:
        if not self._slots.acquire(timeout=TURN_S):
            raise Busy
        try:
            out = asyncio.run(asyncio.wait_for(self._over_ssh(r), limit))
        except (asyncio.TimeoutError, TimeoutError):
            raise Unread("SSH 응답 시간 초과") from None
        except SSHError as e:
            raise Unread(f"SSH: {e}") from None
        except Exception as e:          # noqa: BLE001 — whatever it was, nobody vouches for the server
            log.warning("certificate of %s:%s not read: %r", r["address"], r["port"], e)
            raise Unread(f"SSH 오류({type(e).__name__})") from None
        finally:
            self._slots.release()
        last = (out.strip().splitlines() or [""])[-1].strip()
        if m := _PRINT.match(last):
            return m[1].upper()
        if last == "no-tls":
            return NO_TLS
        if last == "no-openssl":
            raise Unread("서버에 openssl이 없음", "이 서버에 openssl을 설치하세요")
        raise Unread(f"서버가 자기 {r['port']} 포트에서 인증서를 받지 못함{(': ' + last[6:].strip()[:200]) if last[6:].strip() and last.startswith('unread') else ''}", BY_PORT)

    def _proxy(self, r: dict) -> bool:
        return is_proxy(self.db, r["host_id"], r["port"])

    async def _over_ssh(self, r: dict) -> str:
        host = self.db.one("SELECT * FROM hosts WHERE id=?", (r["host_id"],))
        async with await self.ssh_connect(host) as c:
            return (await c.run(SCRIPT.replace("PORT", str(int(r["port"]))), log=False, timeout=ASK_S)).stdout

    async def ssh_connect(self, host: dict):
        """A connection of its own: the shared manager belongs to the event loop, and its places to the jobs."""
        return await SSHManager(self.db, self.secrets, 1, self.connect_timeout).connect(host)

    # ---- what is known ---------------------------------------------------------------------------------
    def _row(self, address: str, port: int) -> dict | None:
        r = self.db.one("SELECT h.id AS host_id, h.name, h.address, c.fingerprint, c.error, c.error_at, c.checked_at, "
                        f"{_KNOWN.format('h.id', '?')} AS known FROM hosts h "
                        "LEFT JOIN server_certs c ON c.host_id=h.id AND c.port=? WHERE h.address=?", (int(port), int(port), int(port), address))
        return r and {**r, "port": int(port)}

    @contextlib.contextmanager
    def _written(self, r):
        """What was found out holds also when it cannot be stored (full disk): the next connection asks again."""
        try:
            yield
        except sqlite3.Error as e:
            log.error("certificate of %s:%s not stored: %s", r["address"], r["port"], e)

    def _store(self, r: dict, was: dict, fp: str):
        now, old = time.time(), was["fingerprint"]
        with self._written(r):
            self._keep(r, fp, old, now)

    def _put_row(self, r: dict, columns: str, values: tuple, update: str) -> bool:
        """Not for a service that was forgotten while the question was under way: what is stored about it must not come back."""
        return bool(self.db.execute(f"INSERT INTO server_certs(host_id, port, {columns}) SELECT ?,?,{','.join('?' * len(values))} "
                                    f"WHERE EXISTS (SELECT 1 FROM hosts WHERE id=?) AND (? OR {_KNOWN.format('?', '?')}) ON CONFLICT(host_id, port) DO UPDATE SET {update}",
                                    (r["host_id"], r["port"], *values, r["host_id"], not r["known"], *(r["host_id"], r["port"]) * 2)).rowcount)

    def _keep(self, r: dict, fp: str, old: str | None, now: float):
        there = self._put_row(r, "fingerprint, checked_at, changed_at", (fp, now, now),
                        "previous=CASE WHEN fingerprint IS NOT excluded.fingerprint THEN fingerprint ELSE previous END, "
                        "changed_at=CASE WHEN fingerprint IS NOT excluded.fingerprint THEN excluded.changed_at ELSE changed_at END, "
                        "error=CASE WHEN COALESCE(fingerprint, '')='' OR excluded.fingerprint='' THEN NULL ELSE error END, fingerprint=excluded.fingerprint, checked_at=excluded.checked_at")
        if fp == old or not there:
            return
        where = f"{r['name']}:{r['port']}"
        self.db.audit("system", "db-cert.pinned" if old is None else "db-cert.changed", where, {"before": old, "now": fp or "TLS 없음", "by": "ssh"})
        if fp == NO_TLS:
            self._event(r, "warn", "DB 접속에 TLS가 없음", ("전에는 있었습니다. " if old else "") + "서버가 SSH로 확인해 준 사실입니다. " + NO_TLS_TEXT + (PROXY_TLS if self._proxy(r) else DB_TLS))
        elif old is not None:
            self._event(r, "info", "DB 접속 인증서가 바뀜", f"SSH로 서버에서 확인하고 새 인증서를 고정했습니다. 이전 {old or 'TLS 없음'} → 지금 {fp}. {'' if self._proxy(r) else RESTART + ' '}"
                                                      "그 시각에 다시 시작했거나 인증서를 바꾼 적이 없다면 서버에서 누가 바꿨는지 확인하세요.")

    def _refuse(self, r: dict, why: str) -> Untrusted:
        with self._written(r):
            was = self._row(r["address"], r["port"]) or r
            if self._put_row(r, "error, error_at", (why, time.time()), "error=excluded.error, error_at=excluded.error_at") and was["fingerprint"] and not was["error"]:
                self.db.audit("system", "db-cert.refused", f"{r['name']}:{r['port']}", why)
                self._event(r, "bad", "DB 접속을 막음: 인증서를 확인하지 못함", why)
        return Untrusted(why)

    def _cleared(self, r: dict):
        with self._written(r):
            if self.db.execute("UPDATE server_certs SET error=NULL, error_at=NULL WHERE host_id=? AND port=? AND error IS NOT NULL", (r["host_id"], r["port"])).rowcount:
                self._event(r, "good", "DB 접속 인증서를 다시 확인함", "서버가 SSH로 확인해 준 인증서와 같아 다시 접속합니다.")

    def _event(self, r, severity, title, detail):
        self.db.insert("INSERT INTO events(ts, source, severity, scope, title, detail) VALUES (?,?,?,?,?,?)",
                       (time.time(), "db-cert", severity, f"host:{r['host_id']}", f"{r['name']}:{r['port']} {title}", detail))

    @staticmethod
    def _stranger(seen: str | None, pin: str) -> str:
        return ((f"접속한 곳이 보인 인증서({seen})가" if seen else "접속한 곳은 TLS가 없다고 답하는데,") + f" 서버에서 SSH로 읽은 인증서({pin or 'TLS 없음'})와 다릅니다. "
                "다른 서버나 중간에 낀 장비가 대신 답하고 있을 수 있어 계정과 비밀번호를 보내지 않았습니다. 할 일: 주소와 포트가 맞는지, 그 사이에 프록시나 NAT, 모르는 장비가 있는지 확인하세요")


KEPT_TEXT = ("접속에 쓰는 계정의 비밀번호는 그대로 보내지 않습니다. SQL 콘솔에서는 비밀번호를 뜻하는 말이나 로그인 주소가 있는 문장을 보내지 않습니다. "
             "그런 말 없이 적은 비밀번호는 알아보지 못하니, 이 서버에는 콘솔로 비밀번호를 적어 보내지 마세요. ")
NO_TLS_TEXT = "이 서버는 TLS를 쓰지 않아 접속한 곳이 이 서버인지 확인할 수 없고, 오가는 SQL과 결과를 중간에서 보거나 바꿀 수 있습니다. " + KEPT_TEXT
DB_TLS = "할 일: MariaDB 설정에서 skip_ssl을 지우거나(11.4 이상) ssl_cert와 ssl_key를 지정하고 다시 시작하세요. DBOC가 스스로 다시 확인합니다."
PROXY_TLS = "할 일: ProxySQL에서 mysql-have_ssl을 true로 바꾸세요(관리 포트에도 적용됨). DBOC가 스스로 다시 확인합니다."
_AGAIN = "마지막 확인에서 1분쯤 지난 뒤, DBOC가 이 포트에 접속할 때 다시 확인합니다"
LEVEL = {"ok": "good", "no-tls": "warn", "unread": "warn", "refused": "bad"}


# is a service registered at this host and port? Two places for each of the two
_KNOWN = "(EXISTS (SELECT 1 FROM services s WHERE s.host_id={0} AND s.port={1}) OR EXISTS (SELECT 1 FROM proxy_instances i WHERE i.host_id={0} AND {1} IN (i.port, i.admin_port)))"


def is_proxy(db: Database, host_id: int, port: int) -> bool:
    return bool(db.one("SELECT 1 AS x FROM proxy_instances WHERE host_id=? AND ? IN (port, admin_port)", (host_id, port)))


def view(db: Database, host_id: int) -> list[dict]:
    """What the screen says about the certificates of one server. Only for what is registered there: a question that was under way can be answered after
    the service is gone, and an import that failed leaves an answer too."""
    out = []
    for c in db.all("SELECT * FROM server_certs WHERE host_id=? ORDER BY port", (host_id,)):
        proxy = is_proxy(db, host_id, c["port"])
        if not proxy and not db.one("SELECT 1 AS x FROM services WHERE host_id=? AND port=?", (host_id, c["port"])):
            continue
        state = "unread" if c["fingerprint"] is None or not c["fingerprint"] and c["error"] else "no-tls" if not c["fingerprint"] else "refused" if c["error"] else "ok"
        text = {"ok": "SSH로 확인한 인증서와 같을 때만 접속합니다.", "no-tls": NO_TLS_TEXT + (PROXY_TLS if proxy else DB_TLS), "refused": c["error"],
                "unread": "접속한 곳이 이 서버인지 모르는 채로 접속합니다. " + KEPT_TEXT + (c["error"] or _AGAIN)}[state]
        if proxy and state in ("unread", "refused") and db.one("SELECT 1 AS x FROM proxy_instances WHERE host_id=? AND port=?", (host_id, c["port"])):
            text += ". 앱이 쓰는 이 포트에는 '라우팅 점검'을 실행할 때 접속합니다"
        out.append({"port": c["port"], "state": state, "level": LEVEL[state], "text": text,
                    **{k: c[k] for k in ("fingerprint", "previous", "checked_at", "changed_at", "error_at")}})
    return out
