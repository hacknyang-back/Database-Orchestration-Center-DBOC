"""MariaDB engine adapter: all MariaDB-specific knowledge (repository, packages, config keys,
status SQL, parsers) lives here so the job engine / model / UI stay engine-neutral.

Facts verified on 2026-12-07 against the live repository:
- https://dlm.mariadb.com/repo/mariadb-server/11.8/repo/ubuntu  suite jammy, latest 1:11.8.10+maria~ubu2204
- InRelease signed by "MariaDB Signing Key <signing-key@mariadb.org>",
  fingerprint 177F4010FE56CA3336300305F1656F24C74CD1D8 (shipped in dboc/assets/mariadb-keyring-2019.gpg)
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / "assets"

SUPPORTED_SERIES = {
    # series -> repo base. Only 11.8 is verified on real nodes in phase 1.
    "11.8": "https://dlm.mariadb.com/repo/mariadb-server/11.8/repo/ubuntu",
}
DEFAULT_SERIES = "11.8"

KEYRING_FILE = ASSETS / "mariadb-keyring-2019.gpg"
KEYRING_SHA256 = None  # computed lazily, recorded in plans/logs
SIGNING_KEY_FPR = "177F4010FE56CA3336300305F1656F24C74CD1D8"

REMOTE_KEYRING = "/etc/apt/keyrings/mariadb-keyring.gpg"
REMOTE_SOURCES = "/etc/apt/sources.list.d/mariadb.sources"
DBOC_CNF = "/etc/mysql/mariadb.conf.d/60-dboc.cnf"
DBOC_BACKUP_DIR = "/var/lib/dboc-backup"
PACKAGES = ["mariadb-server", "mariadb-client", "mariadb-backup"]
SERVICE = "mariadb"
DEFAULT_DATADIR = "/var/lib/mysql"

# OS matrix (design §2.1 + current dev environment). verified = real-node verified in this build.
OS_SUPPORT = {
    ("ubuntu", "22.04"): {"codename": "jammy", "verified": True},
    ("ubuntu", "24.04"): {"codename": "noble", "verified": False},
    ("ubuntu", "26.04"): {"codename": None, "verified": False},
}


def keyring_bytes() -> bytes:
    return KEYRING_FILE.read_bytes()


def keyring_sha256() -> str:
    return hashlib.sha256(keyring_bytes()).hexdigest()


def render_sources(series: str, codename: str) -> str:
    return (
        "# Managed by HackNyang DBOC — MariaDB official repository\n"
        "X-Repolib-Name: MariaDB Server (DBOC)\n"
        "Types: deb\n"
        f"URIs: {SUPPORTED_SERIES[series]}\n"
        f"Suites: {codename}\n"
        "Components: main\n"
        "Architectures: amd64 arm64\n"
        f"Signed-By: {REMOTE_KEYRING}\n"
    )


def buffer_pool_bytes(mem_kb: int) -> int:
    """~40% of RAM, at least 128 MiB, rounded down to 128 MiB chunks."""
    target = int(mem_kb * 1024 * 0.4)
    chunk = 128 * 1024 * 1024
    return max(chunk, target // chunk * chunk)


GALERA_PROVIDER = "/usr/lib/galera/libgalera_smm.so"
GALERA_PACKAGES = ("galera-4", "socat", "mariadb-backup")
GALERA_PORTS = (4567, 4568, 4444)
GALERA_GCACHE = "256M"


def render_galera_block(*, cluster_name: str, addresses: list[str], node_address: str, node_name: str,
                        wsrep_gtid_domain_id: int) -> str:
    """Galera settings (design §8.3). SST is mariadb-backup authenticated by unix_socket as the OS user that runs
    mariadbd ('mysql'@'localhost' exists with unix_socket on 10.4+), so no SST password is ever written to a file."""
    return ("\n# Galera (role: galera) — every node of one cluster carries the same file except node address/name\n"
            "wsrep_on = ON\n"
            f"wsrep_provider = {GALERA_PROVIDER}\n"
            f"wsrep_cluster_name = {cluster_name}\n"
            f"wsrep_cluster_address = gcomm://{','.join(addresses)}\n"
            f"wsrep_node_address = {node_address}\n"
            f"wsrep_node_name = {node_name}\n"
            "wsrep_sst_method = mariabackup\n"
            "wsrep_sst_auth = mysql:\n"
            f"wsrep_provider_options = \"gcache.size={GALERA_GCACHE}\"\n"
            "# GTIDs of write-sets: one domain per cluster, same server_id on every node (MariaDB docs: wsrep GTID mode);\n"
            "# gtid_domain_id above stays unique per node for non-replicated local transactions\n"
            "wsrep_gtid_mode = ON\n"
            f"wsrep_gtid_domain_id = {wsrep_gtid_domain_id}\n"
            "default_storage_engine = InnoDB\n"
            "innodb_autoinc_lock_mode = 2\n")


def render_dboc_cnf(*, bind_address: str, port: int, server_id: int, gtid_domain_id: int,
                    report_host: str, datadir: str, buffer_pool: int, role: str = "standalone",
                    galera: dict | None = None) -> str:
    """role: standalone | primary | replica | galera. Replicas start read-only and recover relay logs after a crash.
    Relay-log names are explicit so they never depend on the OS hostname. galera: kwargs of render_galera_block."""
    mib = buffer_pool // (1024 * 1024)
    repl = render_galera_block(**galera) if role == "galera" and galera else ""
    if role in ("primary", "replica"):
        repl = ("\n# Replication (role: " + role + ")\n"
                "relay_log = mariadb-relay-bin\n"
                "relay_log_recovery = ON\n"
                + ("read_only = ON\n" if role == "replica" else ""))
    return (
        "# Managed by HackNyang DBOC. Change it through DBOC jobs; DBOC rewrites this file on role changes (drift detection: not implemented yet).\n"
        "# Overrides 50-server.cnf (which binds to 127.0.0.1 by default).\n"
        "[mariadbd]\n"
        f"bind_address = {bind_address}\n"
        f"port = {port}\n"
        f"datadir = {datadir}\n"
        "skip_name_resolve = ON\n"
        "\n"
        + ("# Identity & GTID (Galera: server_id shared by all members; gtid_domain_id per node for local-only transactions;\n"
           "# replicated write-sets use wsrep_gtid_domain_id below)\n" if role == "galera" else
           "# Identity & GTID (one replication cluster = one write source = one gtid_domain_id shared by its members; server_id unique per node)\n")
        + f"server_id = {server_id}\n"
        f"gtid_domain_id = {gtid_domain_id}\n"
        + ("gtid_strict_mode = ON\n" if role != "galera" else "")
        + f"report_host = {report_host}\n"
        "\n"
        "# Binary log\n"
        "log_bin = mariadb-bin\n"
        "binlog_format = ROW\n"
        "binlog_expire_logs_seconds = 604800\n"
        "log_slave_updates = ON\n"
        "\n"
        "# InnoDB\n"
        f"innodb_buffer_pool_size = {mib}M\n"
        + repl
    )


# ---- Status / observation SQL ------------------------------------------------

STATUS_VARS = (
    "Uptime", "Threads_connected", "Threads_running", "Questions", "Aborted_connects", "Slow_queries",
    "Innodb_buffer_pool_read_requests", "Innodb_buffer_pool_reads", "Innodb_row_lock_waits",
    "Innodb_deadlocks", "Max_used_connections", "Com_select", "Com_insert", "Com_update", "Com_delete",
)
SERVER_VARS = (
    "version", "version_comment", "server_id", "datadir", "port", "bind_address", "read_only", "log_bin",
    "binlog_format", "gtid_domain_id", "gtid_strict_mode", "gtid_binlog_pos", "gtid_current_pos",
    "gtid_slave_pos", "gtid_binlog_state", "max_connections", "innodb_buffer_pool_size", "report_host", "log_slave_updates",
    "wsrep_on", "hostname", "character_set_server", "collation_server", "binlog_expire_logs_seconds",
    "wsrep_cluster_name", "wsrep_node_name", "wsrep_node_address", "wsrep_cluster_address", "wsrep_gtid_mode",
    "wsrep_gtid_domain_id", "wsrep_sst_method",
)
# Galera status read only when wsrep_on=ON (design §8.3: no Galera judgment otherwise)
WSREP_STATUS_VARS = (
    "wsrep_cluster_status", "wsrep_cluster_size", "wsrep_cluster_state_uuid", "wsrep_cluster_conf_id",
    "wsrep_local_state", "wsrep_local_state_comment", "wsrep_local_state_uuid", "wsrep_ready", "wsrep_connected",
    "wsrep_last_committed", "wsrep_flow_control_paused", "wsrep_local_cert_failures", "wsrep_local_bf_aborts",
    "wsrep_local_recv_queue", "wsrep_local_send_queue", "wsrep_incoming_addresses", "wsrep_desync_count",
    "wsrep_evs_state", "wsrep_provider_version", "wsrep_local_index", "wsrep_cluster_weight", "wsrep_gcomm_uuid",
    "wsrep_flow_control_sent", "wsrep_flow_control_recv", "wsrep_replicated", "wsrep_received",
)


def wsrep_status_sql() -> str:
    names = ",".join(f"'{n.upper()}'" for n in WSREP_STATUS_VARS)
    return f"SELECT VARIABLE_NAME, VARIABLE_VALUE FROM information_schema.GLOBAL_STATUS WHERE VARIABLE_NAME IN ({names})"


# For root's client programs on a server. The server's option files are read (root's password can stand there), but host= or protocol= in them, or MYSQL_HOST in
# the environment, must not send a job's statements to another address. Of --protocol=socket alone the client takes no notice when it is given a host.
OWN_SOCKET = "--host=localhost --protocol=socket"
# For files in the folders of the mysql account, and for its processes: root would follow a link that stands there, or signal whatever a pid file names.
AS_MYSQL = "runuser -u mysql --"
# The client takes what it is given for SQL and nothing else: no command lines of its own (\\!, source, tee), no file of this server, no going on after an error.
ONLY_SQL = "--binary-mode --local-infile=0 --skip-force"
_ASK = {"mariadb": ("dboc-port=", "printf \"USE information_schema;\\nSELECT CONCAT('dboc-port=',@@port,'.');\\n\" | "
                                  f"mariadb --batch --skip-column-names {OWN_SOCKET} $t {ONLY_SQL}"),
        "mariadb-dump": ("('PORT','", f"mariadb-dump {OWN_SOCKET} $t --single-transaction --skip-lock-tables --no-create-info --databases information_schema --tables GLOBAL_VARIABLES")}


def own_server(port: int, program: str = "mariadb", *, loading: bool = False) -> str:
    """Shell text to put before a command of `program`: go no further when its socket leads to another server of this machine (two servers, or a socket= in root's
    option files), or when that cannot be found out. The question is asked with the same program, in the same way as the command that follows, because each program
    reads its own groups of the option files. $t is what the command needs as well: the client of 11.4 and later refuses a server without TLS even on its own socket
    unless told, and a root that must use TLS cannot sign in without. The answer is marked: `table`, `verbose` or `tee` print more around it.
    `loading`: a file is being sent; the rest is read before stopping, or sending would break off. socket_reason() tells what the last lines mean."""
    mark, ask = _ASK[program]
    return (f"ask() {{ {ask}; }}; m=\"{mark}\"; for t in --skip-ssl ''; do p=$(ask 2>/dev/null </dev/null); "
            "case \"$p\" in *\"$m\"[0-9]*) p=\"${p##*\"$m\"}\"; p=\"${p%%[!0-9]*}\"; break;; *) p=;; esac; done; "
            f"[ \"$p\" = {int(port)} ] || {{ {'cat >/dev/null; ' if loading else ''}echo \"dboc-socket: ${{p:-none}}\" >&2; "
            "[ -n \"$p\" ] || for t in --skip-ssl ''; do ask 2>&1 >/dev/null </dev/null | tail -n 2 >&2; done; exit 1; }; ")


def own_id(server_id: int) -> str:
    """SQL to put first: the connection ends here on a server with another server_id. Two servers can have the same port number (a container, another address)."""
    return f"EXECUTE IMMEDIATE IF(@@server_id={int(server_id)},'DO 0',CONCAT('dboc-other-server ',@@server_id));\n"


def socket_reason(stderr: str, port: int) -> tuple[str, str] | None:
    """What own_server() or own_id() stopped for: (why, what to do). None when neither did."""
    if other := re.search(r"near 'dboc-other-server (\d+)", stderr):
        return (f"이 서버의 소켓이 이번에 설치한 DB가 아니라 포트 번호가 같은 다른 DB(server_id {other[1]})로 이어집니다. 데이터를 보내거나 받지 않았습니다",
                "root가 읽는 MariaDB 설정 파일(/root/.my.cnf, /etc/mysql)의 [client]와 [mysql]에 다른 DB의 socket=이 있으면 지우세요. 소켓이 맞다면 다른 설정 파일이 server_id를 바꾼 것입니다")
    m = re.search(r"^dboc-socket: (none|\d+)$(.*)", stderr, re.M | re.S)
    if not m:
        return None
    if m[1] != "none":
        return (f"이 서버의 소켓이 DBOC가 관리하는 DB(포트 {int(port)})가 아니라 포트 {m[1]}의 DB로 이어집니다. 데이터를 보내거나 받지 않았습니다",
                "root가 읽는 MariaDB 설정 파일(/root/.my.cnf, /etc/mysql)의 [client]에 이 DB의 소켓을 socket=으로 적고, [mysql]이나 [mysqldump]에 다른 socket=이 있으면 지우세요. "
                "소켓이 맞다면 DBOC에 등록한 포트가 이 DB의 port 값과 다른 것입니다(extra_port 등)")
    return (f"이 서버의 소켓이 DBOC가 관리하는 DB(포트 {int(port)})로 이어지는지 확인하지 못해 멈췄습니다. 데이터를 보내거나 받지 않았습니다",
            "root가 소켓으로 이 DB에 로그인할 수 있어야 합니다. MariaDB 설정 파일(/root/.my.cnf, /etc/mysql)의 [client], [mysql], [mysqldump]에 로그인을 막거나 출력을 바꾸는 설정이 있는지 보세요"
            + (f". 프로그램이 남긴 말: {m[2].strip()[-300:]}" if m[2].strip() else ""))


def status_sql() -> str:
    names = ",".join(f"'{n}'" for n in STATUS_VARS)
    return f"SELECT VARIABLE_NAME, VARIABLE_VALUE FROM information_schema.GLOBAL_STATUS WHERE VARIABLE_NAME IN ({names.upper()})"


def variables_sql() -> str:
    names = ",".join(f"'{n.upper()}'" for n in SERVER_VARS)
    return f"SELECT VARIABLE_NAME, VARIABLE_VALUE FROM information_schema.GLOBAL_VARIABLES WHERE VARIABLE_NAME IN ({names})"


def parse_kv_tsv(text: str) -> dict[str, str]:
    """Parse `mariadb --batch --skip-column-names` output of two columns."""
    out = {}
    for line in text.splitlines():
        if "\t" in line:
            k, v = line.split("\t", 1)
            out[k.strip()] = v
    return out


def native_password_hash(password: str) -> str:
    """mysql_native_password hash ('*' + HEX(SHA1(SHA1(pw)))). Lets DBOC create accounts with
    IDENTIFIED BY PASSWORD '<hash>' so the plaintext never reaches the node, its logs or binlog."""
    import hashlib
    return "*" + hashlib.sha1(hashlib.sha1(password.encode()).digest()).hexdigest().upper()


def sql_quote(value: str) -> str:
    """Quote a string literal for MariaDB (used only for values DBOC generated or validated)."""
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'").replace("\0", "\\0") + "'"


def validate_ident_host(host: str) -> str:
    import ipaddress
    ipaddress.ip_address(host)  # account host restrictions are always literal IPs (skip_name_resolve)
    return host


# ---- GTID helpers (MariaDB GTID = domain-server-seq; positions are comma lists, one per domain) ----

def parse_gtid_pos(pos: str | None) -> dict[int, tuple[int, int]]:
    """'1-1001-23,2-1002-5' -> {1: (1001, 23), 2: (1002, 5)}. Empty/None -> {}."""
    out: dict[int, tuple[int, int]] = {}
    for part in (pos or "").replace(" ", "").split(","):
        if not part:
            continue
        d, srv, seq = part.split("-")
        out[int(d)] = (int(srv), int(seq))
    return out


def gtid_behind(source_pos: str | None, replica_pos: str | None) -> int | None:
    """Transactions the replica still lacks, summed over the source's domains. None if not comparable."""
    src, rep = parse_gtid_pos(source_pos), parse_gtid_pos(replica_pos)
    if not src:
        return None
    total = 0
    for dom, (_, seq) in src.items():
        total += max(0, seq - rep.get(dom, (0, 0))[1])
    return total


