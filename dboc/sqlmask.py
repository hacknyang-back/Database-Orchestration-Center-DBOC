"""What the audit log keeps of a statement typed in the SQL console: its shape and its target, never a value.

Nothing is searched for: a word stays only when it is a keyword listed here or stands where the grammar has the name of an object, and everything else is
replaced. Text that cannot be split into tokens without a doubt is not kept at all."""
from __future__ import annotations

import re

_VERBS = ("SELECT SHOW DESC DESCRIBE EXPLAIN WITH INSERT REPLACE UPDATE DELETE TRUNCATE CREATE ALTER DROP RENAME GRANT REVOKE SET CALL DO KILL FLUSH RESET ANALYZE CHECK "
          "OPTIMIZE REPAIR LOCK UNLOCK START STOP BEGIN COMMIT ROLLBACK SAVEPOINT RELEASE USE LOAD PREPARE EXECUTE DEALLOCATE CHANGE PURGE INSTALL UNINSTALL XA BACKUP CHECKSUM")
# after these a name follows; ACCOUNT ones only in a statement about accounts
_NAMES = frozenset("UPDATE INTO FROM JOIN TABLE TABLES TRUNCATE VIEW INDEX DATABASE SCHEMA REFERENCES PROCEDURE FUNCTION TRIGGER EVENT SEQUENCE SERVER CALL USE DESC DESCRIBE COLUMN PLUGIN".split())
_ACCOUNT_NAMES = frozenset("USER ROLE TO FROM FOR ON GRANT REVOKE".split())
_PASS = frozenset("IF NOT EXISTS IGNORE LOW_PRIORITY ONLY GLOBAL SESSION LOCAL".split())          # may stand between them and the name
_KEYWORDS = frozenset(_VERBS.split()) | _NAMES | _ACCOUNT_NAMES | _PASS | frozenset(
    "ADD ADMIN AFTER ALGORITHM ALL AND ANY AS ASC AUTO_INCREMENT AVG BEFORE BETWEEN BIGINT BINARY BLOB BOTH BY CASCADE CASE CHAR CHARACTER CHARSET COALESCE COLLATE COLUMNS COMMENT CONCAT CONNECTION "
    "CONSTRAINT COPY COUNT CROSS CURRENT_TIMESTAMP CURRENT_USER DATABASES DATE DATETIME DAY DEC DECIMAL DEFAULT DELAYED DETERMINISTIC DISTINCT DIV DOUBLE DUPLICATE EACH ELSE END ENGINE ENGINES ENUM ERRORS EVENTS "
    "EXCEPT EXPIRE FALSE FIELDS FIRST FLOAT FORCE FOREIGN FORMAT FULL GRANTS GROUP HARD HAVING HOSTS HOUR IDENTIFIED IN INDEXES INNER INOUT INPLACE INSTANT INT INTEGER INTERSECT INTERVAL IS JSON KEY KEYS LAST "
    "LEADING LEFT LIKE LIMIT LOGS LONGBLOB LONGTEXT MASTER MATCH MAX MEDIUMTEXT MIN MINUTE MOD MODIFY MONTH NAMES NATURAL NO NOW NULL OFF OFFSET OPTION OR ORDER OUT OUTER OVER PARTITION PARTITIONS PASSWORD PERSISTENT "
    "PLUGINS PRIMARY PRIVILEGES PROCESS PROCESSLIST PROXY QUERY QUICK READ RECURSIVE REGEXP RELOAD REPLICA REPLICAS REPLICATION REQUIRE RESTRICT RETURNING RETURNS RIGHT ROLES ROUTINE ROW ROWS SCHEMAS SECOND SERIALIZABLE "
    "SHARE SLAVE SLAVES SMALLINT SOFT SQL SSL STATEMENT STATUS STORAGE STRAIGHT_JOIN SUM SUPER TEMPORARY TEXT THEN TIME TIMESTAMP TINYINT TRAILING TRANSACTION TRIGGERS TRIM TRUE UNION UNIQUE UNSIGNED USAGE USING "
    "VALUE VALUES VARCHAR VARIABLES VIA WARNINGS WHEN WHERE WHILE WINDOW WORK WRITE XOR YEAR".split())
