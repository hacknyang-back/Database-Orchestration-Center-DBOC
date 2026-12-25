"""A replica must not show the password of the replication account to whoever answers at the address of its primary.

The server names the sign-in, and mariadbd as a replica loads the client plugin for it from its plugin folder: mysql_clear_password, dialog, sha256_password
and caching_sha2_password give the password away, over TLS too (seen on 11.8.10, with MASTER_SSL=1). There is no setting that turns them off, but a plugin
that is not in the folder cannot be loaded, and MariaDB takes no name with a path in it. So they are put aside with dpkg-divert, which also holds for
the files that a later package update brings. That works at once, without a restart, unless the running server has loaded one before.

- Kept are the ones that only answer a challenge. Everything else that is a client plugin goes, also one that nobody has heard of yet.
- mysql_old_password is part of mariadbd and stays: it answers a challenge too, with an old and weak method, but never sends the password.
- The script is root and what it moves decides what root runs later, so it goes by nothing that another account could have made up. The folders are the one of
  the package and those of the option files. Each one, and every folder above it, has to be a real folder (no link) of root that nobody else may write to, and
  so has every file in it to be root's. If one is not, nothing is touched anywhere, and the screen says "not protected", why, and what to do.
- The running server is asked for its folder too, over SQL, but the answer is only compared, here in the Controller. Another folder: nothing is touched.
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
LEFT, GUARD = "clear_sign_ins", "repl_guard"            # observations: what the collector sees without root, and how the job has ended
RUN_S = 30

# shows FILE: a client plugin that is not known to answer a challenge only. Also part of the collector's script, which runs without root.
# client_only FILE: not a plugin of the server that has the client library in it. folders: of the package and of the option files.
# say NAME: a file can have any name, also one that looks like a line of the answer.
LIST = r"""
client_only() {
  [ -f "$1" ] && LC_ALL=C grep -qaF _mysql_client_plugin_declaration_ "$1" 2>/dev/null && ! LC_ALL=C grep -qaE '_(maria|mysql)_plugin_declarations_' "$1" 2>/dev/null
}
say() { printf '%s' "$1" | LC_ALL=C tr -c 'A-Za-z0-9_.+-' '?'; echo; }
there() { [ -e "$1" ] || [ -L "$1" ]; }
shows() {
  n=${1##*/}; n=${n%.so*}
  case $n in
    client_ed25519|parsec) return 1;;
    @KNOWN@) return 0;;
    *) client_only "$1";;
  esac
}
folders() {
  { echo @FOLDER@; my_print_defaults --mysqld </dev/null 2>/dev/null | sed -n 's/^--plugin[-_]dir=\(\/.*\)$/\1/p'; } | sed 's/\/*$//' | sort -u
}
all_left() {
  while IFS= read -r d; do
    for f in "$d"/*.so; do
      if there "$f" && shows "$f"; then say "$n"; fi
    done
  done | sort -u | tr '\n' ' '
}
""".replace("@KNOWN@", "|".join(SHOWING)).replace("@FOLDER@", PLUGIN_DIR)

# As root. Line 1 is act=1 (MOVE) or act= (LOOK: says which folders it would work in, and changes nothing).
# root_only FOLDER: from the top down. Once "/" and "/usr" have passed, nobody but root can put something else in the place of "/usr/lib", and so on: what has
# passed stays true until the files are moved, so there is no gap between looking and moving. (An access list for another account shows as write permission of
# the group.) 2: it is not there, and nobody but root can make it.
# root_files FOLDER: it may have belonged to another account before, which has left a link there for root to follow. Links of root are fine: the package has some.
SCRIPT = LIST + r"""
LC_ALL=C; export LC_ALL
folder_of_root() {
  case $(stat -c '%u:%A' -- "$1" 2>&1) in
    0:d????-??-?) return 0;;
    0:d*) bad="$1 폴더에 root가 아닌 계정이 쓸 수 있음";;
    *:d?????????) bad="$1 폴더의 소유자가 root가 아님";;
    *:l?????????) bad="$1 경로가 링크임";;
    *"No such file"*) return 2;;
    *) bad="$1 경로가 폴더가 아니거나 확인하지 못함";;
  esac
  return 1
}
root_only() {
  case $1/ in
    *[!A-Za-z0-9_.+/-]*|[!/]*|//|*//*|*/./*|*/../*) bad="설정 파일의 plugin_dir 경로에 확인할 수 없는 글자나 .. 이 있음"; return 1;;
  esac
  folder_of_root / || return
  at=; rest=${1#/}
  while [ -n "$rest" ]; do
    at=$at/${rest%%/*}
    case $rest in */*) rest=${rest#*/};; *) rest=;; esac
    folder_of_root "$at" || return
  done
}
file_of_root() {
  case $(stat -c '%u:%A' -- "$1" 2>&1) in
    0:-????-??-?) return 0;;
    0:l?????????) case $1 in *.dpkg-divert.tmp) return 1;; esac; return 0;;
  esac
  return 1
}
root_files() {
  for f in "$1"/*.so*; do
    if there "$f" && ! file_of_root "$f"; then bad="$1 폴더에 root가 만들지 않은 파일이 있음: $(say "${f##*/}")"; return 1; fi
  done
}
pid=$(systemctl show mariadb -p MainPID | sed -n 's/^MainPID=//p')
case $pid in ''|*[!0-9]*) pid=0;; esac
command -v dpkg-divert >/dev/null || { echo "error=dpkg-divert 없음"; exit 0; }
dirs=$(folders)
while IFS= read -r d; do
  root_only "$d"
  case $? in 0) root_files "$d" && continue;; 2) continue;; esac
  echo "error=$bad"
  echo "todo=이 폴더와 상위 폴더를 모두 root만 바꿀 수 있게 하고(chown root:root, chmod go-w), 링크라면 설정 파일의 plugin_dir에 실제 경로를 적으세요. 다른 계정이 쓸 수 있던 폴더라면 모르는 파일이 없는지 먼저 확인하세요. 그다음 MariaDB를 다시 시작하고"
  exit 0
