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
# Another reading than the one above: it never gives up, and what MariaDB carries out of a comment (/*! */) counts. Each alternative ends for certain, so it
# is linear. In doubt a statement is refused: that costs a person a look at the certificate, and the opposite costs a password.
_LEX = r"""(?P<space>[ \t\r\n\f\v]+ | /\*(?!M?!).*?(?:\*/|\Z) | (?:\#|--(?=[\x00-\x20]|\Z))[^\n]* | /\*M?!\d* | \*/)
    | (?P<text>%s)
    | (?P<word>`(?:[^`]+|``)*(?:`|\Z) | [\w$]+)
    | (?P<mark>:=|<=>|<>|!=|<=|>=|.)"""
_LEX_RE = re.compile(_LEX % r"""'(?:[^'\\]+|\\.|'')*(?:'|\\?\Z) | "(?:[^"\\]+|\\.|"")*(?:"|\\?\Z)""", re.S | re.X)
_LEX_PLAIN_RE = re.compile(_LEX % r"""'(?:[^']+|'')*(?:'|\Z) | "(?:[^"]+|"")*(?:"|\Z)""", re.S | re.X)       # sql_mode NO_BACKSLASH_ESCAPES
_KEY_RE = re.compile(r"passw|passphrase|passcode|(?:^|_)pass\d*(?:_|$)|pwd|(?:^|_)pw\d*(?:_|$)|credential|sst_auth|authentication_string|비밀번호|비번|암호", re.I)
# what follows the word tells that it is a fact about the password
_ABOUT_RE = re.compile(r"(?:_(?:expired?|expires|expiry|expiration|lifetime|required|resets?|changed|updated|created|modified|at|on|date|time|count|errors?|attempts?|policy|length|len|"
                       r"min|max|validation|version|algorithm|algo|enabled|failures|token|days?|age))+$", re.I)
_PLUGINS = frozenset("MYSQL_NATIVE_PASSWORD MYSQL_OLD_PASSWORD MYSQL_CLEAR_PASSWORD CACHING_SHA2_PASSWORD SHA256_PASSWORD".split())
_HASH_RE = re.compile(r"\*[0-9A-F]{40}|\$\w{1,8}\$.{20,}|\$\w{1,3}\$(?:\d\d\$)?%", re.I | re.S)       # of MariaDB, of an application (bcrypt and the like), a pattern for these
_NAME_RE = re.compile(r"[\w$%.\-]{1,80}")                                               # a text that can be the name of a setting, or a pattern for one
_VALUE_RE = re.compile(r"(?:^|_)(?:value|val|priv)$", re.I)                             # the name of the setting stands elsewhere in the statement
_HINT_RE = re.compile(r"pass|identified|credential|sst_auth|pwd", re.I)
_MAY_RE = re.compile(r"pass|pwd|pw\d*(?![a-z])|identified|credential|sst_auth|authentication_string|://|비밀번호|비번|암호|servers|global_priv|sql_users", re.I)
_SIGN_IN_RE = re.compile(r"identified\s+(?:by|via|with)\b|set\s+password|master_password", re.I)
_COMPARES = frozenset(("=", ":=", "<=>", "<>", "!=", "<", ">", "<=", ">=", "LIKE"))
_BEFORE_NAME = frozenset(("", ",", "(", "&", "|", "!", "SET", "WHERE", "AND", "OR", "XOR", "NOT", "ON", "HAVING", "WHEN", "BY", "SELECT", "UPDATE", "IF"))
_AFTER_VALUE = frozenset(("", ",", ")", ";", "&", "|", "AND", "OR", "XOR", "WHERE", "THEN", "ORDER", "GROUP", "LIMIT", "HAVING", "UNION", "ON", "FOR", "RETURNING", "AS"))
_NO_TEXT = frozenset("NULL DEFAULT ON OFF TRUE FALSE".split())
_FOREIGN = frozenset("SPIDER FEDERATED CONNECT".split())                                    # tables that sign in somewhere else
_COMMENT_KEY_RE = re.compile(r"(?:passw\w*|pwd)\s*[\"'=:]", re.I)


def _is_key(name: str) -> bool:
    """password, userPassword, monitor_password, user_pass; not password_expired."""
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)
    return bool(_KEY_RE.search(name)) and not _ABOUT_RE.search(name) and name.upper() not in _PLUGINS


def _login_in(url: str, strict: bool) -> bool:
    """scheme://user:password@host. strict: as an address has to be written; otherwise whatever the password consists of."""
    if not strict:
        start = url.find("://")
        return start >= 0 and 0 <= url.find(":", start + 3) < url.rfind("@")
    return any(0 <= (login := re.match(r"[^\s/'\"]*", rest)[0]).find(":") < login.rfind("@") for rest in url.split("://")[1:])


