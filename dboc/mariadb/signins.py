"""A replica must not show the password of the replication account to whoever answers at the address of its primary.

The server names the sign-in, and mariadbd as a replica loads the client plugin for it from its plugin folder: mysql_clear_password, dialog, sha256_password
and caching_sha2_password give the password away, over TLS too (seen on 11.8.10, with MASTER_SSL=1). There is no setting that turns them off, but a plugin
that is not in the folder cannot be loaded, and MariaDB takes no name with a path in it. So they are put aside with dpkg-divert, which also holds for
the files that a later package update brings. That works at once, without a restart, unless the running server has loaded one before.

- Kept are the ones that only answer a challenge. Everything else that is a client plugin goes, also one that nobody has heard of yet.
- mysql_old_password is part of mariadbd and stays: it answers a challenge too, with an old and weak method, but never sends the password.
- The folder is the one that the running server names. The ones of its option files, its command line and the package are done as well, so that the collector, which cannot
  ask the server, looks at no folder that the job has left out.
- The programs on the server (mariadb, mariadb-dump) use another folder and are not touched.
- Back: dpkg-divert --local --rename --remove <file>."""
from __future__ import annotations

import sqlite3
import time

from ..db import Database, jdumps, jloads
from ..jobs import JobContext, StepFailed
from ..ssh import SSHError

PLUGIN_DIR = "/usr/lib/mysql/plugin"
SHOWING = ("mysql_clear_password", "dialog", "sha256_password", "caching_sha2_password")
LEFT, LOADED = "clear_sign_ins", "clear_sign_ins_loaded"            # names of observations
UNREAD = "clear_sign_ins_unread"        # the collector may not look into a folder
RUN_S = 30

# shows FILE: a client plugin that is not known to answer a challenge only. Also part of the collector's script, which runs without root.
# client_only FILE: not a plugin of the server that has the client library in it. folders: of the package, the option files and the command line.
# say NAME: a file can have any name, also one that looks like a line of the answer.
LIST = r"""
client_only() {
  LC_ALL=C grep -qaF _mysql_client_plugin_declaration_ "$1" 2>/dev/null && ! LC_ALL=C grep -qaE '_(maria|mysql)_plugin_declarations_' "$1" 2>/dev/null
}
say() { printf '%s' "$1" | LC_ALL=C tr -c 'A-Za-z0-9_.+-' '?'; echo; }
shows() {
  n=${1##*/}; n=${n%.so*}
  case $n in
    client_ed25519|parsec) return 1;;
    @KNOWN@) return 0;;
    *) client_only "$1";;
  esac
}
folders() {
  echo @FOLDER@
  { my_print_defaults --mysqld </dev/null; tr '\0' '\n' <"/proc/$(systemctl show mariadb -p MainPID | sed -n 's/^MainPID=//p')/cmdline"; } 2>/dev/null |
    sed -n 's/^--plugin[-_]dir=\(\/.*\)$/\1/p'
}
all_left() {
  while read -r d; do
    for f in "$d"/*.so; do
      if [ -e "$f" ] || [ -L "$f" ]; then if shows "$f"; then say "$n"; fi; fi
    done
  done | sort -u | tr '\n' ' '
}
""".replace("@KNOWN@", "|".join(SHOWING)).replace("@FOLDER@", PLUGIN_DIR)

