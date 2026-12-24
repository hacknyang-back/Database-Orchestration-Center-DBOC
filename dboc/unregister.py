"""Unregister (forget) servers, clusters and access layers: Controller metadata only.

Nothing here touches a remote server. Order is fixed by the references between tables:
    access layer (ProxySQL)  ->  cluster  ->  server
A step that would leave a dangling reference is refused with Blocked (HTTP 409) instead of failing on a foreign key.

Kept on purpose: jobs, job steps/logs, audit log, events, backup records (and files), SSH credentials.
Removed: the object, what only exists because of it (members, links, instances, backup policy, host state history,
latest observations/metrics) and the encrypted secrets that belong to exactly that scope.

SQLite reuses the id of a deleted row, and DBOC names its secrets by id (`proxy:<layer id>:*`, `cluster:<cluster id>:*`)
and its events by scope (`proxy:<id>`, `cluster:<id>`). So the secrets of the removed scope are deleted (a later object
with the same id must never inherit them) and the kept events are re-scoped to `retired:<scope>` (they stay in the
timeline but no longer attach to a new object that gets the same id).
"""
import functools
import re
import sqlite3
import time

from .db import jloads

ACTIVE = "('awaiting-approval','queued','running','verifying')"


class Blocked(Exception):
    """The request cannot be carried out in the current state (HTTP 409)."""

    def __init__(self, message: str, reasons: list[str] | None = None):
        super().__init__(message)
        self.reasons = reasons or []


def _cannot(imp: dict) -> Blocked:
    return Blocked(f"지금은 {imp['name']}을(를) 등록 해제할 수 없습니다", imp["blockers"])


def _guard(fn):
    """A foreign key this module does not know about must end as Blocked (409), never as a 500."""
    @functools.wraps(fn)
    def run(*a, **k):
        try:
            return fn(*a, **k)
        except sqlite3.IntegrityError as e:
            raise Blocked("다른 등록 정보가 이 대상을 참조하고 있어 해제할 수 없습니다. 아무것도 지워지지 않았습니다.", [str(e)]) from e
    return run


def _n(db, sql: str, args: tuple = ()) -> int:
    r = db.one(sql, args)
    return int(next(iter(r.values()))) if r else 0


def _job_ids(db, sql: str, args: tuple) -> list[int]:
    return [r["id"] for r in db.all(sql, args)]


def _active_jobs(db) -> list[str]:
    """Blockers for ANY unfinished job, not only jobs of the object. A plan waiting for approval (or a queued job) carries
    ids in its parameters, and SQLite hands a freed id to the next row: applied later it would act on a different server."""
    ids = _job_ids(db, f"SELECT id FROM jobs WHERE status IN {ACTIVE} ORDER BY id", ())
    if not ids:
        return []
    return ["진행 중이거나 승인 대기 중인 작업이 있습니다: " + ", ".join(f"#{i}" for i in ids[:6]) + (" 외" if len(ids) > 6 else "") +
            " — 끝나거나 취소한 뒤 다시 시도하세요. (계획은 대상의 번호를 들고 있어, 지운 번호를 다른 대상이 받으면 그 대상에 적용될 수 있습니다.)"]


def _items(*rows) -> list[dict]:
    return [{"label": l, "count": c} for l, c in rows if c]


def _refs(db, prefix: str) -> list[str]:
    """Secret refs that start with prefix (checked in Python, so '_' and '%' in a prefix never act as wildcards)."""
    return [r["ref"] for r in db.all("SELECT ref FROM secrets WHERE ref >= ? AND ref < ?", (prefix, prefix + "\U0010ffff"))
            if r["ref"].startswith(prefix)]


def _shared(db, ref: str, own_service_ids: list[int]) -> bool:
    """True when a service outside the removed set uses the same secret ref (then it is not ours to delete)."""
    marks = ",".join("?" * len(own_service_ids)) or "NULL"
    return bool(db.one(f"SELECT 1 AS x FROM services WHERE (monitor_secret_ref=? OR admin_secret_ref=?) AND id NOT IN ({marks})",
                       (ref, ref, *own_service_ids)))