done <<END
$dirs
END
printf 'dirs=%s\n' "$(printf '%s\n' "$dirs" | tr '\n' ':')"
echo "pid=$pid"
[ "$act" = 1 ] || { echo done=look; exit 0; }

aside() {           # a file that is there already is kept, and this one gets a name with the time
  to=$1.dboc-off; at=$(date +%s)
  while there "$to"; do to=$1.dboc-off-$at; at=$((at + 1)); done
  mv -T -- "$1" "$to" 2>&1 | sed 's/^/note=/'
}
while IFS= read -r d; do
  [ -d "$d" ] || continue
  for p in @ALL@ "$d"/*.so "$d"/*.so.dboc-off; do        # the last: moved by hand or by an earlier run, but maybe not registered
    p=${p%.dboc-off}
    if there "$p"; then
      shows "$p" || continue
      if there "$p.dboc-off"; then aside "$p"; fi       # it came back although one is put aside already
    else
      case $p in *'*.so') continue;; esac       # the folder has none
    fi
    dpkg-divert --quiet --local --rename --add --divert "$p.dboc-off" "$p" 2>&1 </dev/null | sed 's/^/note=/'
    if there "$p"; then aside "$p"; fi      # known to dpkg already, and moved back by hand or never moved
    now=$(dpkg-divert --truename "$p" 2>/dev/null </dev/null); [ -n "$now" ] && [ "$now" != "$p" ] || { printf 'loose='; n=${p##*/}; say "${n%.so}"; }
  done
done <<END
$dirs
END
echo "left=$(printf '%s\n' "$dirs" | all_left)"
echo "since=$(TZ=UTC systemctl show mariadb -p ActiveEnterTimestamp | sed -n 's/^ActiveEnterTimestamp=//p')"
if [ "$pid" -gt 0 ]; then       # the names in its memory are its own words: they are only shown, and root opens none that another account could have put there
  maps=$(cat "/proc/$pid/maps") && [ -n "$maps" ] || { echo "error=실행 중인 MariaDB의 메모리 목록을 읽지 못함"; exit 0; }
  echo "loaded=$(printf '%s\n' "$maps" | sed -n 's/^[^\/]*\(\/.*\)$/\1/p' | sort -u | while IFS= read -r f; do
    n=${f##*/}
    case $n in libmariadb.so*|libmariadbclient.so*|libmysqlclient.so*|libmaodbc.so*) continue;; *.so*) ;; *) continue;; esac
    case ${n%.so*} in @KNOWN@) say "${n%.so*}"; continue;; esac
    if root_only "${f%/*}" && file_of_root "$f" && shows "$f"; then say "$n"; fi
  done | sort -u | tr '\n' ' ')"