_AFTER_EQUALS = frozenset("ON OFF DEFAULT NULL TRUE FALSE SELECT CASE NOT".split())    # a bare word there can be a text: SET GLOBAL init_file=abc

_VERB_RE = re.compile(r"\s*(%s)\b(?!\s*[.=])" % "|".join(sorted(_VERBS.split(), key=len, reverse=True)), re.I)
_ACCOUNT_RE = re.compile(r"\s*(GRANT|REVOKE|KILL|RENAME\s+USER|SHOW\s+(CREATE\s+USER|GRANTS)|SET\s+(PASSWORD|ROLE|DEFAULT\s+ROLE)|(CREATE|ALTER|DROP)\s+(OR\s+REPLACE\s+)?(USER|ROLE))\b", re.I)
_TOKEN_RE = re.compile(r"""(?P<space>[ \t\r\n\f\v]+ | /\*.*?\*/ | (?:\#|--(?=[ \t\r\n\f\v]|\Z))[^\n]*)
    | (?P<text>(?:[nNxXbB](?='))?'(?:[^']|'')*'(?!') | "(?:[^"]|"")*"(?!"))
    | (?P<number>(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?(?![\w$]) | 0[xX][0-9a-fA-F]+(?![\w$]) | 0b[01]+(?![\w$]))
    | (?P<word>[\w$]+ | `[\w$.\ -]{1,64}`)
    | (?P<mark>(?!/\*|--[\x00-\x1f\x7f])(?::=|[-+*/%=<>!&|^~(),.@:?{}\[\]]))""", re.S | re.X)
_ON_TO_RE = re.compile(r"\s*(RENAME\s+TABLE|DROP\s+INDEX|CREATE\s+(OR\s+REPLACE\s+)?((UNIQUE|FULLTEXT|SPATIAL)\s+)?INDEX|CREATE\s+(OR\s+REPLACE\s+)?TRIGGER)\b", re.I)
_NAME = r"(?:[\w$]+|`[\w$.\ -]{1,64}`)"
_START_RE = re.compile(rf"\s*(?:UPDATE|DELETE\s+FROM|(?:INSERT|REPLACE)\s+INTO|CALL|TRUNCATE\s+TABLE|(?:CREATE|ALTER|DROP)\s+TABLE)\s+(?!\d+\b|0[xb]){_NAME}(?:\.{_NAME})?(?=[\s(]|\Z)", re.I)
_VERBS_ONLY_RE = re.compile(r"\s*(?:(?:CREATE|ALTER|DROP|RENAME|SHOW|SET|GRANT|REVOKE|CHANGE|START|STOP|RESET|FLUSH|KILL)\s+)(?:OR\s+REPLACE\s+)?(?:USER|ROLE|PASSWORD|SERVER|MASTER|PROCEDURE|FUNCTION|EVENT|TRIGGER|VIEW|"
                            r"INDEX|TABLE|GLOBAL|SESSION)\b(?!\s*[.=])", re.I)
_SWITCH_RE = re.compile(r"\s*SET\s+(GLOBAL|SESSION)\s+[a-z_]+\s*=\s*(ON|OFF)\s*\Z", re.I)

HIDDEN = "'******'"


def tokens(stmt: str) -> list[tuple[str, str]] | None:
    """(kind, text) of each token, or None when it is not certain where one ends. Linear: it gives up at the first place that fits nothing."""
    if re.search(r"\\['\"]", stmt):         # sql_mode decides whether the text ends here (NO_BACKSLASH_ESCAPES)
        return None
    out, at = [], 0
    while at < len(stmt):
        if not (m := _TOKEN_RE.match(stmt, at)):
            return None
        out.append((m.lastgroup, m.group()))
        at = m.end()
    return out


