"""What a dump says about itself. ignore-table= and its like in a server's option files leave tables out of a dump, and mariadb-dump ends without an error. An
option cannot be taken back on the command line, so the file is read: the program writes a line of its own before each table, and before its rows, even when there are none."""
from __future__ import annotations

import gzip

# told after the option files, where compact or skip-comments would take these lines away
SPEAK = "--comments --skip-compact"
# engines whose rows lie in other tables or on another server: the program never copies them
ELSEWHERE = ("MRG_MyISAM", "MRG_ISAM", "FEDERATED")
_MADE = ("-- Table structure for table ", "-- Sequence structure for ", "-- Final view structure for view ")
_DB, _ROWS, _PART, _END = "-- Current Database: ", "-- Dumping data for table ", "-- WHERE: ", "-- Dump completed"


def _name(text: str, lines) -> str:
    """`x`, "x" or x. A name with a line break goes on in the next line, after a "-- " of its own."""
    quote = text[:1] if text[:1] in ('`', '"') else ""
    if not quote:
        return text
    while len(text) < 2 or text.count(quote) % 2:
        more = next(lines, None)
        if more is None:
            break
        text += "\n" + more.rstrip("\n").removeprefix("-- ")
    return text[1:-1].replace(quote * 2, quote)


def lacks(path, dbs, listed: dict) -> tuple[list, list, bool]:
    """What the dump at `path` does not hold of `listed`, {(database, name): it has rows of its own}: (tables, views and sequences that are missing — (database, None) for a
    database —, tables without their rows or with some of them only, whether the dump came to its end). Reads the whole file."""
    db, seen, made, rows, last, whole = None, set(), set(), set(), None, False
    with gzip.open(path, "rt", encoding="utf-8", errors="replace", newline="\n") as f:
        for line in f:
            if not line.startswith("-- "):
                continue
            line = line.rstrip("\n")
            if line.startswith(_DB):
                db = _name(line[len(_DB):], f)
                seen.add(db)
            elif line.startswith(_ROWS):
                last = (db, _name(line[len(_ROWS):], f))
                rows.add(last)
            elif line.startswith(_PART):
                rows.discard(last)
            elif line.startswith(_END):
                whole = True
            elif start := next((x for x in _MADE if line.startswith(x)), None):
                made.add((db, _name(line[len(start):], f)))
    gone = [(d, None) for d in dbs if d not in seen] + sorted(x for x in listed if x[0] in seen and x not in made)
    bare = sorted(x for x, own in listed.items() if own and x in made and x not in rows)
    return gone, bare, whole