# ---- access layer ------------------------------------------------------------------------------------------

def layer_impact(db, layer_id: int) -> dict:
    l = db.one("SELECT * FROM proxy_layers WHERE id=?", (layer_id,))
    if not l:
        raise LookupError("접속 계층 없음")
    cl = db.one("SELECT name FROM clusters WHERE id=?", (l["cluster_id"],))
    inst = db.all("SELECT i.id, i.host_id, h.name AS host_name FROM proxy_instances i JOIN hosts h ON h.id=i.host_id "
                  "WHERE i.layer_id=?", (layer_id,))
    blockers = _active_jobs(db)
    refs = _refs(db, f"proxy:{layer_id}:")
    return {
        "kind": "proxy", "id": layer_id, "name": l["name"], "blockers": blockers,
        "removes": _items(("접속 계층 등록 정보", 1), ("ProxySQL 인스턴스 등록(서버 " + ", ".join(i["host_name"] for i in inst) + ")", len(inst)),
                          ("저장된 ProxySQL 관리·모니터·앱 사용자 비밀(암호화)", len(refs))),
        "keeps": _items(("작업 기록", _n(db, "SELECT count(*) n FROM jobs WHERE json_extract(params_json,'$.layer_id')=?", (layer_id,))),
                        ("이벤트(타임라인에 '해제됨'으로 남음)", _n(db, "SELECT count(*) n FROM events WHERE scope=?", (f"proxy:{layer_id}",))),
                        ("감사 로그", _n(db, "SELECT count(*) n FROM audit_log"))),
        "remote": ["각 서버의 ProxySQL 서비스·설정·표식 파일은 그대로입니다(계속 실행되며 앱 접속도 계속 받습니다).",
                   f"DB 노드와 클러스터 '{cl['name'] if cl else '?'}'는 그대로입니다."],
        "limits": ["해제하면 DBOC는 이 ProxySQL을 더 이상 관측·구성하지 않고 앱 접속 경로도 보지 않습니다. 앱은 ProxySQL을 계속 통해 접속합니다.",
                   "다시 등록해도 관리 모드가 자동으로 복원되지 않습니다. 접속 계층을 새로 구축해야 하며, 노드의 표식에 적힌 이름과 다른 이름으로는 거부됩니다.",
                   "삭제된 관리 비밀 사본은 복구할 수 없습니다(해제 전 Controller 백업에서만 복원)."],
    }


@_guard
def forget_layer(db, layer_id: int, confirm: str, actor: str) -> dict:
    imp = layer_impact(db, layer_id)
    if confirm != imp["name"]:
        raise Blocked("확인을 위해 접속 계층 이름을 정확히 입력하세요")
    if imp["blockers"]:
        raise _cannot(imp)
    with db.transaction() as tx:
        imp = layer_impact(tx, layer_id)                  # again inside the write lock: nothing changed since the check
        if imp["blockers"]:
            raise _cannot(imp)
        refs = _refs(tx, f"proxy:{layer_id}:")
        for r in refs:
            tx.execute("DELETE FROM secrets WHERE ref=?", (r,))
        tx.execute("UPDATE events SET scope=? WHERE scope=?", (f"retired:proxy:{layer_id}", f"proxy:{layer_id}"))
        tx.execute("DELETE FROM server_certs WHERE EXISTS (SELECT 1 FROM proxy_instances i WHERE i.layer_id=? AND i.host_id=server_certs.host_id "
                   "AND server_certs.port IN (i.port, i.admin_port))", (layer_id,))
        tx.execute("DELETE FROM proxy_layers WHERE id=?", (layer_id,))          # proxy_instances go with it (ON DELETE CASCADE)
        tx.audit(actor, "proxy.forget", imp["name"], "메타데이터·저장된 ProxySQL 비밀 삭제. 원격 ProxySQL·DB는 변경하지 않음")
    return {"ok": True, "secrets_removed": len(refs)}


