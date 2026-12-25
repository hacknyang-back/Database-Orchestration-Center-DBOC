"""Sending a file when the other side stops reading: its own words arrive, and nothing half-read counts as done. A real SSH connection to a server in this process."""
import asyncio

import asyncssh
import pytest

from dboc.ssh import SSHConnection, SSHError


async def _shell(process):
    """What sshd does: the command in a shell, its three streams passed on, its exit status at the end."""
    p = await asyncio.create_subprocess_shell(process.command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)

    async def feed():
        try:
            while data := await process.stdin.read(65536):
                p.stdin.write(data)
                await p.stdin.drain()
            p.stdin.close()
        except (BrokenPipeError, ConnectionResetError):
            pass
    t = asyncio.ensure_future(feed())
    out, err = await p.stdout.read(), await p.stderr.read()
    process.stdout.write(out), process.stderr.write(err)
    process.exit(await p.wait())
    t.cancel()


def upload(command, path):
    async def go():
        key = asyncssh.generate_private_key("ssh-ed25519")
        srv = await asyncssh.listen("127.0.0.1", 0, server_host_keys=[key], process_factory=_shell, encoding=None, server_factory=type("S", (asyncssh.SSHServer,), {"begin_auth": lambda *_: False}))
        async with srv, asyncssh.connect("127.0.0.1", srv.sockets[0].getsockname()[1], known_hosts=None, username="u", client_keys=None, config=None) as conn:
            sem = asyncio.Semaphore(1)
            await sem.acquire()
            return await SSHConnection(conn, {}, sem).upload(command, path, timeout=20)
    return asyncio.run(go())


@pytest.fixture
def big(tmp_path):
    (tmp_path / "f").write_bytes(b"x" * 24_000_000)
    return tmp_path / "f"


def test_a_whole_file_arrives(big):
    r = upload("wc -c", big)
    assert r.ok and r.stdout.strip() == "24000000"


def test_the_reason_arrives_when_the_command_stops_early(big):
    r = upload("head -c 100000 >/dev/null; echo 'ERROR 1064 near line 7' >&2; exit 3", big)
    assert r.exit_status == 3 and r.stderr == "ERROR 1064 near line 7\n"


def test_a_command_that_ends_well_without_reading_it_all_did_not_take_the_file(big):
    with pytest.raises(SSHError, match="끝까지 읽지 않고"):
        upload("head -c 100000 >/dev/null; echo fine", big)
