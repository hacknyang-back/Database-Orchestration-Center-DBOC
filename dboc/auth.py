"""Users, password hashing (scrypt), server-side sessions, and role checks."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time

from .db import Database

ROLES = ("admin", "operator", "instructor", "student")
# Roles allowed to create/approve change jobs. Instructors get lab powers in later phases.
CHANGE_ROLES = {"admin", "operator"}

_SCRYPT = dict(n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, salt_b64, dk_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_b64), **_SCRYPT)
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except Exception:
        return False


def validate_new_password(password: str) -> str | None:
    if len(password) < 10:
        return "비밀번호는 10자 이상이어야 합니다."
    return None


class AuthService:
    def __init__(self, db: Database, session_hours: int):
        self.db = db
        self.session_seconds = session_hours * 3600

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

    def login(self, username: str, password: str) -> str | None:
        user = self.db.one("SELECT * FROM users WHERE username=? AND disabled=0", (username,))
        if not user or not verify_password(password, user["pw_hash"]):
            # Spend comparable time for unknown users to avoid user enumeration by timing.
            if not user:
                verify_password(password, hash_password("x" * 12))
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