# ---- cluster ----------------------------------------------------------------------------------------------

def cluster_impact(db, cluster_id: int) -> dict:
    c = db.one("SELECT * FROM clusters WHERE id=?", (cluster_id,))
    if not c:
        raise LookupError("클러스터 없음")
    svcs = db.all("SELECT s.*, h.name AS host_name FROM services s JOIN hosts h ON h.id=s.host_id WHERE s.cluster_id=? ORDER BY s.id", (cluster_id,))
    sids = [s["id"] for s in svcs]
    layers = [r["name"] for r in db.all("SELECT name FROM proxy_layers WHERE cluster_id=? ORDER BY id", (cluster_id,))]
    blockers = []
    if layers:
        blockers.append("이 클러스터 앞에 접속 계층(ProxySQL) " + ", ".join(f"'{n}'" for n in layers) +
                        "이(가) 있습니다 — 앱 접속 경로가 걸려 있어 먼저 접속 계층을 등록 해제해야 합니다.")
    blockers += _active_jobs(db)
    refs = {r for s in svcs for r in (s["monitor_secret_ref"], s["admin_secret_ref"]) if r and not _shared(db, r, sids)}
    refs |= set(_refs(db, f"cluster:{cluster_id}:"))
    bk = db.one("SELECT count(*) n, COALESCE(sum(size),0) b FROM backups WHERE cluster_id=?", (cluster_id,))
    return {
        "kind": "cluster", "id": cluster_id, "name": c["name"], "blockers": blockers,
        "removes": _items(("클러스터 등록 정보", 1), ("MariaDB 서비스 등록(서버 " + ", ".join(s["host_name"] for s in svcs) + ")", len(svcs)),
                          ("고정한 DB 인증서 지문", sum(_n(db, "SELECT count(*) n FROM server_certs WHERE host_id=? AND port=?", (s["host_id"], s["port"])) for s in svcs)),
                          ("복제 링크 기록", _n(db, "SELECT count(*) n FROM replication_links WHERE cluster_id=?", (cluster_id,))),
                          ("예약 백업 정책(이 정책이 만든 백업은 정책에서 분리되어 자동 정리 대상이 아님)", _n(db, "SELECT count(*) n FROM backup_policies WHERE cluster_id=?", (cluster_id,))),
                          ("저장된 DB 관리·모니터·복제 계정 비밀(암호화)", len(refs))),
        "keeps": _items(("작업 기록(클러스터 연결만 비워짐)", _n(db, "SELECT count(*) n FROM jobs WHERE cluster_id=?", (cluster_id,))),
                        (f"백업 기록 — 파일 {bk['b']:,} 바이트는 Controller에 그대로, 클러스터 연결만 비워짐", bk["n"]),
                        ("이벤트(타임라인에 '해제됨'으로 남음)", _n(db, "SELECT count(*) n FROM events WHERE scope=?", (f"cluster:{cluster_id}",))),
                        ("감사 로그", _n(db, "SELECT count(*) n FROM audit_log"))),
        "remote": ["원격 MariaDB 서비스·데이터·복제 설정·DB 계정(dboc_admin 등)·배포 표식은 그대로입니다.",
                   "서버(호스트) 등록은 남습니다. 서버를 지우려면 클러스터 해제 뒤에 따로 해제합니다."],
        "limits": ["다시 등록해도 관리 모드가 자동으로 복원되지 않습니다. 가져오기(관찰 전용)로만 다시 볼 수 있고, DBOC가 구축했다는 표식이 있는 노드를 다시 관리 대상으로 되돌리는 기능은 없습니다.",
                   "예약 백업 정책은 삭제되어 보관 개수 정리도 멈춥니다. 클러스터가 없는 백업은 복원·검증할 수 없습니다.",
                   "삭제된 DB 계정 비밀번호 사본은 복구할 수 없습니다(해제 전 Controller 백업에서만 복원)."],
    }


