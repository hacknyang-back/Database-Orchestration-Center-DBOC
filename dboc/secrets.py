"""Encrypted secret store.

Ciphertext lives in the metadata DB; the Fernet master key lives in a separate file (0600)
outside the data directory, so a copy of the metadata DB alone does not reveal secrets.
Secrets never go to the frontend, job logs or the audit log.
"""
from __future__ import annotations

import os
import secrets as _pysecrets
import string
import time
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .db import Database


class SecretStoreError(Exception):
    pass


def _load_or_create_key(path: Path) -> bytes:
    if path.exists():
        mode = path.stat().st_mode & 0o777
        if mode & 0o077:
            raise SecretStoreError(f"master key {path} has unsafe permissions {oct(mode)}; expected 0600")
        return path.read_bytes().strip()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = Fernet.generate_key()
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return key


class SecretStore:
    def __init__(self, db: Database, key_path: Path):
        self.db = db
        self._fernet = Fernet(_load_or_create_key(key_path))

    def put(self, ref: str, kind: str, value: str) -> str:
        ct = self._fernet.encrypt(value.encode())
        self.db.execute(
            "INSERT INTO secrets(kind, ref, ciphertext, created_at) VALUES (?,?,?,?) "
            "ON CONFLICT(ref) DO UPDATE SET ciphertext=excluded.ciphertext, kind=excluded.kind",
            (kind, ref, ct, time.time()))
        return ref

    def get(self, ref: str) -> str:
        row = self.db.one("SELECT ciphertext FROM secrets WHERE ref=?", (ref,))
        if not row:
            raise SecretStoreError(f"secret {ref!r} not found")
        try:
            return self._fernet.decrypt(row["ciphertext"]).decode()
        except InvalidToken as e:
            raise SecretStoreError(f"secret {ref!r} cannot be decrypted with the current master key") from e

    def exists(self, ref: str) -> bool:
        return self.db.one("SELECT 1 AS x FROM secrets WHERE ref=?", (ref,)) is not None

    def delete(self, ref: str) -> None:
        self.db.execute("DELETE FROM secrets WHERE ref=?", (ref,))


_PW_ALPHABET = string.ascii_letters + string.digits + "-_.~^"


def generate_password(length: int = 32) -> str:
    """Generated DB passwords avoid quote/backslash characters so they are safe inside SQL literals
    and option files without extra escaping (they are still escaped defensively)."""
    return "".join(_pysecrets.choice(_PW_ALPHABET) for _ in range(length))