# As root. The last lines say what is still there and what the running server has in memory.
SCRIPT = LIST + r"""
pid=$(systemctl show mariadb -p MainPID | sed -n 's/^MainPID=//p'); pid=${pid:-0}
own=
if [ "$pid" -gt 0 ]; then
  own=$(mariadb --batch --skip-column-names --protocol=socket --skip-ssl -e 'SELECT @@plugin_dir' </dev/null 2>/dev/null)
  case $own in /*) ;; *) echo "error=실행 중인 MariaDB에 플러그인 폴더를 묻지 못함"; echo "todo=이 서버에서 sudo mariadb로 접속되는지 확인하고"; exit 0;; esac
fi
command -v dpkg-divert >/dev/null || { echo "error=dpkg-divert 없음"; exit 0; }
dirs=$( { folders; [ -z "$own" ] || printf '%s\n' "$own"; } | sed 's/\/*$//' | sort -u)
aside() {           # a file that is there already is kept, under a name with the time
  if [ -e "$1.dboc-off" ] || [ -L "$1.dboc-off" ]; then mv "$1" "$1.dboc-off-$(date +%s)"; else mv "$1" "$1.dboc-off"; fi 2>&1 | sed 's/^/note=/'
}
while read -r d; do
  [ -d "$d" ] || continue
  for p in @ALL@ "$d"/*.so; do
    if [ -e "$p" ] || [ -L "$p" ]; then
      shows "$p" || continue
      if [ -e "$p.dboc-off" ] || [ -L "$p.dboc-off" ]; then aside "$p"; fi       # it came back although one is put aside already
    else
      case $p in *'*.so') continue;; esac       # the folder has none
    fi
    dpkg-divert --quiet --local --rename --add --divert "$p.dboc-off" "$p" 2>&1 </dev/null | sed 's/^/note=/'
    if [ -e "$p" ] || [ -L "$p" ]; then aside "$p"; fi      # known to dpkg already, and moved back by hand or never moved
    now=$(dpkg-divert --truename "$p" 2>/dev/null </dev/null); [ -n "$now" ] && [ "$now" != "$p" ] || { printf 'loose='; n=${p##*/}; say "${n%.so}"; }
  done
done <<END
$dirs
END
printf 'dir=%s\n' "${own:-$(folders | tail -n 1)}"
printf 'dirs=%s\n' "$(printf '%s\n' "$dirs" | tr '\n' ':')"
echo "left=$(printf '%s\n' "$dirs" | all_left)"
echo "since=$(systemctl show mariadb -p ActiveEnterTimestamp | sed -n 's/^ActiveEnterTimestamp=//p')"
echo "pid=$pid"
if [ "$pid" -gt 0 ]; then
  maps=$(cat "/proc/$pid/maps") && [ -n "$maps" ] || { echo "error=실행 중인 MariaDB의 메모리 목록을 읽지 못함"; exit 0; }
  echo "loaded=$(printf '%s\n' "$maps" | sed -n 's/^[^\/]*\(\/.*\)$/\1/p' | sort -u | while read -r f; do
    n=${f##*/}
    case $n in libmariadb.so*|libmariadbclient.so*|libmysqlclient.so*|libmaodbc.so*) continue;; *.so*) ;; *) continue;; esac
    if shows "$f"; then say "$n"; fi
  done | sort -u | tr '\n' ' ')"
else
  echo "loaded="
fi
echo done=1
""".replace("@ALL@", " ".join(f'"$d/{n}.so"' for n in SHOWING))

COLLECT = LIST + f"""
echo "{LEFT}=$(folders | all_left)"
folders | while read -r d; do if [ -d "$d" ] && [ ! -r "$d" ]; then echo "{UNREAD}=1"; fi; done
"""


def record(db: Database, host_id: int, name: str, value) -> None:
    db.execute("INSERT INTO observations(host_id, name, value_json, source, ts, error) VALUES (?,?,?,'ssh',?,NULL) "
               "ON CONFLICT(host_id, name) DO UPDATE SET value_json=excluded.value_json, source=excluded.source, ts=excluded.ts, error=NULL",
               (host_id, name, jdumps(value), time.time()))


async def put_aside(ctx: JobContext, m: dict) -> str:
    """Raises StepFailed (why, what to do) when this server could still show the password, SSHError when it cannot be reached."""
    async with await ctx.engine.ssh.connect(ctx.db.one("SELECT * FROM hosts WHERE id=?", (m["host_id"],))) as c:
        r = await c.run("sh -s", sudo=True, input=SCRIPT, log=False, timeout=RUN_S)
    pairs = [l.split("=", 1) for l in r.stdout.splitlines() if "=" in l]
    kv, name = dict(pairs), m["host_name"]
    notes = "; ".join(v for k, v in pairs if k == "note")[:600]
    if kv.get("error") or kv.get("done") != "1":
        raise StepFailed(f"{name}: 비밀번호를 그대로 보내는 로그인 방식을 막지 못했습니다 — {kv.get('error') or r.stderr.strip()[-300:] or f'exit {r.exit_status}'}",
                         f"{notes} {kv.get('todo') or '이 서버에서 sudo와 dpkg-divert가 되는지 확인하고'} 다시 실행하세요".strip())
    left, loaded = kv["left"].split(), kv["loaded"].split()
    try:
        record(ctx.db, m["host_id"], LEFT, left)
        record(ctx.db, m["host_id"], LOADED, {"names": loaded, "pid": kv["pid"], "since": kv["since"]})
    except sqlite3.Error as e:          # only what the screen shows until the collector looks again: no reason to stop a role change halfway
        ctx.log("warn", f"{name}: 확인한 것을 저장하지 못했습니다({e})")
    if left:
        raise StepFailed(f"{name}: 비밀번호를 그대로 보내는 로그인 방식이 남아 있습니다 — {', '.join(left)} ({kv['dir']})", f"{notes} 이 파일을 치우지 못한 이유를 고치고 다시 실행하세요".strip())
    if loose := [v for k, v in pairs if k == "loose"]:
        raise StepFailed(f"{name}: 비밀번호를 그대로 보내는 로그인 방식의 파일은 치웠지만 dpkg에 등록하지 못해, 패키지를 업데이트하면 돌아옵니다 — {', '.join(dict.fromkeys(loose))}",
                         f"{notes} 이 이유를 고치고 다시 실행하세요".strip())
    if loaded:
        raise StepFailed(f"{name}: {_LOADED.format(', '.join(loaded))}", _RESTART)
    if kv["pid"] == "0":                # it may name another folder when it runs
        raise StepFailed(f"{name}: MariaDB가 꺼져 있어 어느 폴더를 쓰는지 확인하지 못했습니다. 설정 파일과 패키지의 폴더에서는 치웠습니다", "이 서버의 MariaDB를 시작한 뒤 다시 실행하세요")
    return f"{name}: 비밀번호를 그대로 보내는 로그인 방식을 쓸 수 없음 ({kv['dir']})" + (f" — dpkg-divert의 말: {notes}" if notes else "")