@_guard
def forget_cluster(db, cluster_id: int, confirm: str, actor: str) -> dict:
    imp = cluster_impact(db, cluster_id)
    if confirm != imp["name"]:
        raise Blocked("확인을 위해 클러스터 이름을 정확히 입력하세요")
    if imp["blockers"]:
        raise _cannot(imp)
    with db.transaction() as tx:
        imp = cluster_impact(tx, cluster_id)
        if imp["blockers"]:
            raise _cannot(imp)
        svcs = tx.all("SELECT * FROM services WHERE cluster_id=?", (cluster_id,))
        sids = [s["id"] for s in svcs]
        # remember which deployments this cluster came from: a deploy job that carries the same deployment_uuid must never
        # be replayed (retry, approve, re-plan) to rebuild or re-attach what was unregistered
        cl = tx.one("SELECT desired_json FROM clusters WHERE id=?", (cluster_id,))
        uuids = {(jloads(x, {}) or {}).get("deployment_uuid") for x in [cl["desired_json"] if cl else None] + [s["desired_json"] for s in svcs]}
        for r in (s["monitor_secret_ref"] for s in svcs):
            m = re.match(r"^db:([0-9a-f-]{36}):", r or "")
            uuids.add(m.group(1) if m else None)
        for u in sorted(x for x in uuids if isinstance(x, str) and x):
            tx.execute("INSERT OR IGNORE INTO retired_deployments(deployment_uuid, retired_at) VALUES (?,?)", (u, time.time()))
        refs = {r for s in svcs for r in (s["monitor_secret_ref"], s["admin_secret_ref"]) if r and not _shared(tx, r, sids)}
        refs |= set(_refs(tx, f"cluster:{cluster_id}:"))
        for r in sorted(refs):
            tx.execute("DELETE FROM secrets WHERE ref=?", (r,))
        for s in svcs:
            tx.execute("DELETE FROM observations WHERE host_id=?", (s["host_id"],))
            tx.execute("DELETE FROM server_certs WHERE host_id=? AND port=?", (s["host_id"], s["port"]))
        tx.execute("UPDATE jobs SET cluster_id=NULL WHERE cluster_id=?", (cluster_id,))
        # policy_id is a plain number: a policy created later may get the same id and must not adopt (and prune) these files
        tx.execute("UPDATE backups SET service_id=NULL, policy_id=NULL WHERE cluster_id=?", (cluster_id,))
        tx.execute("UPDATE events SET scope=? WHERE scope=?", (f"retired:cluster:{cluster_id}", f"cluster:{cluster_id}"))
        tx.execute("DELETE FROM replication_links WHERE cluster_id=?", (cluster_id,))      # before the services they point at
        tx.execute("DELETE FROM services WHERE cluster_id=?", (cluster_id,))
        tx.execute("DELETE FROM clusters WHERE id=?", (cluster_id,))                       # policies cascade, backups.cluster_id -> NULL
        tx.audit(actor, "cluster.forget", imp["name"], "메타데이터·저장된 DB 자격 증명 삭제. 원격 MariaDB·계정·데이터는 변경하지 않음")
    return {"ok": True, "host_ids": [s["host_id"] for s in svcs], "service_ids": [s["id"] for s in svcs], "secrets_removed": len(refs)}


# ---- server -----------------------------------------------------------------------------------------------