def gtid_ahead(candidate_pos: str | None, other_pos: str | None) -> bool:
    """True when candidate >= other in every domain other has."""
    c, o = parse_gtid_pos(candidate_pos), parse_gtid_pos(other_pos)
    return all(c.get(d, (0, -1))[1] >= seq for d, (_, seq) in o.items())


def parse_gtid_state(state: str | None) -> dict[tuple[int, int], int]:
    """gtid_binlog_state: last seq per (domain, server_id) — unlike gtid_binlog_pos it keeps every server."""
    out: dict[tuple[int, int], int] = {}
    for part in (state or "").replace(" ", "").split(","):
        if part:
            d, srv, seq = (int(x) for x in part.split("-"))
            out[(d, srv)] = max(seq, out.get((d, srv), -1))
    return out


def errant_gtids(node_state: str | None, own_server_id: int, primary_state: str | None) -> list[str]:
    """GTIDs a replica wrote itself (server_id == its own) that the primary never received.
    Compared on gtid_binlog_state, so a later replicated event cannot hide an earlier local write.
    A read-only replica should have none; a hit means local writes (READ ONLY ADMIN bypass, sql_log_bin=1
    maintenance, ...) and promoting or repointing it can diverge data."""
    prim = parse_gtid_state(primary_state)
    return [f"{d}-{srv}-{seq}" for (d, srv), seq in parse_gtid_state(node_state).items()
            if srv == own_server_id and prim.get((d, srv), -1) < seq]


