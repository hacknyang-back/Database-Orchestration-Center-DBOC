"""Topology model helpers and the rule validator (design §6).

Phase 1 exercises Host → Service(mariadb) → Cluster(standalone). The graph tables (replication_links,
later galera groups / traffic endpoints) already exist so phase 2+ add rules and procedures, not a
new model. Roles are computed from observation, never typed in by humans.
"""
from __future__ import annotations

import re
import time

from .db import Database, jloads

SUPPORT_TIERS = {
    "standalone": "Tier 1",
    "replication": "Tier 1",
    "galera": "Tier 1",
}

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,62}$")


def valid_name(name: str) -> bool:
    return bool(NAME_RE.match(name or ""))


def next_server_id(db: Database) -> int:
    row = db.one("SELECT MAX(server_id) AS m FROM services WHERE kind='mariadb'")
    return max(1000, (row["m"] or 1000)) + 1


def next_gtid_domain(db: Database) -> int:
    used = {r["gtid_domain_id"] for r in db.all("SELECT gtid_domain_id FROM services WHERE gtid_domain_id IS NOT NULL")}
    d = 1
    while d in used:
        d += 1
    return d


def validate(db: Database, cluster_id: int | None = None, stale_s: float = 30) -> list[dict]:
    """Static checks over the whole known graph. Returns [{level: pass|warn|block, rule, detail}]."""
    out = []
    svcs = db.all("SELECT s.*, h.name AS host_name, h.facts_json FROM services s JOIN hosts h ON h.id=s.host_id "
                  "WHERE s.kind='mariadb'")
    # Galera members share one server_id on purpose (wsrep GTID mode); across clusters it must still be unique
    galera_ids = {r["id"] for r in db.all("SELECT id FROM clusters WHERE topology='galera'")}
    by_sid: dict[int, dict] = {}
    for s in svcs:
        if s["server_id"] is not None:
            key = f"galera:{s['cluster_id']}" if s["cluster_id"] in galera_ids else f"svc:{s['id']}"
            by_sid.setdefault(s["server_id"], {}).setdefault(key, []).append(s["host_name"])
    dups = {k: v for k, v in by_sid.items() if len(v) > 1}
    out.append({"rule": "server_id 고유성", "level": "block" if dups else "pass",
                "detail": ", ".join(f"{k}: {sum(v.values(), [])}" for k, v in dups.items()) or
                          f"{len(by_sid)}개 server_id 고유 (Galera 클러스터는 구성원이 하나를 공유)"})
    hn: dict[str, list[str]] = {}
    for s in svcs:
        h = jloads(s["facts_json"], {}).get("hostname")
        if h:
            hn.setdefault(h, []).append(s["host_name"])
    dh = {k: v for k, v in hn.items() if len(v) > 1}
    out.append({"rule": "OS 호스트명 고유성", "level": "warn" if dh else "pass",
                "detail": ", ".join(f"{k}: {v}" for k, v in dh.items()) or "중복 없음"})
    # GTID domain per write source. One replication cluster has exactly one write source at a time, so its
    # members share the primary's domain; two *different* clusters must not share one (they would collide
    # the moment they are linked).
    dom: dict[int, set] = {}
    for s in svcs:
        if s["gtid_domain_id"] is not None and s["mode"] == "managed":
            dom.setdefault(s["gtid_domain_id"], set()).add(s["cluster_id"])
    dd = {k: v for k, v in dom.items() if len(v) > 1}
    out.append({"rule": "쓰기 원천(클러스터)별 gtid_domain_id", "level": "warn" if dd else "pass",
                "detail": ", ".join(f"도메인 {k}: 클러스터 {sorted(v)}" for k, v in dd.items()) or
                          "클러스터마다 고유 (복제 클러스터 구성원은 Primary의 도메인을 공유)"})
    # replication clusters: one primary, members' domain = primary's, replicas read_only (observed)
    for c in db.all("SELECT * FROM clusters WHERE topology='replication'"):
        d = jloads(c["desired_json"], {}) or {}
        ms = [s for s in svcs if s["cluster_id"] == c["id"]]
        prim = next((s for s in ms if s["id"] == d.get("primary_service_id")), None)
        # what each server says about itself now, not the role it was given: a primary can be closed, a replica open
        now = {s["host_name"]: o.get("read_only") if (o := jloads(s["observed_json"], {}) or {}).get("sql_ok") and time.time() - (s["observed_at"] or 0) <= stale_s
               else None for s in ms}
        writers, unknown = [n for n, ro in now.items() if ro == "OFF"], [n for n, ro in now.items() if ro is None]
        none, ours = not (writers or unknown), c["mode"] == "managed"       # an imported replica alone: its primary may be a server DBOC does not know
        out.append({"rule": f"{c['name']}: 쓰기 가능 노드 1대", "level": "block" if len(writers) > 1 or none and ours else "warn" if unknown else "info" if none else "pass",
                    "detail": (f"쓰기 가능(read_only=OFF): {', '.join(writers)}" if writers else "쓰기 가능한 노드가 없습니다" if none and ours
                               else "가져온 서버 중 쓰기 가능한 노드가 없습니다. Primary가 DBOC에 등록되지 않은 서버일 수 있습니다" if none else "쓰기 가능으로 관측된 노드 없음")
                    + (" — 둘 이상이 쓰기를 받습니다 (split-brain 위험)" if len(writers) > 1 else "") + (f". 미측정: {', '.join(unknown)}" if unknown else "")})
        doms = {s["gtid_domain_id"] for s in ms}
        out.append({"rule": f"{c['name']}: 구성원 GTID 도메인 일치", "level": "pass" if len(doms) == 1 else "warn",
                    "detail": f"도메인 {sorted(doms)} (Primary {prim['host_name'] if prim else '?'})"})
    for c in db.all("SELECT * FROM clusters WHERE topology='galera'"):
        ms = [s for s in svcs if s["cluster_id"] == c["id"]]
        n = len(ms)
        out.append({"rule": f"{c['name']}: Galera 구성원 수", "level": "block" if n < 3 else ("warn" if n % 2 == 0 else "pass"),
                    "detail": f"{n}대" + (" — 3대 미만은 한 대 장애로 쿼럼 상실" if n < 3 else " — 짝수는 반반 분할 시 양쪽 모두 쿼럼 상실" if n % 2 == 0 else " (홀수)")})
        obs = (jloads(c["observed_json"], {}) or {}).get("galera") or {}
        q = obs.get("quorum") or {}
        old = time.time() - (obs.get("ts") or 0) > stale_s
        out.append({"rule": f"{c['name']}: Primary Component 하나", "level": "warn" if old else {"split": "block", "healthy": "pass"}.get(q.get("verdict"), "warn"),
                    "detail": f"관측 판정 {q.get('verdict') or '미측정'}, Primary 구성원 {q.get('primary_members')}" + (". 관측이 오래됨: 지금 상태가 아닐 수 있습니다" if old and obs else "")})
    return out


def compute_role(observed: dict | None, topology: str | None = None) -> str:
    """Observed role from collected facts: a configured replication channel makes a replica; a node without
    one in a replication cluster is its write source (primary). Galera only when wsrep_on=ON."""
    if not observed or not observed.get("sql_ok"):
        return "unknown"
    if observed.get("replica_channels"):
        return "replica"
    if observed.get("wsrep_on") in ("ON", "1"):
        return "galera-member"
    return "primary" if topology == "replication" else "standalone"