else
  echo "loaded="
fi
echo done=1
""".replace("@ALL@", " ".join(f'"$d/{n}.so"' for n in SHOWING)).replace("@KNOWN@", "|".join(SHOWING))
LOOK, MOVE = "act=\n" + SCRIPT, "act=1\n" + SCRIPT

COLLECT = LIST + f"""
echo "{LEFT}=$(folders | all_left)"
"""


def record(db: Database, host_id: int, name: str, value) -> None:
    db.execute("INSERT INTO observations(host_id, name, value_json, source, ts, error) VALUES (?,?,?,'ssh',?,NULL) "
               "ON CONFLICT(host_id, name) DO UPDATE SET value_json=excluded.value_json, source=excluded.source, ts=excluded.ts, error=NULL",
               (host_id, name, jdumps(value), time.time()))


AGAIN = "'복제 비밀번호 보호'를 다시 실행하세요"
_RESTART = ("이 서버의 MariaDB를 다시 시작하세요. 이 서버가 접속한 곳이 그 방식을 요구했다는 뜻일 수 있습니다. Primary의 주소에 다른 서버가 있었는지 확인하고, "
            "있었다면 복제 계정(dboc_repl)의 비밀번호가 알려졌다고 보세요")


async def put_aside(ctx: JobContext, m: dict) -> str:
    """Raises StepFailed (why, what to do) when this server could still show the password, SSHError when it cannot be reached. The screen keeps saying what was found
    until this runs again: the collector is not root and may not see it."""
    async with await ctx.engine.ssh.connect(ctx.db.one("SELECT * FROM hosts WHERE id=?", (m["host_id"],))) as c:
        said, todo, more = await _put_aside(ctx, c, m)
    try:
        record(ctx.db, m["host_id"], GUARD, {"why": said, "todo": todo, **more} if todo else {})
        if "left" in more:
            record(ctx.db, m["host_id"], LEFT, more["left"])
    except sqlite3.Error as e:          # only what the screen shows until the collector looks again: no reason to stop a role change halfway
        ctx.log("warn", f"{m['host_name']}: 확인한 것을 저장하지 못했습니다({e})")
    if todo:
        raise StepFailed(f"{m['host_name']}: 복제 비밀번호가 보호되지 않음 — {said}", todo)
    return f"{m['host_name']}: {said}"


async def _put_aside(ctx: JobContext, c, m: dict) -> tuple[str, str, dict]:
    """What was found, what to do about it ("": nothing, it is protected), and what else to remember."""
    async def run(script):
        r = await c.run("sh -s", sudo=True, input=script, log=False, timeout=RUN_S)
        pairs = [l.split("=", 1) for l in r.stdout.splitlines() if "=" in l]
        return dict(pairs), pairs, r

    def failed(kv, pairs, r):
        why = kv.get("error") or r.stderr.strip()[-300:] or f"exit {r.exit_status}"
        return why + _notes(pairs), f"{kv.get('todo') or '이 서버에서 sudo와 dpkg-divert가 되는지 확인하고'} {AGAIN}", {}

    kv, pairs, r = await run(LOOK)
    if kv.get("error") or kv.get("done") != "look":
        return failed(kv, pairs, r)
    if kv["pid"] == "0":
        return "MariaDB가 꺼져 있어 어느 플러그인 폴더를 쓰는지 확인하지 못했고, 아무것도 바꾸지 않았습니다", f"이 서버의 MariaDB를 시작한 뒤 {AGAIN}", {}
    from .replication import admin          # it imports this module
    try:
        own = (await admin(ctx, m, "SELECT @@plugin_dir", log=False))[0].rows[0][0]
    except StepFailed as e:
        return f"실행 중인 MariaDB에 플러그인 폴더를 묻지 못했고, 아무것도 바꾸지 않았습니다 ({e})", f"DBOC가 이 서버의 MariaDB에 접속되는지 확인하고 {AGAIN}", {}
    dirs = kv["dirs"].strip(":").split(":")
    if not isinstance(own, str) or own.rstrip("/") not in dirs:
        shown = "".join(x if x.isprintable() else "?" for x in str(own)[:200])
        return (f"실행 중인 MariaDB가 답한 폴더({shown})가 설정 파일과 패키지의 폴더({', '.join(dirs)})와 달라 아무것도 바꾸지 않았습니다",
                f"일부러 바꾼 폴더라면 설정 파일의 [mariadb]에 plugin_dir로 그 경로를 적고 MariaDB를 다시 시작한 뒤 {AGAIN}. 바꾼 적이 없다면 이 서버가 침해됐는지 먼저 확인하세요", {})

    before = kv["pid"]
    kv, pairs, r = await run(MOVE)
    if kv.get("error") or kv.get("done") != "1":
        return failed(kv, pairs, r)
    if kv["pid"] != before:
        return "확인하는 동안 MariaDB가 다시 시작되거나 꺼져, 확인한 것이 지금 것인지 알 수 없습니다", f"MariaDB가 실행 중인지 확인하고 {AGAIN}", {"left": kv["left"].split()}
    left, loaded, found = kv["left"].split(), kv["loaded"].split(), {"left": kv["left"].split()}
    if left:
        return f"비밀번호를 그대로 보내는 로그인 방식의 파일이 남아 있습니다: {', '.join(left)}{_notes(pairs)}", f"이 파일을 치우지 못한 이유를 고치고 {AGAIN}", found
    if loose := [v for k, v in pairs if k == "loose"]:
        return (f"비밀번호를 그대로 보내는 로그인 방식의 파일은 치웠지만 dpkg에 등록하지 못해, 패키지를 업데이트하면 돌아옵니다: {', '.join(dict.fromkeys(loose))}{_notes(pairs)}",
                f"dpkg의 이 문제를 고치고 {AGAIN}", found)
    if loaded:
        return (f"비밀번호를 그대로 보내는 로그인 방식({', '.join(loaded)})을 실행 중인 MariaDB가 이미 읽어 들였습니다. 파일은 치웠지만 다시 시작할 때까지 쓸 수 있습니다",
                _RESTART, {**found, "until": [kv["pid"], kv["since"]]})
    return f"비밀번호를 그대로 보내는 로그인 방식을 쓸 수 없음 ({', '.join(dirs)}){_notes(pairs)}", "", found


def _notes(pairs: list) -> str:
    notes = "; ".join(v for k, v in pairs if k == "note")[:600]
    return f" (dpkg-divert의 말: {notes})" if notes else ""


def _started_again(now: dict, until: list | None) -> bool:
    """until: the process that had read one, [pid, start]. The start is in UTC, so that a new time zone of the server does not look like a new start (1.2.3 has stored
    the server's own time)."""
    if not until or not now.get("MainPID"):
        return False
    at = now.get("UtcActiveEnterTimestamp" if until[1].endswith(" UTC") else "ActiveEnterTimestamp")
    return now["MainPID"] != until[0] or (at is not None and at != until[1])


def alert(db: Database, host_id: int, name: str) -> dict | None:
    """For the cluster screen: this replica could show the password. Also when nobody has made sure yet that it does not."""
    seen = {r["name"]: jloads(r["value_json"], None) for r in db.all("SELECT name, value_json FROM observations WHERE host_id=? AND name IN (?,?,'systemd_mariadb')", (host_id, LEFT, GUARD))}
    what, found, now = "복제 비밀번호가 보호되지 않음", seen.get(GUARD), seen.get("systemd_mariadb") or {}
    if found and not _started_again(now, found.get("until")):
        return {"level": "warn", "host": name, "what": what, "why": found["why"], "action": found["todo"]}
    if found is None or seen.get(LEFT):
        return {"level": "warn", "host": name, "what": what, "why": "Primary인 척하는 서버가 요구하면 이 서버가 복제 계정(dboc_repl)의 비밀번호를 그대로 보낼 수 있습니다",
                "action": "이 클러스터의 '복제 비밀번호 보호'를 실행하세요. MariaDB를 다시 시작하지 않습니다"}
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
    """What the collector has read. It can only add to what the job has found (see alert)."""
    if LEFT in kv:
        record(db, host_id, LEFT, kv[LEFT].split())
