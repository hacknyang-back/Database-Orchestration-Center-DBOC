"""What a dump says about itself. ignore-table= and its like in a server's option files leave tables out of a dump, and mariadb-dump ends without an error. An
option cannot be taken back on the command line, so the file is read: the program writes a line of its own before each table, and before its rows, even when there are none."""
from __future__ import annotations

import gzip
import io

# told after the option files, where compact or skip-comments would take these lines away
SPEAK = "--comments --skip-compact"
# as-of= gives the rows of another day for system-versioned tables, and the dump does not say so. Before the command: go no further. $? of grep is the answer, so it reads all.
NOW = ("if mariadb-dump --print-defaults 2>/dev/null | grep -cE '(^| )--(loose[-_])?as[-_]' >/dev/null; then echo dboc-as-of >&2; exit 1; fi; ")
# engines whose rows lie in other tables or on another server: the program never copies them (no-data-med, on by default)
ELSEWHERE = {"MRG_MYISAM", "MRG_ISAM", "FEDERATED", "CONNECT", "OQGRAPH", "SPIDER", "VP"}
_MADE = ("-- Table structure for table ", "-- Sequence structure for ", "-- Final view structure for view ")
_DB, _ROWS, _PART, _END = "-- Current Database: ", "-- Dumping data for table ", "-- WHERE: ", "-- Dump completed"


def stopped(stderr: str) -> tuple[str, str] | None:
    """What NOW stopped for: (why, what to do)."""
    if "dboc-as-of" not in stderr:
        return None
    return ("덤프 설정에 as-of가 있어 지금이 아니라 옛날의 행을 복사하게 되므로 시작하지 않았습니다",
            "덤프하는 서버의 MariaDB 설정 파일(/root/.my.cnf, /etc/mysql)에서 [client], [mysqldump], [mariadb-dump]의 as-of 줄을 지우고 다시 실행하세요")


def _lines(f):
    """The lines that can be the program's own, as text; "" for each other one. A row can be hundreds of megabytes long and is never held whole."""
    start = True
    while part := f.readline(65536):
        if start:
            yield part.decode("utf-8", "replace").rstrip("\n") if part[:1] in (b"-", b"D") else ""
        start = part[-1:] == b"\n"


def _name(text: str, lines) -> str:
    """`x`, "x" or x. A name with a line break goes on in the next line, after a "-- " of its own."""
    quote = text[:1] if text[:1] in ('`', '"') else ""
    if not quote:
        return text
    while len(text) < 2 or text.count(quote) % 2:
        more = next(lines, None)
        if more is None:
            break
        text += "\n" + more.removeprefix("-- ")
    return text[1:-1].replace(quote * 2, quote)


def lacks(path, dbs, listed: dict) -> tuple[list, list, bool]:
    """What the dump at `path` does not hold of `listed`, {(database, name): it has rows of its own}: (tables, views and sequences that are missing — (database, None) for a
    database —, tables without their rows or with some of them only, whether the dump came to its end). Reads the whole file.
    Triggers, procedures and events are the text of other people, with comments of theirs: they stand between two DELIMITER lines, and nothing there counts. Elsewhere the
    program puts a line "--" before each mark."""
    db, seen, made, rows, last, whole, theirs, before = None, set(), set(), set(), None, False, False, ""
    with gzip.open(path, "rb") as z, io.BufferedReader(z, 1 << 20) as f:
        lines = _lines(f)
        for line in lines:
            if line.startswith("DELIMITER "):
                theirs = line != "DELIMITER ;"
            elif theirs or not line:
                pass
            elif line.startswith(_END):
                whole = True
            elif before == "--":
                if line.startswith(_DB):
                    db = _name(line[len(_DB):], lines)
                    seen.add(db)
                elif line.startswith(_ROWS):
                    last = (db, _name(line[len(_ROWS):], lines))
                    rows.add(last)
                elif line.startswith(_PART):
                    rows.discard(last)
                elif start := next((x for x in _MADE if line.startswith(x)), None):
                    made.add((db, _name(line[len(start):], lines)))
            before = line
    gone = [(d, None) for d in dbs if d not in seen] + sorted(x for x in listed if x[0] in seen and x not in made)
    bare = sorted(x for x, own in listed.items() if own and x in made and x not in rows)
    return gone, bare, whole