# ---- may a server that nobody vouches for see it? ----------------------------------------------------------------------
# Another reading than the one above: it never gives up, and what MariaDB carries out of a comment (/*! */) counts. Each alternative ends for certain, so it is linear.
_LEX_RE = re.compile(r"""(?P<space>[ \t\r\n\f\v]+ | /\*(?!M?!).*?(?:\*/|\Z) | (?:\#|--(?=[\x00-\x20]|\Z))[^\n]* | /\*M?!\d* | \*/)
    | (?P<text>'(?:[^'\\]+|\\.|'')*(?:'|\\?\Z) | "(?:[^"\\]+|\\.|"")*(?:"|\\?\Z))
    | (?P<word>`(?:[^`]+|``)*(?:`|\Z) | [\w$]+)
    | (?P<mark>:=|<=>|<>|!=|.)""", re.S | re.X)
_KEY_RE = re.compile(r"(?:.*_)?(?:PASSWORD|PASSWD|PASSPHRASE|CREDENTIALS?|SST_AUTH|PWD)", re.S)         # password, monitor_password; not password_expired
_HASH_RE = re.compile(r"\*[0-9A-F]{40}|\$\w{1,8}\$.{20,}", re.I | re.S)                # of MariaDB, of an application (bcrypt and the like)
_ACCOUNT_HASH_RE = re.compile(r"\*[0-9A-F]{40}|[A-Za-z0-9+/]{43}|P\d.{20,}", re.I | re.S)       # after BY PASSWORD and USING: of ed25519 and parsec too
_HINT_RE = re.compile(r"pass|identified|credential|sst_auth|pwd", re.I)
_TABLE_RE = re.compile(r"servers|global_priv|sql_users|\buser\b", re.I)                  # _SETTINGS: a row can stand there without the name of a column
_EQUALS = frozenset(("=", ":=", ":", "<=>", "<>", "!="))
_STOPS = frozenset("WHERE AND OR FROM LIMIT ORDER GROUP HAVING ON THEN ELSE END UNION".split())
_SETTINGS = frozenset("SERVERS USER GLOBAL_PRIV MYSQL_USERS PGSQL_USERS".split())           # tables of the servers themselves, where a password can stand in a row
_FOREIGN = frozenset("CONNECTION OPTION_LIST SPIDER FEDERATED CONNECT".split())             # tables that sign in somewhere else


def _login_in(url: str) -> bool:
    """scheme://user:password@host, whatever the password consists of."""
    start = url.find("://")
    return start >= 0 and 0 <= url.find(":", start + 3) < url.rfind("@")