_LOADED = "비밀번호를 그대로 보내는 로그인 방식({})을 실행 중인 MariaDB가 이미 읽어 들였습니다. 파일은 치웠지만 다시 시작할 때까지 쓸 수 있습니다"
_RESTART = ("이 서버의 MariaDB를 다시 시작하세요. 이 서버가 접속한 곳이 그 방식을 요구했다는 뜻일 수 있습니다. Primary의 주소에 다른 서버가 있었는지 확인하고, "
            "있었다면 복제 계정(dboc_repl)의 비밀번호가 알려졌다고 보세요")


def alert(db: Database, host_id: int, name: str) -> dict | None:
    """For the cluster screen: this replica could show the password."""
    seen = {r["name"]: jloads(r["value_json"], None) for r in db.all("SELECT name, value_json FROM observations WHERE host_id=? AND name IN (?,?,'systemd_mariadb')", (host_id, LEFT, LOADED))}
    if seen.get(LEFT):
        return {"level": "warn", "host": name, "what": "복제 비밀번호 보호가 적용되지 않음",
                "why": "Primary인 척하는 서버가 요구하면 이 서버가 복제 계정(dboc_repl)의 비밀번호를 그대로 보낼 수 있습니다",
                "action": "이 클러스터의 '복제 비밀번호 보호'를 실행하세요. MariaDB를 다시 시작하지 않습니다"}
    loaded, now = seen.get(LOADED) or {}, seen.get("systemd_mariadb") or {}
    if loaded.get("names") and (now.get("MainPID"), now.get("ActiveEnterTimestamp")) in ((loaded["pid"], loaded["since"]), (None, None)):
        return {"level": "warn", "host": name, "what": "복제 비밀번호 보호가 끝나지 않음", "why": _LOADED.format(", ".join(loaded["names"])), "action": _RESTART}
    return None


async def guard(ctx: JobContext, m: dict, strict: bool) -> None:
    """Before a server is given the password, or another source. strict: rather not at all than without. Otherwise the role change goes on: a server that is
    left without a primary is worse, it has the password already or gets it for the primary that DBOC has just checked, and the screen keeps saying it."""
    try:
        ctx.log("info", await put_aside(ctx, m))
    except StepFailed as e:
        if strict:
            raise
        ctx.log("warn", f"{e} — 복제는 이어서 연결합니다. 나중에 '복제 비밀번호 보호'를 실행하세요")
    except SSHError as e:
        if strict:
            raise StepFailed(f"{m['host_name']}: SSH가 되지 않아 비밀번호를 그대로 보내는 로그인 방식을 막지 못했습니다({e})", "SSH 연결을 고친 뒤 다시 실행하세요") from e
        ctx.log("warn", f"{m['host_name']}: SSH가 되지 않아({e}) 비밀번호를 그대로 보내는 로그인 방식을 막았는지 확인하지 못했습니다 — 복제는 이어서 연결합니다. 나중에 '복제 비밀번호 보호'를 실행하세요")
    except Exception as e:      # noqa: BLE001 — not foreseen: no reason to stop a role change halfway
        if strict:
            raise
        ctx.log("warn", f"{m['host_name']}: 예상하지 못한 오류({type(e).__name__})로 비밀번호를 그대로 보내는 로그인 방식을 막았는지 확인하지 못했습니다 — 복제는 이어서 연결합니다. 나중에 '복제 비밀번호 보호'를 실행하세요")


def seen(db: Database, host_id: int, kv: dict) -> None:
    """What the collector has read. A folder that it may not look into says nothing: what the job found there as root stands, and before the job ran the
    server counts as open."""
    left = kv.get(LEFT, "").split()
    if kv.get(UNREAD) and not left:
        if db.one("SELECT 1 AS x FROM observations WHERE host_id=? AND name=?", (host_id, LEFT)):
            return
        left = ["?"]
    if LEFT in kv:
        record(db, host_id, LEFT, left)
