"""Inventory: hosts, their lifecycle state, and SSH credentials.

Host states (design §7.1):
  registered → checking → ready → configuring → operational
                     (maintenance | warning | failed | unreachable | fenced)
Every transition records a reason and time in host_events.
"""
from __future__ import annotations

import time
import uuid

import asyncssh

from .db import Database

HOST_STATES = ("registered", "checking", "ready", "blocked", "configuring", "operational",
               "maintenance", "warning", "failed", "unreachable", "fenced")

STATE_LABELS = {
    "registered": "등록됨", "checking": "점검 중", "ready": "준비됨", "blocked": "점검 차단",
    "configuring": "구성 중", "operational": "운영", "maintenance": "유지보수", "warning": "주의",
    "failed": "장애", "unreachable": "미연결", "fenced": "격리됨",
}


def set_host_state(db: Database, host_id: int, state: str, reason: str) -> None:
    assert state in HOST_STATES, state
    row = db.one("SELECT state, state_reason FROM hosts WHERE id=?", (host_id,))
    if not row or (row["state"] == state and row["state_reason"] == reason):
        return
    now = time.time()
    db.execute("UPDATE hosts SET state=?, state_reason=?, state_changed_at=? WHERE id=?", (state, reason, now, host_id))
    db.insert("INSERT INTO host_events(host_id, ts, from_state, to_state, reason) VALUES (?,?,?,?,?)",
              (host_id, now, row["state"], state, reason))


def public_host(h: dict) -> dict:
    """Host as exposed by the API (no secrets are stored on hosts, but keep the shape explicit)."""
    from .db import jloads
    out = {k: h[k] for k in ("id", "name", "address", "ssh_port", "ssh_user", "credential_id", "site", "lab_safe",
                             "hostkey_type", "hostkey_fingerprint", "hostkey_trusted_at", "state", "state_reason",
                             "state_changed_at", "preflight_at", "created_at")}
    out["state_label"] = STATE_LABELS.get(h["state"], h["state"])
    out["facts"] = jloads(h.get("facts_json"), {})
    out["preflight"] = jloads(h.get("preflight_json"))
    return out


# ---- SSH credentials -------------------------------------------------------

def _describe_key(key: asyncssh.SSHKey) -> tuple[str, str, str]:
    pub = key.export_public_key("openssh").decode().strip()
    return key.get_algorithm(), pub, key.get_fingerprint("sha256")


def generate_credential(db: Database, secrets, name: str) -> int:
    key = asyncssh.generate_private_key("ssh-ed25519", comment=f"dboc-{name}")
    return _store_credential(db, secrets, name, key, "generated")


def import_credential(db: Database, secrets, name: str, private_key_text: str, passphrase: str | None = None) -> int:
    try:
        key = asyncssh.import_private_key(private_key_text.strip() + "\n", passphrase or None)
    except (asyncssh.KeyImportError, ValueError) as e:
        raise ValueError(f"개인키를 읽을 수 없습니다: {e}") from e
    # Store unencrypted-at-rest by passphrase, but encrypted by the master key.
    return _store_credential(db, secrets, name, key, "imported")


def _store_credential(db: Database, secrets, name: str, key: asyncssh.SSHKey, origin: str) -> int:
    algo, pub, fp = _describe_key(key)
    if db.one("SELECT 1 FROM ssh_credentials WHERE name=?", (name,)):
        raise ValueError(f"같은 이름의 SSH 자격 증명이 이미 있습니다: {name}")
    ref = f"sshkey:{uuid.uuid4()}"
    secrets.put(ref, "ssh_private_key", key.export_private_key("openssh").decode())
    try:
        return db.insert("INSERT INTO ssh_credentials(name, key_type, public_key, fingerprint, secret_ref, origin, created_at) "
                         "VALUES (?,?,?,?,?,?,?)", (name, algo, pub, fp, ref, origin, time.time()))
    except Exception:
        secrets.delete(ref)     # never leave an encrypted private key that no credential points to
        raise
