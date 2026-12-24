"""Users, password hashing (scrypt), server-side sessions, and role checks."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from collections import OrderedDict, deque

from .db import Database

ROLES = ("admin", "operator", "instructor", "student")
# Roles allowed to create/approve change jobs. Instructors get lab powers in later phases.
CHANGE_ROLES = {"admin", "operator"}
NO_ACCOUNT = "(없는 계정)"       # in the audit log in place of a name that belongs to nobody; no account can be called this (see NewUser)

_SCRYPT = dict(n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    with _HASH_SLOTS:
        dk = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, salt_b64, dk_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        with _HASH_SLOTS:
            dk = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_b64), **_SCRYPT)
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except Exception:
        return False


# At most this many scrypt computations at once (each needs 32 MiB): login floods cannot exhaust memory or CPU.
_HASH_SLOTS = threading.BoundedSemaphore(4)


def validate_new_password(password: str) -> str | None:
    if len(password) < 10:
        return "비밀번호는 10자 이상이어야 합니다."
    return None


class LoginThrottle:
    """Sign-in attempts, counted per client address and per (address, user name) in a sliding window. Past the limit,
    sign-in from that client (for that name) is refused with 429 before any password is checked, so a guessing run
    gets no answer and costs no hashing. In memory: a restart forgets the counts (single-process Controller).

    begin() checks and reserves in one step under the lock: an attempt counts as a failure from the moment it is let
    through, so concurrent requests cannot all pass the check before any of them is recorded. A success hands the
    reservation back. Lookups never create entries, and the table is capped (oldest entries go first)."""
    MAX_KEYS = 10000

    def __init__(self, per_client: int = 20, per_account: int = 5, window_s: float = 600.0):
        self.per_client, self.per_account, self.window = per_client, per_account, window_s
        self._fail: OrderedDict[tuple, deque] = OrderedDict()
        self._lock = threading.Lock()

    def _keys(self, client: str, username: str):
        return ((("c", client), self.per_client), (("a", client, username.lower()), self.per_account))

    def _recent(self, key: tuple, now: float) -> int:
        q = self._fail.get(key)
        if q is None:
            return 0
        while q and q[0] <= now - self.window:
            q.popleft()
        if not q:
            del self._fail[key]
        return len(q)

    def _wait(self, client: str, username: str, now: float) -> int:
        for key, limit in self._keys(client, username):          # client limit first: a name spray stops there
            n = self._recent(key, now)
            if n >= limit:
                q = self._fail[key]
                return max(1, int(q[n - limit] + self.window - now) + 1)
        return 0

    def retry_after(self, client: str, username: str) -> int:
        """Seconds until this client may try this name again (0 = allowed now). Read-only."""
        with self._lock:
            return self._wait(client, username, time.time())

    def begin(self, client: str, username: str) -> int:
        """Let one attempt through and count it, or return the seconds to wait (nothing recorded)."""
        now = time.time()
        with self._lock:
            wait = self._wait(client, username, now)
            if wait:
                return wait
            for key, _ in self._keys(client, username):
                self._fail.setdefault(key, deque()).append(now)
                self._fail.move_to_end(key)
            while len(self._fail) > self.MAX_KEYS:
                self._fail.popitem(last=False)
            return 0

    def succeeded(self, client: str, username: str) -> None:
        """The attempt let through by begin() was a valid sign-in: take back its reservation, clear the name's count."""
        with self._lock:
            self._fail.pop(("a", client, username.lower()), None)
            q = self._fail.get(("c", client))
            if q:
                q.pop()
                if not q:
                    del self._fail[("c", client)]


class AuthService:
    def __init__(self, db: Database, session_hours: int):
        self.db = db
        self.session_seconds = session_hours * 3600
        self.throttle = LoginThrottle()
        self._decoy: str | None = None

    def _decoy_hash(self) -> str:
        """A fixed hash to check unknown or disabled names against: the same single scrypt as a real account,
        so response time does not reveal which user names exist."""
        if self._decoy is None:
            self._decoy = hash_password(secrets.token_urlsafe(16))
        return self._decoy

    def has_users(self) -> bool:
        return self.db.one("SELECT 1 AS x FROM users LIMIT 1") is not None

    def create_user(self, username: str, password: str, role: str) -> int:
        if role not in ROLES:
            raise ValueError("unknown role")
        return self.db.insert("INSERT INTO users(username, pw_hash, role, created_at) VALUES (?,?,?,?)",
                              (username, hash_password(password), role, time.time()))

    def create_first_admin(self, username: str, password: str) -> int:
        """One-time setup: refuses once any user exists (atomic check-and-insert)."""
        with self.db.transaction() as db:
            if db.one("SELECT 1 AS x FROM users LIMIT 1"):
                raise PermissionError("setup already completed")
            return db.insert("INSERT INTO users(username, pw_hash, role, created_at) VALUES (?,?,?,?)",
                             (username, hash_password(password), "admin", time.time()))

    def is_account(self, username: str) -> bool:
        """Has this name ever been given to an account, a disabled one included? Accounts are never deleted."""
        return self.db.one("SELECT 1 AS x FROM users WHERE username=?", (username,)) is not None

    def login(self, username: str, password: str) -> str | None:
        user = self.db.one("SELECT * FROM users WHERE username=? AND disabled=0", (username,))
        # unknown or disabled names are checked against a decoy hash: one scrypt either way (no timing oracle)
        if not verify_password(password, user["pw_hash"] if user else self._decoy_hash()) or not user:
            return None
        token = secrets.token_urlsafe(32)
        now = time.time()
        self.db.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
        self.db.insert("INSERT INTO sessions(token_hash, user_id, created_at, expires_at) VALUES (?,?,?,?)",
                       (_th(token), user["id"], now, now + self.session_seconds))
        return token

    def session_user(self, token: str | None) -> dict | None:
        if not token:
            return None
        row = self.db.one(
            "SELECT u.id, u.username, u.role FROM sessions s JOIN users u ON u.id=s.user_id "
            "WHERE s.token_hash=? AND s.expires_at>? AND u.disabled=0", (_th(token), time.time()))
        return row

    def logout(self, token: str) -> None:
        self.db.execute("DELETE FROM sessions WHERE token_hash=?", (_th(token),))


def _th(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
