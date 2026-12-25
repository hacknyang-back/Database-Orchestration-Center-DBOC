"""Agentless SSH executor.

Rules (design §9 principles 7/8, §12.1):
- Host keys are pinned. The first fingerprint must be confirmed by a human (TOFU); after that
  a different key blocks the connection. Host-key checking is never disabled for real commands.
- Remote commands are assembled from fixed templates with shlex-quoted parameters (`q()`).
- Secrets go over stdin, never on the remote argv (visible in the process list).
"""
from __future__ import annotations

import asyncio
import shlex
import time
from dataclasses import dataclass

import asyncssh

from .db import Database
from .secrets import SecretStore


class SSHError(Exception):
    """Connection/authentication level failure (not a non-zero exit status)."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind  # unreachable | timeout | hostkey_mismatch | hostkey_untrusted | auth | sudo | other


@dataclass
class CommandResult:
    command: str
    exit_status: int
    stdout: str
    stderr: str
    duration: float

    @property
    def ok(self) -> bool:
        return self.exit_status == 0


PREFERRED_HOSTKEY_ALGS = ["ssh-ed25519", "ecdsa-sha2-nistp256", "rsa-sha2-512", "rsa-sha2-256"]


def q(value) -> str:
    """Quote one parameter for a POSIX shell."""
    return shlex.quote(str(value))


def fingerprint(key: asyncssh.SSHKey) -> str:
    return key.get_fingerprint("sha256")


async def scan_host_key(address: str, port: int, timeout: float = 10.0) -> dict:
    """Fetch the server host key WITHOUT authenticating, so a human can confirm it."""
    try:
        key = await asyncio.wait_for(asyncssh.get_server_host_key(
            address, port, server_host_key_algs=PREFERRED_HOSTKEY_ALGS), timeout)
    except asyncio.TimeoutError as e:
        raise SSHError("timeout", f"{address}:{port} 호스트 키 조회 시간 초과") from e
    except OSError as e:
        raise SSHError("unreachable", f"{address}:{port} 연결 불가: {e}") from e
    if key is None:
        raise SSHError("other", "서버가 호스트 키를 제공하지 않았습니다")
    return {
        "type": key.get_algorithm(),
        "fingerprint": fingerprint(key),
        "public": key.export_public_key("openssh").decode().strip(),
    }


def known_hosts_match(address: str, port: int, public: str, path: str) -> bool | None:
    """Cross-check a scanned key against an OpenSSH known_hosts file (informational only)."""
    try:
        kh = asyncssh.read_known_hosts(path)
    except (OSError, ValueError):
        return None
    trusted, *_ = kh.match(address, address, port)
    if not trusted:
        return None
    pub = asyncssh.import_public_key(public)
    return any(k.public_data == pub.public_data for k in trusted)


class SSHConnection:
    def __init__(self, conn: asyncssh.SSHClientConnection, host: dict, sem: asyncio.Semaphore, log=None):
        self._conn = conn
        self.host = host
        self._sem = sem
        self._log = log  # optional callable(level, message)

    async def run(self, command: str, *, sudo: bool = False, input: str | bytes | None = None,
                  timeout: float = 120.0, log: bool = True, log_input: bool = False) -> CommandResult:
        # Output is parsed, so force the C locale (nodes may run e.g. ko_KR). With sudo, the WHOLE
        # command string runs under one root shell so compound commands (a && b) are all privileged.
        full = ("sudo -n " if sudo else "") + command
        wire = (f"sudo -n env LC_ALL=C sh -c {q(command)}" if sudo else f"export LC_ALL=C; {command}")
        if log and self._log:
            self._log("cmd", f"$ {full}" + ("  (stdin 전달)" if input is not None and not log_input else ""))
        t0 = time.monotonic()
        data = input.encode() if isinstance(input, str) else input
        try:
            res = await asyncio.wait_for(self._conn.run(wire, input=data, check=False, encoding=None), timeout)
        except asyncio.TimeoutError as e:
            raise SSHError("timeout", f"명령 시간 초과({timeout:.0f}s): {full}") from e
        except asyncssh.Error as e:
            raise SSHError("other", f"SSH 채널 오류: {e}") from e
        out = (res.stdout or b"").decode("utf-8", "replace")
        err = (res.stderr or b"").decode("utf-8", "replace")
        status = res.exit_status if res.exit_status is not None else -1
        r = CommandResult(full, status, out, err, time.monotonic() - t0)
        if log and self._log:
            if out.strip():
                self._log("out", _clip(out))
            if err.strip():
                self._log("err", _clip(err))
            self._log("info" if r.ok else "warn", f"→ exit={status} ({r.duration:.1f}s)")
        if sudo and status == 1 and "a password is required" in err:
            raise SSHError("sudo", "sudo가 비밀번호를 요구합니다 (비대화형 sudo 불가)")
        return r

    async def write_file(self, path: str, content: str | bytes, mode: str = "0644",
                         owner: str = "root:root", secret: bool = False) -> CommandResult:
        """Atomic write via stdin (content never appears on argv), on the disk before it returns: a role must survive a power loss. Content is logged unless secret.
        Raises when it was not written (disk full, read-only file system): the file is unchanged then."""
        if self._log:
            if secret or isinstance(content, bytes):
                self._log("info", f"파일 기록: {path} (mode {mode}, 내용 {'비공개' if secret else 'binary'})")
            else:
                self._log("info", f"파일 기록: {path} (mode {mode})\n{_clip(content)}")
        script = ('set -e; umask 077; t="$1.dboc-tmp.$$"; cat > "$t"; chown "$2" "$t"; chmod "$3" "$t"; '
                  'sync "$t"; mv -f "$t" "$1"; sync "$(dirname "$1")"')
        cmd = f"sh -c {q(script)} sh {q(path)} {q(owner)} {q(mode)}"
        r = await self.run(cmd, sudo=True, input=content, log=False)
        if not r.ok:
            raise SSHError("other", f"{path}를 기록하지 못했습니다: {r.stderr.strip()[:300] or f'exit {r.exit_status}'}")
        return r

    def _wire(self, command: str, sudo: bool) -> str:
        return f"sudo -n env LC_ALL=C sh -c {q(command)}" if sudo else f"export LC_ALL=C; {command}"

    async def download(self, command: str, local_path, *, sudo: bool = False, timeout: float = 3600.0) -> dict:
        """Run `command` and stream its stdout (bytes) into local_path (0600). Never held in memory whole.
        Returns {size, sha256, exit, stderr}. The caller decides what a non-zero exit means."""
        import hashlib, os
        if self._log:
            self._log("cmd", f"$ {'sudo -n ' if sudo else ''}{command}  (stdout → Controller {local_path})")
        h, size, t0 = hashlib.sha256(), 0, time.monotonic()

        async def _go():
            nonlocal size
            proc = await self._conn.create_process(self._wire(command, sudo), encoding=None)
            fd = os.open(str(local_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                while True:
                    chunk = await proc.stdout.read(1 << 20)
                    if not chunk:
                        break
                    os.write(fd, chunk); h.update(chunk); size += len(chunk)
            finally:
                os.close(fd)
            err = (await proc.stderr.read()).decode("utf-8", "replace")
            await proc.wait()
            return proc.exit_status, err
        try:
            status, err = await asyncio.wait_for(_go(), timeout)
        except asyncio.TimeoutError as e:
            raise SSHError("timeout", f"전송 시간 초과({timeout:.0f}s): {command}") from e
        except asyncssh.Error as e:
            raise SSHError("other", f"SSH 채널 오류: {e}") from e
        if self._log:
            self._log("info" if status == 0 else "warn", f"→ exit={status}, {size} bytes, sha256 {h.hexdigest()[:16]}… ({time.monotonic() - t0:.1f}s)")
            if err.strip():
                self._log("err", _clip(err, 2000))
        return {"size": size, "sha256": h.hexdigest(), "exit": status, "stderr": err}

    async def upload(self, command: str, local_path, *, sudo: bool = False, timeout: float = 3600.0,
                     prefix: bytes = b"") -> CommandResult:
        """Stream local_path (optionally after `prefix`) into the stdin of `command`."""
        if self._log:
            self._log("cmd", f"$ {'sudo -n ' if sudo else ''}{command}  (stdin ← Controller {local_path})")
        t0 = time.monotonic()

        async def _go():
            proc = await self._conn.create_process(self._wire(command, sudo), encoding=None)
            whole = True
            try:
                if prefix:
                    proc.stdin.write(prefix)
                with open(local_path, "rb") as f:
                    while True:
                        chunk = f.read(1 << 20)
                        if not chunk:
                            break
                        proc.stdin.write(chunk)
                        await proc.stdin.drain()
                proc.stdin.write_eof()
            except (BrokenPipeError, ConnectionResetError):     # the command stopped reading: why, it says on stderr
                whole = False
            out = (await proc.stdout.read()).decode("utf-8", "replace")
            err = (await proc.stderr.read()).decode("utf-8", "replace")
            await proc.wait()
            if not whole and proc.exit_status in (0, None):
                raise SSHError("other", f"명령이 파일을 끝까지 읽지 않고 끝났거나 연결이 끊겼습니다. {err.strip()[-300:]}".strip())
            return proc.exit_status, out, err
        try:
            status, out, err = await asyncio.wait_for(_go(), timeout)
        except asyncio.TimeoutError as e:
            raise SSHError("timeout", f"전송 시간 초과({timeout:.0f}s): {command}") from e
        except asyncssh.Error as e:
            raise SSHError("other", f"SSH 채널 오류: {e}") from e
        r = CommandResult(command, status if status is not None else -1, out, err, time.monotonic() - t0)
        if self._log:
            if out.strip():
                self._log("out", _clip(out, 4000))
            if err.strip():
                self._log("err", _clip(err, 4000))
            self._log("info" if r.ok else "warn", f"→ exit={r.exit_status} ({r.duration:.1f}s)")
        return r

    async def close(self) -> None:
        self._conn.close()
        try:
            await asyncio.wait_for(self._conn.wait_closed(), 5)
        except asyncio.TimeoutError:
            pass
        self._sem.release()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()


def _clip(s: str, limit: int = 8000) -> str:
    s = s.rstrip()
    return s if len(s) <= limit else s[:limit] + f"\n… ({len(s) - limit} bytes 생략)"


class SSHManager:
    def __init__(self, db: Database, secrets: SecretStore, max_concurrency: int, connect_timeout: float):
        self.db = db
        self.secrets = secrets
        self._sem = asyncio.Semaphore(max_concurrency)
        self.connect_timeout = connect_timeout

    def _client_key(self, credential_id: int) -> asyncssh.SSHKey:
        cred = self.db.one("SELECT * FROM ssh_credentials WHERE id=?", (credential_id,))
        if not cred:
            raise SSHError("auth", "SSH 자격 증명이 지정되지 않았습니다")
        return asyncssh.import_private_key(self.secrets.get(cred["secret_ref"]))

    async def connect(self, host: dict, log=None) -> SSHConnection:
        if not host.get("hostkey_public"):
            raise SSHError("hostkey_untrusted", "호스트 키 지문이 아직 확인(신뢰)되지 않았습니다. 지문 확인 후 연결할 수 있습니다.")
        if not host.get("credential_id"):
            raise SSHError("auth", "SSH 자격 증명이 지정되지 않았습니다")
        pinned = asyncssh.import_public_key(host["hostkey_public"])
        key = self._client_key(host["credential_id"])
        await self._sem.acquire()
        try:
            conn = await asyncio.wait_for(asyncssh.connect(
                host["address"], port=host["ssh_port"], username=host["ssh_user"],
                client_keys=[key], known_hosts=([pinned], [], []),
                password_auth=False, kbdint_auth=False, agent_path=None, config=None,
                connect_timeout=self.connect_timeout, keepalive_interval=30,
            ), self.connect_timeout + 5)
        except asyncssh.HostKeyNotVerifiable as e:
            self._sem.release()
            raise SSHError("hostkey_mismatch",
                           f"호스트 키가 신뢰된 지문({host['hostkey_fingerprint']})과 다릅니다. 연결을 차단했습니다: {e}") from e
        except asyncssh.PermissionDenied as e:
            self._sem.release()
            raise SSHError("auth", f"SSH 인증 실패 ({host['ssh_user']}@{host['address']}): {e}") from e
        except (asyncio.TimeoutError, TimeoutError) as e:
            self._sem.release()
            raise SSHError("timeout", f"{host['address']}:{host['ssh_port']} SSH 연결 시간 초과") from e
        except OSError as e:
            self._sem.release()
            raise SSHError("unreachable", f"{host['address']}:{host['ssh_port']} 연결 불가: {e}") from e
        except asyncssh.Error as e:
            self._sem.release()
            raise SSHError("other", f"SSH 오류: {e}") from e
        except BaseException:
            self._sem.release()
            raise
        return SSHConnection(conn, host, self._sem, log)