def host_impact(db, host_id: int) -> dict:
    h = db.one("SELECT * FROM hosts WHERE id=?", (host_id,))
    if not h:
        raise LookupError("서버 없음")
    svcs = db.all("SELECT s.kind, s.port, c.name AS cluster FROM services s LEFT JOIN clusters c ON c.id=s.cluster_id WHERE s.host_id=?", (host_id,))
    inst = db.all("SELECT l.name AS layer FROM proxy_instances i JOIN proxy_layers l ON l.id=i.layer_id WHERE i.host_id=?", (host_id,))
    blockers = []
    if svcs:
        blockers.append("이 서버에 DB 서비스가 등록되어 있습니다(" + ", ".join(f"{s['kind']}:{s['port']} · 클러스터 '{s['cluster'] or '-'}'" for s in svcs) +
                        ") — 먼저 클러스터를 등록 해제하세요.")
    if inst:
        blockers.append("이 서버에 ProxySQL 인스턴스가 있습니다(접속 계층 " + ", ".join(f"'{i['layer']}'" for i in inst) +
                        ") — 먼저 접속 계층을 등록 해제하세요.")
    blockers += _active_jobs(db)
    return {
        "kind": "host", "id": host_id, "name": h["name"], "blockers": blockers,
        "removes": _items(("서버 등록 정보(주소·SSH 계정 연결·고정한 호스트 키)", 1),
                          ("서버 상태 이력", _n(db, "SELECT count(*) n FROM host_events WHERE host_id=?", (host_id,))),
                          ("최근 관측값·지표", _n(db, "SELECT (SELECT count(*) FROM observations WHERE host_id=?) + (SELECT count(*) FROM metrics WHERE host_id=?) n", (host_id, host_id)))),
        "keeps": _items(("작업 기록(서버 연결만 비워짐)", _n(db, "SELECT count(*) n FROM jobs WHERE host_id=?", (host_id,))),
                        ("SSH 자격 증명(키는 다른 서버도 쓸 수 있어 그대로 둠)", 1 if h["credential_id"] else 0),
                        ("감사 로그", _n(db, "SELECT count(*) n FROM audit_log"))),
        "remote": ["서버의 OS·MariaDB·ProxySQL·데이터와 Controller 공개키(authorized_keys)는 그대로입니다. 서버(VM)는 건드리지 않습니다."],
        "limits": ["다시 등록하면 호스트 키 지문을 새로 확인해 신뢰하고 SSH 테스트·Preflight를 다시 해야 합니다.",
                   "다시 등록해도 관리 모드가 자동으로 복원되지 않습니다. DB는 가져오기(관찰 전용)로만 다시 볼 수 있습니다."],
    }


@_guard
def forget_host(db, host_id: int, confirm: str, actor: str) -> dict:
    imp = host_impact(db, host_id)
    if confirm != imp["name"]:
        raise Blocked("확인을 위해 서버 이름을 정확히 입력하세요")
    if imp["blockers"]:
        raise _cannot(imp)
    with db.transaction() as tx:
        imp = host_impact(tx, host_id)
        if imp["blockers"]:
            raise _cannot(imp)
        tx.execute("UPDATE jobs SET host_id=NULL WHERE host_id=?", (host_id,))
        tx.execute("DELETE FROM observations WHERE host_id=?", (host_id,))
        tx.execute("DELETE FROM metrics WHERE host_id=?", (host_id,))
        tx.execute("DELETE FROM hosts WHERE id=?", (host_id,))                   # host_events cascade
        tx.audit(actor, "host.unregister", imp["name"], "메타데이터만 삭제, 원격 서버 변경 없음")
    return {"ok": True}


# ---- jobs that still point at something that was unregistered ----------------------------------------------

