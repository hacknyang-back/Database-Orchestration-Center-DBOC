"""Controller self-backup / restore-verify (design §9 principle 12). Never prints secrets.

  backup  <dest_dir>            online-consistent SQLite copy + TLS + manifest (sha256), 0700/0600.
                                The master key is copied separately to the key directory's backup/ subdirectory.
  verify  <backup_dir>          restore the copy into a scratch file, integrity_check, row counts, decrypt every secret.
  restore <backup_dir>          (server must be stopped) replace var/dboc.sqlite3 + var/tls from the backup.
                                The current files are moved aside to var/pre-restore-<ts>/ (never deleted).
"""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from dboc.config import settings  # noqa: E402

KEY = settings.master_key_path
KEY_BACKUP_DIR = KEY.parent / "backup"


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def backup(dest: Path) -> None:
    os.umask(0o077)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = dest / f"dboc-controller-{stamp}"
    out.mkdir(parents=True)
    src = sqlite3.connect(settings.db_path)
    dst = sqlite3.connect(out / "dboc.sqlite3")
    src.backup(dst)  # consistent while the server runs (WAL)
    dst.close(); src.close()
    shutil.copytree(settings.data_dir / "tls", out / "tls")
    KEY_BACKUP_DIR.mkdir(mode=0o700, exist_ok=True)
    key_copy = KEY_BACKUP_DIR / f"master.key.{stamp}"
    shutil.copy2(KEY, key_copy); os.chmod(key_copy, 0o600)
    commit = subprocess.run(["git", "-C", str(ROOT), "describe", "--always", "--tags", "--dirty"], capture_output=True, text=True).stdout.strip()
    if not commit and (ROOT / "VERSION").is_file():
        commit = (ROOT / "VERSION").read_text().strip()
    files = {str(p.relative_to(out)): sha256(p) for p in sorted(out.rglob("*")) if p.is_file()}
    manifest = {"created": stamp, "source_commit": commit, "files": files,
                "master_key_copy": str(key_copy), "master_key_sha256": sha256(KEY),
                "note": "Secrets in dboc.sqlite3 are encrypted; they decrypt only with the matching master key."}
    (out / "MANIFEST.json").write_text(json.dumps(manifest, indent=1))
    print(f"backup: {out}\nfiles: {len(files)}  source: {commit}\nmaster key copy: {key_copy} (separate location)")


def verify(bdir: Path) -> bool:
    m = json.loads((bdir / "MANIFEST.json").read_text())
    ok = all(sha256(bdir / f) == h for f, h in m["files"].items())
    print("checksums:", "ok" if ok else "MISMATCH")
    key = Path(m["master_key_copy"])
    key_ok = sha256(key) == m["master_key_sha256"]
    print("master key copy matches manifest:", key_ok)
    if not ok or not key_ok:
        return False
    with tempfile.TemporaryDirectory() as td:
        scratch = Path(td) / "restore.sqlite3"
        shutil.copy2(bdir / "dboc.sqlite3", scratch)
        c = sqlite3.connect(scratch)
        integ = c.execute("PRAGMA integrity_check").fetchone()[0]
        counts = {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("hosts", "clusters", "services", "jobs", "audit_log", "secrets", "users")}
        c.close()
        from dboc.db import Database
        from dboc.secrets import SecretStore
        db = Database(scratch)
        ss = SecretStore(db, key)
        refs = [r["ref"] for r in db.all("SELECT ref FROM secrets")]
        dec = sum(1 for r in refs if ss.get(r))
    print("integrity:", integ, "| rows:", counts, f"| secrets decrypted: {dec}/{len(refs)}")
    return ok and integ == "ok" and dec == len(refs)


def restore(bdir: Path) -> None:
    if subprocess.run(["pgrep", "-f", "[p]ython[^ ]* .*dboc[.]main"], capture_output=True).returncode == 0:
        sys.exit("DBOC server is running — stop it first")
    settings.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not verify(bdir):
        sys.exit("backup failed verification — not restoring")
    manifest = json.loads((bdir / "MANIFEST.json").read_text())
    if not KEY.is_file() or sha256(KEY) != manifest["master_key_sha256"]:
        sys.exit("Install the matching master key before restoring Controller data")
    aside = settings.data_dir / f"pre-restore-{time.strftime('%Y%m%d-%H%M%S')}"
    aside.mkdir(mode=0o700)
    for name in ("dboc.sqlite3", "dboc.sqlite3-wal", "dboc.sqlite3-shm", "tls"):
        p = settings.data_dir / name
        if p.exists():
            shutil.move(str(p), aside / name)
    shutil.copy2(bdir / "dboc.sqlite3", settings.db_path); os.chmod(settings.db_path, 0o600)
    shutil.copytree(bdir / "tls", settings.data_dir / "tls")
    print(f"restored from {bdir}; previous files kept in {aside}. Master key must equal the backup's copy.")


if __name__ == "__main__":
    cmd, arg = sys.argv[1], Path(sys.argv[2]).expanduser()
    if cmd == "backup":
        backup(arg)
    elif cmd == "verify":
        sys.exit(0 if verify(arg) else 1)
    elif cmd == "restore":
        restore(arg)
    else:
        sys.exit(__doc__)
