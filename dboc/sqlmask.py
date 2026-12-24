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


_SECRET_RE = re.compile(r"passw|identified|credential|sst_auth|://", re.I)
_HASH_RE = re.compile(r"(['\"])\*[0-9A-F]{40}\1", re.I)
_URL_RE = re.compile(r"://[^/@\s]*:[^/@\s]+@")
_SETTINGS_RE = re.compile(r"monitor_password|cluster_password|admin_credentials", re.I)          # of ProxySQL: the name is a text, the value stands elsewhere


def carries_password(stmt: str) -> bool:
    """A password stands in it as it is: that of an account, of replication, of a setting. In doubt, yes. A hash is none, and a value in a column with
    another name cannot be known. For the decision whether a server that nobody vouches for may see it."""
    if not _SECRET_RE.search(stmt):
        return False
    if (parts := tokens(stmt)) is None:
        return True
    if any(k == "space" and _SECRET_RE.search(t) for k, t in parts):        # /*! ... */ is carried out
        return True
    parts = [(k, t) for k, t in parts if k != "space"]
    words = [t.upper().strip("`") for _, t in parts] + [""] * 4
    for i, (kind, text) in enumerate(parts):
        word, value = words[i], i + 1
        if kind == "text":
            if _URL_RE.search(text) or _SETTINGS_RE.search(text) or _SECRET_RE.search(text) and carries_password(text[1:-1]):      # EXECUTE IMMEDIATE '...'
                return True
        if kind != "word":
            continue
        if word == "IDENTIFIED" and words[i + 1] == "BY" and words[i + 2] != "PASSWORD":
            return True
        if not re.search(r"PASSW|CREDENTIAL|SST_AUTH", word):
            continue
        if words[value] == "(" and not (parts[i + 2:] and parts[i + 2][0] == "word" and words[i + 3] in (")", ",")):       # PASSWORD('...'), not a list of columns
            return True
        if word == "PASSWORD" and words[value] == "FOR":        # SET PASSWORD FOR name@host = '...'
            value = next((j for j in range(value, min(value + 8, len(parts))) if words[j] in ("=", ":=")), value)
        while words[value] in ("=", ":", ":="):
            value += 1
        if value < len(parts) and (parts[value][0] == "text" and not _HASH_RE.fullmatch(parts[value][1]) or words[value:value + 2] == ["%", "S"]):       # %s: filled in later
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