def carries_password(stmt: str) -> bool:
    """A password stands in it as it is, at a place where MariaDB, ProxySQL or a table of an application has one: an account, replication, a linked server,
    a setting, a column that is called so. In doubt, yes. A hash is none. What it cannot know: a value in a column with another name, and prose."""
    if not _HINT_RE.search(stmt) and "://" not in stmt and not _TABLE_RE.search(stmt):
        return False
    parts = [(m.lastgroup, m.group()) for m in _LEX_RE.finditer(stmt) if m.lastgroup != "space"]
    words = [t.strip("`").upper() if k == "word" else t if k == "mark" else "" for k, t in parts] + [""] * 4
    seen = frozenset(w for (k, _), w in zip(parts, words) if k == "word")
    texts = [t[1:-1] for k, t in parts if k == "text"]
    if ("IMMEDIATE" in seen or "PREPARE" in seen) and any(map(_HINT_RE.search, texts)):       # a statement in a text, perhaps in pieces
        return True
    if "TABLE" in seen and seen & _FOREIGN and any(_login_in(t) or _HINT_RE.search(t) for t in texts):
        return True
    writes = bool(seen & {"INSERT", "REPLACE", "UPDATE", "SET"})
    if writes and "VARIABLE_VALUE" in seen and any(map(_HINT_RE.search, texts)):            # ProxySQL: the name of the setting is a text, the value stands elsewhere
        return True

    def value(i: int) -> bool:
        """parts[i] is a text or a number in hexadecimal that may be a password, or a %s that is filled in later."""
        kind, text = parts[i]
        if kind == "text":
            if account:                             # a hash only where one belongs: IDENTIFIED BY '...' is a password, whatever it looks like
                return len(text) > 2 and not (words[i - 1] in ("PASSWORD", "USING", "AS") and (_ACCOUNT_HASH_RE.fullmatch(text[1:-1])
                                              or account in ("PAM", "GSSAPI", "UNIX_SOCKET", "NAMED_PIPE") and words[i - 1] != "PASSWORD"))      # the name of a service
            return len(text) > 2 and not _HASH_RE.fullmatch(text[1:-1])
        return kind == "word" and text[:2] in ("0x", "0X") and len(text) > 2 or words[i:i + 2] == ["%", "S"]

    unnamed = not any(map(_HASH_RE.fullmatch, texts))       # a row for such a table without the names of its columns: is there a hash in it?
    depth = 0
    armed: tuple[int, frozenset] | None = None      # a value here is the one of a password, until this depth ends or one of these words comes
    account = None                                  # IDENTIFIED: the way of signing in that was named last
    setting = False                                 # SET PASSWORD FOR name =
    columns: list[int] | None = None                # INSERT INTO t (a, password): which ones; None outside of such a statement
    table, listed, at, rows = "", False, 0, 0       # its name; its columns are being read; which column stands here; the depth of the rows
    state = ""                                      # "", "into", "columns", "rows"
    for i, (kind, _) in enumerate(parts):
        word = words[i]
        if kind == "mark":
            if word == "(":
                depth += 1
                if state == "into":
                    state, columns, at, listed, rows = "columns", [], 0, True, depth
                elif state == "rows" and depth == rows:
                    at = 0
            elif word == ")":
                if armed and depth <= armed[0]:
                    armed = None
                if state == "columns" and depth == rows:
                    state = "listed"
                depth -= 1
            elif word == ",":
                if armed and depth <= armed[0]:
                    armed = account = None
                if state in ("columns", "rows") and depth == rows:
                    at += 1
            elif word == ";":
                armed, account, setting, state, depth = None, None, False, "", 0
            elif word == "=" and setting:
                armed, setting = (depth, frozenset()), False
            elif word == "%" and armed and value(i):
                return True
            continue
        if kind == "text" or word[:2] == "0X":
            if armed and value(i) or state == "rows" and (at in columns if listed else unnamed and table in _SETTINGS) and value(i):
                return True
            if kind == "text":
                continue
        if armed and depth <= armed[0] and word in armed[1]:
            armed = account = None
        if word in ("INSERT", "REPLACE") and words[i + 1] != "(":
            state, table, listed, columns = "into", "", False, None
        elif state == "into" and word in ("VALUES", "VALUE", "SELECT", "SET"):
            state, rows = ("rows" if word != "SET" else ""), depth + (word != "SELECT")
            at = 0
        elif state == "into":
            table = word
        elif state == "columns" and depth == rows and _KEY_RE.fullmatch(word):
            columns.append(at)
        elif state == "listed":
            if word in ("VALUES", "VALUE"):
                state, rows, at = "rows", depth + 1, 0
            elif word == "SELECT":
                state, rows, at = "rows", depth, 0
        elif state == "rows" and (word in ("ON", "RETURNING") and depth < rows or word == "FROM" and depth == rows):
            state = ""
        if word == "IDENTIFIED" and words[i + 1] in ("BY", "VIA", "WITH"):
            armed, account = (depth, frozenset(("REQUIRE",))), "BY" if words[i + 1] == "BY" else words[i + 2] or "?"
        elif account and word == "OR":
            account = words[i + 1]
        elif _KEY_RE.fullmatch(word) and not armed:
            after = words[i + 1]
            if word == "PASSWORD" and words[i - 1] == "SET" and i and after == "FOR":
                setting = True
            elif after in _EQUALS or after == "IN":
                armed = depth, _STOPS
            elif after == "(" and state != "columns" and word in ("PASSWORD", "OLD_PASSWORD"):
                armed = depth, _STOPS
            else:                                   # OPTIONS (PASSWORD 'x'), also with the name of a character set before the text
                j = i + 1 + (after[:1] == "_")
                if j < len(parts) and parts[j][0] == "text" and value(j):
                    return True
    return False