SEED_EXCLUDE = ("mysql", "information_schema", "performance_schema", "sys")
SYSTEM_USERS = ("root", "mariadb.sys", "mysql", "dboc_admin", "dboc_monitor", "dboc_repl", "")
REPL_USER = "dboc_repl"


def change_master_sql(*, host: str, port: int, password: str | None, ssl: bool = True) -> str:
    """CHANGE MASTER for GTID replication. Password travels on stdin/the SQL session only; logs are redacted.
    (MariaDB itself stores it in master.info on the replica — a documented MariaDB property.)
    password None: the account that the channel has already stays."""
    import ipaddress
    ipaddress.ip_address(host)
    return (f"CHANGE MASTER TO MASTER_HOST={sql_quote(host)}, MASTER_PORT={int(port)}, "
            + ("" if password is None else f"MASTER_USER={sql_quote(REPL_USER)}, MASTER_PASSWORD={sql_quote(password)}, ") +
            f"MASTER_USE_GTID=slave_pos, MASTER_CONNECT_RETRY=5"
            + (", MASTER_SSL=1" if ssl else ""))


# ---- identifiers -------------------------------------------------------------------------------
import re as _re2
SAFE_DB_RE = _re2.compile(r"^[A-Za-z0-9_$]{1,64}$")


def ident(name: str) -> str:
    """Backtick-quote one identifier (` doubled), never trusting names read back from a server."""
    if "\0" in name:
        raise ValueError("NUL in identifier")
    return "`" + name.replace("`", "``") + "`"


def qualified(schema: str, table: str) -> str:
    return f"{ident(schema)}.{ident(table)}"


def safe_db_name(name: str) -> str:
    """Databases DBOC backs up/restores: plain names only (also used as file names)."""
    if not SAFE_DB_RE.match(name or ""):
        raise ValueError(f"지원하지 않는 데이터베이스 이름: {name!r} (영문/숫자/_/$ 만)")
    return name