def carries_password(stmt: str) -> bool:
    """A password stands in it as it is: of an account, of replication, of a linked server, in a setting, in a column that is called so. A hash is none.
    What it cannot know: a value in a column with another name, and prose. For the decision whether a server that nobody vouches for may see it."""
    if not _MAY_RE.search(stmt):
        return False
    if _carries([(m.lastgroup, m.group()) for m in _LEX_RE.finditer(stmt)]):
        return True
    if not re.search(r"\\['\"]", stmt):
        return False
    other = [(m.lastgroup, m.group()) for m in _LEX_PLAIN_RE.finditer(stmt)]          # sql_mode decides where a text ends; only one that ends can be meant
    return all(len(t) > 1 and t[0] == t[-1] for k, t in other if k == "text") and _carries(other)


def _carries(parts: list[tuple[str, str]]) -> bool:
    parts = [p for p in parts if p[0] != "space"]
    words = [t.strip("`").upper() if k == "word" else t if k == "mark" else "'" for k, t in parts] + [""] * 4       # [-1] is "" too
    seen = frozenset(words)
    texts = [t[1:-1] for k, t in parts if k == "text"]
    if any(_login_in(t, True) for t in texts):
        return True
    if ("IMMEDIATE" in seen or "PREPARE" in seen) and any(map(_HINT_RE.search, texts)):       # a statement in a text, perhaps in pieces
        return True
    if "SET" in seen and any(map(_SIGN_IN_RE.search, texts)):                                 # the same, by way of a variable
        return True
    if "TABLE" in seen and (seen & _FOREIGN or any(w in ("CONNECTION", "OPTION_LIST") and words[i + 1] in ("=", "'") for i, w in enumerate(words[:-4]))) and any(_login_in(t, False) or _HINT_RE.search(t) for t in texts):
        return True

    keys: set[int] = set()              # where a password is named
    values: set[int] = set()            # texts that do not belong to something else for certain
    free = _belonging_elsewhere(parts, words)
    begins_set = words[0] == "SET"
    for i, (kind, text) in enumerate(parts):
        word, after = words[i], words[i + 1]
        if kind == "word" and word == "IDENTIFIED" and after in ("BY", "VIA", "WITH") and text[0] != "`":
            if _signs_in(parts, words, i + 1):
                return True
        elif kind == "word" and text[:2] in ("0x", "0X") and len(text) > 2:
            if i not in free:
                values.add(i)
        elif kind == "word":
            if not (_is_key(text.strip("`")) or after == "(" and _called(words, i) and _KEY_RE.search(text) and word not in _PLUGINS):
                continue
            if word == "PASSWORD" and words[i - 1] == "BY":             # IDENTIFIED BY PASSWORD: seen to above
                continue
            keys.add(i)
            if after in ("=", ":="):
                kind2, text2 = parts[i + 2] if i + 2 < len(parts) else ("", "")
                if words[i + 2:i + 4] == ["%", "S"] or kind2 == "word" and text2.isdigit() and len(text2) > 3:         # filled in later; a number
                    return True
                if begins_set and kind2 == "word" and words[i + 2] not in _NO_TEXT and words[i + 3] != "(" and words[i + 3] != ".":       # a text without quotes
                    return True
        elif kind == "text":
            body = text[1:-1]
            if _NAME_RE.fullmatch(body) and _is_key(body.strip("%")):       # the name of a setting, or of a column (sql_mode ANSI_QUOTES)
                keys.add(i)
            if body and i not in free and not _HASH_RE.fullmatch(body):
                values.add(i)
        elif text == "%" and after == "S" and words[i - 1] == "=" and _VALUE_RE.search(words[i - 2]):         # SET variable_value=%s
            values.add(i)
    if keys and values and len(keys | values) > 1:
        return True
    return bool(values) and _row_of_accounts(words, texts)


def _called(words: list[str], i: int) -> bool:
    """CALL a.reset_password(...)"""
    while words[i - 1] == "." and i >= 2:
        i -= 2
    return words[i - 1] == "CALL"


def _signs_in(parts, words, i: int) -> bool:
    """i: BY, VIA or WITH after IDENTIFIED. Only what is known to be no password is none."""
    while True:
        if words[i] == "BY":
            if words[i + 1] == "PASSWORD":
                i += 1
                return i + 1 < len(parts) and not (parts[i + 1][0] == "text" and _HASH_RE.fullmatch(parts[i + 1][1][1:-1]))
            return i + 1 < len(parts) and parts[i + 1][1] not in ("''", '""')
        plugin = parts[i + 1][1].strip("`'\"").upper() if i + 1 < len(parts) else ""
        i += 2
        if words[i] == "BY":
            continue
        if words[i] in ("USING", "AS"):
            if i + 1 >= len(parts):
                return False
            kind, text = parts[i + 1]
            text = text[1:-1]
            if kind != "text" or text not in ("", "invalid") and not (
                    plugin in ("PAM", "GSSAPI", "UNIX_SOCKET", "NAMED_PIPE") or _HASH_RE.fullmatch(text)
                    or plugin == "ED25519" and re.fullmatch(r"[A-Za-z0-9+/]{43}", text) or plugin == "PARSEC" and re.fullmatch(r"P\d.{20,}", text, re.S)):
                return True
            i += 2
        if words[i] != "OR":
            return False