def redact_sql(stmt: str, done: bool = True) -> str:
    """The statement for the audit log. done: the server carried it out, so a word where a name belongs is one. Otherwise only its beginning stays."""
    if not _VERB_RE.match(stmt):
        return "… (해석하지 못한 문장이라 적지 않음)"
    parts = tokens(stmt)
    if parts and _SWITCH_RE.match(stmt):
        return stmt
    if not done or not parts:
        m = _START_RE.match(stmt) or _VERBS_ONLY_RE.match(stmt) or _VERB_RE.match(stmt)
        return " ".join(m.group().split()) + " … (나머지는 적지 않음)"
    return re.sub(" +", " ", "".join(_kept(stmt, parts))).strip()


def values_left(stmt: str) -> list[str]:
    """What kinds of values a statement stored by an earlier version still holds."""
    if not (parts := tokens(stmt)) or not _VERB_RE.match(stmt):
        return ["해석하지 못한 문장"] if stmt else []
    found, equals = [], False
    for (kind, text), kept in zip(parts, _kept(stmt, parts)):
        if kind == "space":
            if text.strip():
                found.append("주석")
            continue
        if kept != text and text != HIDDEN and (kind != "word" or equals):
            found.append({"text": "문자열", "number": "숫자"}.get(kind, "등호 뒤의 단어"))
        equals = text in ("=", ":=") or equals and text in "(-+"
    return list(dict.fromkeys(found))


def _kept(stmt: str, parts: list[tuple[str, str]]) -> list[str]:
    """For each token of a statement that the server carried out: itself, or what stands for it."""
    account, setting = bool(_ACCOUNT_RE.match(stmt)), None      # setting: how deep in parentheses the list after SET stands
    slots = _NAMES | {"SET"} | (_ACCOUNT_NAMES if account else {"ON", "TO"} if _ON_TO_RE.match(stmt) else set())
    out, depth, name, named, equals = [], 0, False, False, False      # name: one may follow; named: one just ended; equals: a value follows
    for i, (kind, text) in enumerate(parts):
        word = text.upper()
        if kind == "space":
            out.append(" ")
            continue
        if kind == "mark":
            depth += (text == "(") - (text == ")")
            name = (text == "." and named or text == "@" and (name and setting is not None or account and (name or named))
                    or text == "," and (named or depth == setting or account and depth == 0))
            named, equals = False, text in ("=", ":=") or equals and text in "(-+"
            out.append(text)
            continue
        after = next((t for k, t in parts[i + 1:i + 3] if k != "space"), "")
        calls = after == "("
        if kind == "word" and not name and word in _KEYWORDS and (not equals or word in _AFTER_EQUALS):
            if word == "SET":
                setting = depth
            elif word in ("WHERE", "ORDER", "LIMIT", "FOR"):
                setting = None
            name, named = word in slots, False
            out.append(text)
        elif kind == "word" and name and word in _PASS | {"TABLE", "USER", "ROLE"} and after not in (".", "(", "="):
            out.append(text)
        elif name and (kind == "word" and not re.fullmatch(r"\d+|0[xXbB][0-9a-fA-F]+", text) or kind == "text" and account and re.fullmatch(r"(['\"])[\w.$%:/-]*\1", text)):
            out.append(text)
            name, named = False, True
        else:
            out.append(HIDDEN if kind == "text" else text if kind == "word" and calls and not equals else "?")
            name = named = False
        equals = False
    return out