_REF_SQL = {   # job parameter -> the row it names (fixed statements: no table name is ever built from data)
    "host_id": ("hosts", "SELECT created_at FROM hosts WHERE id=?", True), "host_ids": ("hosts", "SELECT created_at FROM hosts WHERE id=?", True),
    "cluster_id": ("clusters", "SELECT created_at FROM clusters WHERE id=?", True),
    "layer_id": ("proxy_layers", "SELECT created_at FROM proxy_layers WHERE id=?", True),
    "instance_id": ("proxy_instances", "SELECT created_at FROM proxy_instances WHERE id=?", False),
    "policy_id": ("backup_policies", "SELECT created_at FROM backup_policies WHERE id=?", False),
    "service_id": ("services", "SELECT created_at FROM services WHERE id=?", True),
    "primary_service_id": ("services", "SELECT created_at FROM services WHERE id=?", True),
    "old_primary_service_id": ("services", "SELECT created_at FROM services WHERE id=?", True),
    "candidate_service_id": ("services", "SELECT created_at FROM services WHERE id=?", True),
    "seed_service_id": ("services", "SELECT created_at FROM services WHERE id=?", True),
    "source_service_id": ("services", "SELECT created_at FROM services WHERE id=?", True),
}
_REF_LABEL = {"hosts": "서버", "clusters": "클러스터", "proxy_layers": "접속 계층", "proxy_instances": "ProxySQL 인스턴스",
              "backup_policies": "백업 정책", "services": "DB 서비스"}


def _deployment_finished(db, uid: str, job: dict) -> bool:
    """Did any job of this deployment succeed? Decided per deployment, not by the status of the job being retried: a failed
    or cancelled sibling must not let a replay through when another run of the same deployment completed and was unregistered."""
    if job.get("status") == "succeeded":
        return True
    return db.one("SELECT 1 AS x FROM jobs WHERE status='succeeded' AND json_extract(params_json, '$.deployment_uuid')=? LIMIT 1", (uid,)) is not None


def _deployment_exists(db, uid: str) -> bool:
    if any((jloads(c["desired_json"], {}) or {}).get("deployment_uuid") == uid for c in db.all("SELECT desired_json FROM clusters")):
        return True
    if any((jloads(x["desired_json"], {}) or {}).get("deployment_uuid") == uid for x in db.all("SELECT desired_json FROM services")):
        return True
    return any((r["monitor_secret_ref"] or "").startswith(f"db:{uid}:") or (r["admin_secret_ref"] or "").startswith(f"db:{uid}:")
               for r in db.all("SELECT monitor_secret_ref, admin_secret_ref FROM services"))


def stale_reference(db, job: dict) -> str | None:
    """Why a job must not be created, approved or run again from its stored parameters, or None. SQLite reuses freed ids, so a job that
    named server #3 would otherwise act on whatever server holds #3 now. A target created after the job ended is a different
    object with the same number; a server, cluster or access layer that no longer exists was unregistered."""
    t0 = max((x for x in (job.get("created_at"), job.get("started_at"), job.get("finished_at")) if x), default=0)
    params = job.get("params") or {}
    uid = params.get("deployment_uuid")
    gone = isinstance(uid, str) and (
        db.one("SELECT 1 AS x FROM retired_deployments WHERE deployment_uuid=?", (uid,)) is not None
        # not recorded (unregistered by an older version, or restored from an older backup): a deployment that FINISHED
        # registered its cluster and services, so when nothing carries its uuid any more it was unregistered
        or (not _deployment_exists(db, uid) and _deployment_finished(db, uid, job)))
    if gone:
        return ("이 배포(deployment_uuid)가 만든 클러스터는 DBOC에서 등록 해제되었습니다. 같은 배포를 다시 적용하지 않습니다 — "
                "가져오기(관찰 전용)로 보거나 새로 구축하세요.")
    for key, (table, sql, must_exist) in _REF_SQL.items():
        v = params.get(key)
        for i in (v if isinstance(v, list) else [v]):
            if not isinstance(i, int) or isinstance(i, bool):
                continue
            row = db.one(sql, (i,))
            if row is None and must_exist:
                return f"이 작업이 가리키던 {_REF_LABEL[table]}(#{i})이(가) DBOC에서 등록 해제되어 다시 실행할 수 없습니다. 새로 계획하세요."
            if row is not None and row["created_at"] > t0:
                return (f"이 작업이 가리키던 {_REF_LABEL[table]}(#{i})은(는) 등록 해제된 뒤 같은 번호로 새로 등록된 다른 대상이라 "
                        "다시 실행하지 않습니다. 새로 계획하세요.")
    return None