def _belonging_elsewhere(parts, words) -> set[int]:
    """Texts that are for certain the value of something else than a password: name='kim', name IN ('a', 'b'), 'user'@'host', a comment, and in
    INSERT INTO t (name, password) VALUES ('kim', ...) what stands in the other columns."""
    free: set[int] = set()

    def other(i: int) -> bool:          # words[i] ends the name of something else, which stands where a condition or an assignment begins
        if i < 0 or parts[i][0] != "word" or words[i] in _BEFORE_NAME or _KEY_RE.search(words[i]) or _VALUE_RE.search(words[i]):
            return False
        while i >= 2 and words[i - 1] == "." and parts[i - 2][0] == "word":
            i -= 2
        return i == 0 or words[i - 1] in _BEFORE_NAME

    for i, (kind, text) in enumerate(parts):
        if kind not in ("text", "word"):
            continue
        if kind == "word":
            if words[i] == "IN" and words[i + 1] == "(" and other(i - 1 - (words[i - 1] == "NOT")) or words[i] in ("ENUM", "SET") and words[i + 1] == "(" and "TABLE" in words[:6]:
                j = i + 2
                while j < len(parts) and parts[j][0] == "text" and words[j + 1] in (",", ")"):
                    free.add(j)
                    j += 2
            if text[:2] not in ("0x", "0X"):
                continue
        before = words[i - 1] if i else ""
        if "@" in (before, words[i + 1]) or before in ("USER", "FOR", "TO") or words[i + 1] == "IDENTIFIED":
            free.add(i)
        elif before == "COMMENT" or before == "=" and words[i - 2] == "COMMENT":
            if not _COMMENT_KEY_RE.search(text):
                free.add(i)
        elif before in _COMPARES and words[i + 1] in _AFTER_VALUE and other(i - 2 - (words[i - 2] == "NOT")):
            free.add(i)

    if "TRIGGER" in words[:8] or "PROCEDURE" in words[:8]:
        return free
    for i, word in enumerate(words):
        if word in ("INSERT", "REPLACE") and words[i + 1] != "(":
            _other_columns(parts, words, i + 1, free)
            break
    return free


def _other_columns(parts, words, i: int, free: set[int]) -> None:
    while words[i] in ("LOW_PRIORITY", "DELAYED", "HIGH_PRIORITY", "IGNORE", "INTO"):
        i += 1
    i += 1
    while words[i] == ".":
        i += 2
    if words[i] != "(":
        return
    named = []
    while words[i] in ("(", ",") and i + 1 < len(parts) and parts[i + 1][0] == "word":
        named.append(bool(_KEY_RE.search(words[i + 1]) or _VALUE_RE.search(words[i + 1])))
        i += 2
    if words[i] != ")" or words[i + 1] not in ("VALUES", "VALUE"):
        return
    depth = at = 0
    for j in range(i + 2, len(parts)):
        word = words[j]
        if word == "(":
            depth += 1
            at = at if depth > 1 else 0
        elif word == ")":
            depth -= 1
        elif depth == 0 and word != ",":
            return
        elif word == "," and depth == 1:
            at += 1
        elif depth == 1 and words[j - 1] in ("(", ",") and words[j + 1] in (",", ")") and at < len(named) and not named[at]:
            free.add(j)


def _row_of_accounts(words, texts) -> bool:
    """INSERT INTO mysql.servers VALUES (...): a password can stand there although no word says so."""
    if not any(w in ("INSERT", "REPLACE", "UPDATE") for w in words[:12]):
        return False
    for i, word in enumerate(words):
        if word in ("MYSQL_USERS", "PGSQL_USERS", "GLOBAL_PRIV", "SERVERS") or word == "USER" and words[i - 1] == "." and words[i - 2] == "MYSQL":
            whole = words[i + 1] in ("VALUES", "VALUE", "SELECT") or words[i + 1:i + 3] == ["(", "SELECT"]
            if word == "SERVERS" and words[i - 1] == "." and words[i - 2] != "MYSQL" or word == "SERVERS" and words[i - 1] != "." and words.count(",") < 8:
                continue                # a table of an application
            if whole or word == "GLOBAL_PRIV" and "PRIV" in words:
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
