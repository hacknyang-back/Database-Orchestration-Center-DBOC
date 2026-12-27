"""FastAPI application: REST API + static Web UI."""

import asyncio
import collections
import errno
import fcntl
import logging
import mimetypes
import os
import re
import time
import traceback
import warnings
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

warnings.filterwarnings("ignore", message=".*DSA.*", category=DeprecationWarning)
try:  # asyncssh imports DSA types; silence cryptography's deprecation noise
    from cryptography.utils import CryptographyDeprecationWarning
    warnings.filterwarnings("ignore", category=CryptographyDeprecationWarning)
except ImportError:
    pass

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from pydantic import BaseModel, Field

from . import dbcert, sqlexec, sqlwire
from .auth import CHANGE_ROLES, NO_ACCOUNT, AuthService, validate_new_password
from . import unregister as unreg
from .unregister import Blocked
from .collector import Collector
from .config import Settings, settings as default_settings
from .db import Database, jloads
from .inventory import STATE_LABELS, generate_credential, import_credential, public_host, set_host_state
from .jobs import JobEngine, PlanBlocked, StepFailed
from .hostops import HOST_IDENTITY
from .mariadb.backup import BACKUP, BACKUP_VERIFY, RESTORE
from .mariadb.replication import ADD_REPLICA, FAILOVER, REJOIN, REPL_APPLY, REPL_CHECK, REPL_GUARD, SWITCHOVER
from .mariadb.deploy import DEPLOY_STANDALONE
from .mariadb.importer import IMPORT_OBSERVE
from .mariadb.service import SERVICE_CONTROL
from .mariadb.galera import JOBS as GALERA_JOBS
from .proxysql.jobs import JOBS as PROXY_JOBS
from .proxysql import adapter as pxa
from .scheduler import Scheduler
from .preflight import PREFLIGHT
from .secrets import SecretStore
from .sqlmask import redact_sql
from .ssh import SSHError, SSHManager, known_hosts_match, scan_host_key
from .topology import valid_name, validate as validate_topology

log = logging.getLogger("dboc")
STATIC = Path(__file__).resolve().parent / "static"
COOKIE = "dboc_session"


@dataclass
class Services:
    settings: Settings
    db: Database
    secrets: SecretStore
    auth: AuthService
    ssh: SSHManager
    jobs: JobEngine
    collector: Collector
    scheduler: Scheduler
    trust: dbcert.Trust


def build_services(s: Settings) -> Services:
    db = Database(s.db_path)
    secrets = SecretStore(db, s.master_key_path)
    auth = AuthService(db, s.session_hours)
    trust = sqlwire.trust = dbcert.Trust(db, secrets, s.ssh_connect_timeout)        # every SQL connection asks it who is there
    ssh = SSHManager(db, secrets, s.ssh_max_concurrency, s.ssh_connect_timeout)
    jobs = JobEngine(db, secrets, ssh)
    for d in (PREFLIGHT, DEPLOY_STANDALONE, SERVICE_CONTROL, IMPORT_OBSERVE, HOST_IDENTITY, ADD_REPLICA, REPL_CHECK, REPL_APPLY, REPL_GUARD, SWITCHOVER, FAILOVER, REJOIN, BACKUP, BACKUP_VERIFY, RESTORE, *GALERA_JOBS, *PROXY_JOBS):
        jobs.register(d)
    collector = Collector(db, secrets, ssh, s.collect_sql_interval, s.collect_os_interval, s.metrics_retention_hours)
    return Services(s, db, secrets, auth, ssh, jobs, collector, Scheduler(db, jobs), trust)


LOCK_WAIT_S = 10        # a restart: the one before may still be closing


async def _only_one(s: Settings):
    """Holds <data>/controller.lock while this Controller runs (the kernel lets go of it when the process ends, however that happens). A second one on the same data
    would mark the jobs that the first one is running as cut off, and both could run the same approval."""
    s.data_dir.mkdir(parents=True, exist_ok=True)
    f = os.open(s.data_dir / "controller.lock", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    end = time.monotonic() + LOCK_WAIT_S
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except OSError as e:
            if e.errno not in (errno.EWOULDBLOCK, errno.EACCES):        # a file system without locks: say so and go on, as every version before did
                log.warning("no lock on %s (%s): make sure that only one Controller uses this data", s.data_dir, e)
                return f
            if time.monotonic() > end:
                os.close(f)
                raise RuntimeError(f"이 데이터 폴더를 쓰는 DBOC가 이미 실행 중입니다: {s.data_dir}. 둘이 함께 쓰면 같은 작업이 두 번 실행될 수 있어 시작하지 않습니다. 먼저 실행한 것을 멈춘 뒤 다시 시작하세요.") from None
        await asyncio.sleep(0.1)


def create_app(s: Settings | None = None, start_background: bool = True) -> FastAPI:
    s = s or default_settings
    svc = build_services(s)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.lock = await _only_one(s)
        n = svc.jobs.recover_after_restart()
        if n:
            log.warning("%d job(s) marked interrupted after restart", n)
        if start_background:
            svc.collector.start()
            svc.scheduler.start()
        yield
        if start_background:
            await svc.collector.stop()
            await svc.scheduler.stop()
        if not svc.jobs._tasks:             # with one still at work the end of this process lets go of it, not before
            os.close(app.state.lock)
            app.state.lock = None

    app = FastAPI(title="HackNyang DBOC", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.svc = svc

    # ---- security middleware ----------------------------------------------
    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.path.startswith("/api/") and request.method not in ("GET", "HEAD", "OPTIONS"):
            # CSRF defence in depth (cookie is also SameSite=Strict): API writes need a custom header,
            # which a cross-site form/navigation cannot send.
            if request.headers.get("x-dboc") != "1":
                return JSONResponse({"detail": "missing X-DBOC header"}, status_code=403)
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
                                                   "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        path = request.url.path
        if path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        elif path.startswith("/static/") and request.query_params.get("v"):
            # URLs carry a content hash (see index()), so the browser may keep them indefinitely.
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.exception_handler(RequestValidationError)
    async def not_valid(request: Request, e: RequestValidationError):
        # the framework's own answer repeats what was typed; when that cannot be encoded, it goes to the server's log instead, a password too
        return JSONResponse({"detail": [{k: x[k] for k in ("type", "loc", "msg")} for x in e.errors()]}, status_code=422)

    def user(request: Request) -> dict:
        u = svc.auth.session_user(request.cookies.get(COOKIE))
        if not u:
            raise HTTPException(401, "로그인이 필요합니다")
        return u

    def changer(u: dict = Depends(user)) -> dict:
        if u["role"] not in CHANGE_ROLES:
            raise HTTPException(403, "변경 권한이 없습니다 (관리자/운영자 전용)")
        return u

    def admin(u: dict = Depends(user)) -> dict:
        if u["role"] != "admin":
            raise HTTPException(403, "관리자 전용")
        return u

    def host_or_404(host_id: int) -> dict:
        h = svc.db.one("SELECT * FROM hosts WHERE id=?", (host_id,))
        if not h:
            raise HTTPException(404, "호스트 없음")
        return h

    # job types whose creating endpoint is admin-only; a retry must not let a lower role start them (tests keep this in sync)
    ADMIN_JOB_TYPES = {"galera-create", "galera-recover", "galera-resync", "galera-revert", "proxy-configure", "proxy-deploy",
                       "proxy-user", "restore"}

    def own_kind(job_id: int, u: dict) -> None:
        j = svc.db.one("SELECT type FROM jobs WHERE id=?", (job_id,))
        if j and j["type"] in ADMIN_JOB_TYPES and u["role"] != "admin":
            raise HTTPException(403, "이 작업 유형은 관리자만 승인·취소할 수 있습니다")

    async def create_job(job_type: str, params: dict, actor: str) -> dict:
        try:
            jid = await svc.jobs.create(job_type, params, actor)
        except PlanBlocked as e:
            raise HTTPException(409, {"message": str(e), "reasons": e.reasons})
        except (StepFailed, SSHError) as e:
            raise unreachable(e)
        return job_detail(jid)

    def unreachable(e: Exception) -> HTTPException:
        what = f"SSH 오류({e.kind})" if isinstance(e, SSHError) else "서버 응답 오류"
        return HTTPException(502, {"message": f"계획 수립 중 {what}: {e}", "reasons": [h] if (h := getattr(e, "hint", None)) else []})

    def job_detail(jid: int) -> dict:
        j = svc.db.one("SELECT j.*, h.name AS host_name FROM jobs j LEFT JOIN hosts h ON h.id=j.host_id WHERE j.id=?", (jid,))
        if not j:
            raise HTTPException(404, "작업 없음")
        j["admin_only"] = j["type"] in ADMIN_JOB_TYPES
        j["params"] = jloads(j.pop("params_json"), {})
        j["plan"] = jloads(j.pop("plan_json"), {})
        j["result"] = jloads(j.pop("result_json"), {})
        j["steps"] = svc.db.all("SELECT seq, key, title, status, outcome, started_at, finished_at, detail FROM job_steps "
                                "WHERE job_id=? ORDER BY seq", (jid,))
        return j

    # ---- setup / auth ---------------------------------------------------------
    class Cred(BaseModel):
        username: str = Field(min_length=3, max_length=64)
        password: str = Field(min_length=1, max_length=256)

    @app.get("/api/setup")
    def setup_status():
        return {"needs_setup": not svc.auth.has_users()}

    @app.post("/api/setup")
    def setup(c: Cred, request: Request):
        if not re.match(r"^[A-Za-z0-9_.-]+$", c.username):
            raise HTTPException(400, "사용자 이름 형식 오류")
        err = validate_new_password(c.password)
        if err:
            raise HTTPException(400, err)
        try:
            svc.auth.create_first_admin(c.username, c.password)
        except PermissionError:
            raise HTTPException(409, "초기 설정이 이미 완료되었습니다")
        svc.db.audit(c.username, "setup.first-admin", c.username, {"ip": request.client.host if request.client else None})
        return {"ok": True}

    @app.post("/api/login")
    def login(c: Cred, response: Response, request: Request):
        ip = request.client.host if request.client else None
        client = ip or "-"
        # checked and counted in one step (concurrent guesses cannot all pass); refused before any password check
        wait = svc.auth.throttle.begin(client, c.username)
        if wait:
            raise HTTPException(429, f"로그인 실패가 많아 잠시 막았습니다. {wait}초 뒤에 다시 시도하세요.", headers={"Retry-After": str(wait)})
        token = svc.auth.login(c.username, c.password)
        if not token:
            # what was typed is kept only when it is the name of an account: anything else can be a password in the wrong field
            who = c.username if svc.auth.is_account(c.username) else NO_ACCOUNT
            svc.db.audit(who, "auth.login-failed", None, {"ip": ip})
            if svc.auth.throttle.retry_after(client, c.username):
                svc.db.audit(who, "auth.login-throttled", None, {"ip": ip})
            time.sleep(0.5)
            raise HTTPException(401, "사용자 이름 또는 비밀번호가 올바르지 않습니다")
        svc.auth.throttle.succeeded(client, c.username)
        svc.db.audit(c.username, "auth.login", None, {"ip": ip})
        response.set_cookie(COOKIE, token, httponly=True, secure=True, samesite="strict", max_age=s.session_hours * 3600, path="/")
        return {"ok": True}

    @app.post("/api/logout")
    def logout(request: Request, response: Response):
        t = request.cookies.get(COOKIE)
        if t:
            svc.auth.logout(t)
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/me")
    def me(u: dict = Depends(user)):
        return u

    class PwChange(BaseModel):
        current_password: str = Field(max_length=256)
        new_password: str = Field(max_length=256)

    @app.post("/api/me/password")
    def change_password(b: PwChange, u: dict = Depends(user)):
        from .auth import hash_password, verify_password
        row = svc.db.one("SELECT pw_hash FROM users WHERE id=?", (u["id"],))
        mine = f"signed in #{u['id']}"         # counted apart from the sign-ins: a borrowed session must not guess on, nor lock the sign-in
        if wait := svc.auth.throttle.begin(mine, u["username"]):
            raise HTTPException(429, f"현재 비밀번호가 여러 번 틀려 잠시 막았습니다. {wait}초 뒤에 다시 시도하세요.", headers={"Retry-After": str(wait)})
        if not verify_password(b.current_password, row["pw_hash"]):
            svc.db.audit(u["username"], "user.password-change-failed", u["username"])
            raise HTTPException(403, "현재 비밀번호가 올바르지 않습니다")
        svc.auth.throttle.succeeded(mine, u["username"])
        err = validate_new_password(b.new_password)
        if err:
            raise HTTPException(400, err)
        svc.db.execute("UPDATE users SET pw_hash=? WHERE id=?", (hash_password(b.new_password), u["id"]))
        svc.db.execute("DELETE FROM sessions WHERE user_id=?", (u["id"],))
        svc.db.audit(u["username"], "user.password-change", u["username"])
        return {"ok": True}

    class NewUser(BaseModel):
        username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")   # same rule as first setup
        password: str = Field(max_length=256)
        role: str = Field(pattern="^(admin|operator|instructor|student)$")

    @app.get("/api/users")
    def users(u: dict = Depends(admin)):
        return svc.db.all("SELECT id, username, role, created_at, disabled FROM users ORDER BY id")

    @app.post("/api/users")
    def add_user(b: NewUser, u: dict = Depends(admin)):
        err = validate_new_password(b.password)
        if err:
            raise HTTPException(400, err)
        try:
            uid = svc.auth.create_user(b.username, b.password, b.role)
        except ValueError as e:
            raise HTTPException(400, str(e))
        except Exception:
            raise HTTPException(409, "이미 존재하는 사용자")
        svc.db.audit(u["username"], "user.create", b.username, {"role": b.role})
        return {"id": uid}

    # ---- credentials ------------------------------------------------------------
    class GenKey(BaseModel):
        name: str

    class ImportKey(BaseModel):
        name: str
        private_key: str
        passphrase: str | None = None

    @app.get("/api/credentials")
    def credentials(u: dict = Depends(user)):
        return svc.db.all("SELECT id, name, key_type, public_key, fingerprint, origin, created_at FROM ssh_credentials ORDER BY id")

    @app.post("/api/credentials/generate")
    def cred_generate(b: GenKey, u: dict = Depends(admin)):
        if not valid_name(b.name):
            raise HTTPException(400, "이름 형식 오류")
        try:
            cid = generate_credential(svc.db, svc.secrets, b.name)
        except ValueError as e:
            raise HTTPException(409, str(e))
        svc.db.audit(u["username"], "credential.generate", b.name)
        return svc.db.one("SELECT id, name, key_type, public_key, fingerprint, origin FROM ssh_credentials WHERE id=?", (cid,))

    @app.post("/api/credentials/import")
    def cred_import(b: ImportKey, u: dict = Depends(admin)):
        if not valid_name(b.name):
            raise HTTPException(400, "이름 형식 오류")
        try:
            cid = import_credential(svc.db, svc.secrets, b.name, b.private_key, b.passphrase)
        except ValueError as e:
            raise HTTPException(400, str(e))
        svc.db.audit(u["username"], "credential.import", b.name)
        return svc.db.one("SELECT id, name, key_type, public_key, fingerprint, origin FROM ssh_credentials WHERE id=?", (cid,))

    # ---- hosts ---------------------------------------------------------------------
    class NewHost(BaseModel):
        name: str
        address: str
        ssh_port: int = Field(22, ge=1, le=65535)
        ssh_user: str
        credential_id: int
        site: str = Field("default", max_length=64)
        lab_safe: bool = False

    @app.get("/api/hosts")
    def hosts(u: dict = Depends(user)):
        out = []
        for h in svc.db.all("SELECT * FROM hosts ORDER BY id"):
            ph = public_host(h)
            ph["services"] = svc.db.all("SELECT id, kind, port, version, mode, cluster_id FROM services WHERE host_id=?", (h["id"],))
            ph["observations"] = _observations(h["id"])
            ph["db_certs"] = dbcert.view(svc.db, h["id"])
            out.append(ph)
        return out

    def _observations(host_id: int) -> dict:
        now = time.time()
        obs = {}
        for o in svc.db.all("SELECT * FROM observations WHERE host_id=?", (host_id,)):
            obs[o["name"]] = {"value": jloads(o["value_json"]), "source": o["source"], "ts": o["ts"], "error": o["error"],
                              "age_s": round(now - o["ts"], 1)}
        return obs

    @app.post("/api/hosts")
    def add_host(b: NewHost, u: dict = Depends(changer)):
        import ipaddress
        if b.lab_safe and u["role"] != "admin":   # lab-safe allows fault injection: the same admin-only rule as /lab-safe
            raise HTTPException(403, "장애 주입 허용(lab-safe)은 관리자만 지정할 수 있습니다")
        if not valid_name(b.name):
            raise HTTPException(400, "호스트 이름은 영문/숫자/./- (최대 63자)")
        try:
            ipaddress.ip_address(b.address)
        except ValueError:
            raise HTTPException(400, "주소는 IP여야 합니다 (1차 범위)")
        if not re.match(r"^[a-z_][a-z0-9_-]{0,31}$", b.ssh_user):
            raise HTTPException(400, "SSH 사용자 이름 형식 오류")
        if not svc.db.one("SELECT 1 AS x FROM ssh_credentials WHERE id=?", (b.credential_id,)):
            raise HTTPException(400, "자격 증명 없음")
        try:
            hid = svc.db.insert("INSERT INTO hosts(name, address, ssh_port, ssh_user, credential_id, site, lab_safe, state, "
                                "state_changed_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                                (b.name, b.address, b.ssh_port, b.ssh_user, b.credential_id, b.site, int(b.lab_safe), "registered",
                                 time.time(), time.time()))
        except Exception:
            raise HTTPException(409, "이미 등록된 이름 또는 주소")
        svc.db.insert("INSERT INTO host_events(host_id, ts, to_state, reason) VALUES (?,?,?,?)", (hid, time.time(), "registered",
                                                                                                f"{u['username']} 등록"))
        svc.db.audit(u["username"], "host.register", b.name, {"address": b.address})
        return public_host(host_or_404(hid))

    @app.get("/api/hosts/{host_id}")
    def host(host_id: int, u: dict = Depends(user)):
        h = host_or_404(host_id)
        ph = public_host(h)
        ph["events"] = svc.db.all("SELECT * FROM host_events WHERE host_id=? ORDER BY id DESC LIMIT 50", (host_id,))
        ph["observations"] = _observations(host_id)
        ph["services"] = [_service_public(x) for x in svc.db.all("SELECT * FROM services WHERE host_id=?", (host_id,))]
        ph["db_certs"] = dbcert.view(svc.db, host_id)
        ph["jobs"] = svc.db.all("SELECT id, type, title, status, created_at, finished_at FROM jobs WHERE host_id=? ORDER BY id DESC LIMIT 20",
                                (host_id,))
        ph["proxies"] = []
        for i in svc.db.all("SELECT i.id, i.layer_id, i.port, i.admin_port, i.version, i.observed_json, l.name AS layer_name FROM proxy_instances i "
                            "JOIN proxy_layers l ON l.id=i.layer_id WHERE i.host_id=?", (host_id,)):
            o = jloads(i.pop("observed_json"), {}) or {}
            i["observed"] = {k: o.get(k) for k in ("level", "text", "admin_ok", "service", "qps", "ts")}
            ph["proxies"].append(i)
        return ph

    # ---- unregister (metadata only; order: access layer -> cluster -> server; see dboc/unregister.py) ----
    class Forget(BaseModel):
        confirm: str = Field(max_length=128)

    def unregister(fn, *args):
        try:
            return fn(svc.db, *args)
        except LookupError as e:
            raise HTTPException(404, str(e))
        except Blocked as e:
            raise HTTPException(409, {"message": str(e), "reasons": e.reasons})

    @app.get("/api/hosts/{host_id}/forget-impact")
    def host_forget_impact(host_id: int, u: dict = Depends(admin)):
        return unregister(unreg.host_impact, host_id)

    @app.post("/api/hosts/{host_id}/forget")
    def forget_host(host_id: int, b: Forget, u: dict = Depends(admin)):
        """Remove a server from DBOC's metadata only. Refused (409) while a cluster, an access-layer instance or a job uses it."""
        r = unregister(unreg.forget_host, host_id, b.confirm, u["username"])
        svc.collector.drop_history([host_id])
        return r

    @app.post("/api/hosts/{host_id}/hostkey/scan")
    async def hostkey_scan(host_id: int, u: dict = Depends(changer)):
        h = host_or_404(host_id)
        try:
            k = await scan_host_key(h["address"], h["ssh_port"])
        except SSHError as e:
            raise HTTPException(502, f"{e}")
        k["known_hosts_match"] = known_hosts_match(h["address"], h["ssh_port"], k["public"], str(Path.home() / ".ssh/known_hosts"))
        k["trusted_fingerprint"] = h["hostkey_fingerprint"]
        k["matches_trusted"] = h["hostkey_fingerprint"] == k["fingerprint"] if h["hostkey_fingerprint"] else None
        return k

    class Trust(BaseModel):
        fingerprint: str
        replace: bool = False

    @app.post("/api/hosts/{host_id}/hostkey/trust")
    async def hostkey_trust(host_id: int, b: Trust, u: dict = Depends(changer)):
        h = host_or_404(host_id)
        try:
            k = await scan_host_key(h["address"], h["ssh_port"])
        except SSHError as e:
            raise HTTPException(502, str(e))
        if k["fingerprint"] != b.fingerprint.strip():
            raise HTTPException(409, "확인한 지문과 현재 서버 지문이 다릅니다. 다시 조회하세요.")
        if h["hostkey_fingerprint"] and h["hostkey_fingerprint"] != k["fingerprint"]:
            if not b.replace or u["role"] != "admin":
                raise HTTPException(409, "이미 다른 호스트 키가 신뢰되어 있습니다. 키 교체는 관리자가 명시적으로 승인해야 합니다.")
            svc.db.audit(u["username"], "host.hostkey-replace", h["name"],
                         {"old": h["hostkey_fingerprint"], "new": k["fingerprint"]})
        svc.db.execute("UPDATE hosts SET hostkey_type=?, hostkey_fingerprint=?, hostkey_public=?, hostkey_trusted_at=? WHERE id=?",
                       (k["type"], k["fingerprint"], k["public"], time.time(), host_id))
        if h["state"] == "fenced":
            set_host_state(svc.db, host_id, "registered", f"호스트 키 재신뢰 ({u['username']})")
        svc.db.audit(u["username"], "host.hostkey-trust", h["name"], {"fingerprint": k["fingerprint"], "type": k["type"]})
        return public_host(host_or_404(host_id))

    @app.post("/api/hosts/{host_id}/ssh-test")
    async def ssh_test(host_id: int, u: dict = Depends(changer)):
        h = host_or_404(host_id)
        lines = []
        try:
            async with await svc.ssh.connect(h, log=lambda lv, m: lines.append(f"[{lv}] {m}")) as c:
                r1 = await c.run("id -un; hostname; uname -sr")
                r2 = await c.run("true", sudo=True)
        except SSHError as e:
            return {"ok": False, "kind": e.kind, "error": str(e), "log": lines}
        return {"ok": True, "user_host": r1.stdout.strip().splitlines(), "sudo_nopasswd": r2.ok, "log": lines}

    @app.post("/api/hosts/{host_id}/preflight")
    async def preflight(host_id: int, u: dict = Depends(changer)):
        host_or_404(host_id)
        return await create_job("preflight", {"host_id": host_id}, u["username"])

    @app.get("/api/hosts/{host_id}/metrics")
    def metrics(host_id: int, name: str, minutes: int = 60, u: dict = Depends(user)):
        since = time.time() - minutes * 60
        rows = svc.db.all("SELECT ts, value FROM metrics WHERE host_id=? AND name=? AND ts>=? ORDER BY ts", (host_id, name, since))
        return {"name": name, "points": [[r["ts"], r["value"]] for r in rows]}

    class ServiceAction(BaseModel):
        action: str

    @app.post("/api/hosts/{host_id}/service")
    async def service_action(host_id: int, b: ServiceAction, u: dict = Depends(changer)):
        host_or_404(host_id)
        return await create_job("service-control", {"host_id": host_id, "action": b.action}, u["username"])

    class LabSafe(BaseModel):
        enabled: bool
        confirm: str

    @app.post("/api/hosts/{host_id}/lab-safe")
    def host_lab_safe(host_id: int, b: LabSafe, u: dict = Depends(admin)):
        """Mark a host as a lab target: only then are fault-injection jobs allowed on it (design §12.1)."""
        h = host_or_404(host_id)
        if b.confirm != h["name"]:
            raise HTTPException(409, "확인을 위해 서버 이름을 정확히 입력하세요")
        svc.db.execute("UPDATE hosts SET lab_safe=? WHERE id=?", (int(b.enabled), host_id))
        svc.db.audit(u["username"], "host.lab-safe", h["name"], {"enabled": b.enabled})
        return {"ok": True, "lab_safe": b.enabled}

    class Identity(BaseModel):
        new_hostname: str
        regenerate_machine_id: bool = True

    @app.post("/api/hosts/{host_id}/identity")
    async def host_identity(host_id: int, b: Identity, u: dict = Depends(changer)):
        host_or_404(host_id)
        return await create_job("host-identity", {"host_id": host_id, **b.model_dump()}, u["username"])

    # ---- deploy / import -----------------------------------------------------------
    class Deploy(BaseModel):
        host_id: int
        cluster_name: str | None = None
        port: int = 3306
        series: str = "11.8"

    @app.post("/api/deploy/standalone")
    async def deploy(b: Deploy, u: dict = Depends(changer)):
        host_or_404(b.host_id)
        return await create_job("deploy-standalone", b.model_dump(), u["username"])

    class Import(BaseModel):
        host_id: int
        port: int = 3306
        db_user: str
        db_password: str
        cluster_name: str | None = None

    @app.post("/api/import")
    async def import_(b: Import, u: dict = Depends(changer)):
        host_or_404(b.host_id)
        p = b.model_dump()
        p["secret_db_password"] = p.pop("db_password")
        return await create_job("import-observe", p, u["username"])

    # ---- jobs -------------------------------------------------------------------------
    @app.get("/api/jobs")
    def jobs(limit: int = 100, u: dict = Depends(user)):
        return svc.db.all("SELECT j.id, j.type, j.title, j.status, j.risk, j.host_id, h.name AS host_name, j.created_by, j.created_at, "
                          "j.started_at, j.finished_at, j.error FROM jobs j LEFT JOIN hosts h ON h.id=j.host_id "
                          "ORDER BY j.id DESC LIMIT ?", (min(limit, 500),))

    @app.get("/api/jobs/{job_id}")
    def job(job_id: int, u: dict = Depends(user)):
        return job_detail(job_id)

    @app.get("/api/jobs/{job_id}/logs")
    def job_logs(job_id: int, after: int = 0, u: dict = Depends(user)):
        return svc.db.all("SELECT id, step_seq, ts, level, message FROM job_logs WHERE job_id=? AND id>? ORDER BY id LIMIT 2000",
                          (job_id, after))

    class Approve(BaseModel):
        confirm: str | None = None

    @app.post("/api/jobs/{job_id}/approve")
    async def approve(job_id: int, b: Approve, u: dict = Depends(changer)):
        own_kind(job_id, u)
        try:
            svc.jobs.approve(job_id, u["username"], b.confirm)
        except KeyError:
            raise HTTPException(404, "작업 없음")
        except PlanBlocked as e:
            raise HTTPException(409, {"message": str(e), "reasons": e.reasons})
        return job_detail(job_id)

    @app.post("/api/jobs/{job_id}/cancel")
    async def cancel(job_id: int, u: dict = Depends(changer)):
        own_kind(job_id, u)
        try:
            return {"result": svc.jobs.cancel(job_id, u["username"])}
        except KeyError:
            raise HTTPException(404, "작업 없음")
        except PlanBlocked as e:
            raise HTTPException(409, {"message": str(e), "reasons": []})

    class Retry(BaseModel):
        rotate_credentials: bool = False

    @app.post("/api/jobs/{job_id}/retry")
    async def retry(job_id: int, b: Retry | None = None, u: dict = Depends(changer)):
        j = job_detail(job_id)
        if b and b.rotate_credentials:
            if j["type"] != "deploy-standalone":
                raise HTTPException(400, "비밀번호 교체는 배포 작업 재실행에서만 지원합니다")
            j["params"]["rotate_credentials"] = True
        if j["status"] not in ("failed", "interrupted", "cancelled"):
            raise HTTPException(409, "실패/중단/취소된 작업만 재시도할 수 있습니다")
        if j["type"] == "import-observe":
            raise HTTPException(409, "가져오기는 비밀번호를 다시 입력해 새로 실행하세요")
        if j["type"] in ADMIN_JOB_TYPES and u["role"] != "admin":     # the same role the endpoint that creates this type needs
            raise HTTPException(403, "이 작업 유형은 관리자만 다시 실행할 수 있습니다")
        why = unreg.stale_reference(svc.db, j)
        if why:
            raise HTTPException(409, {"message": why, "reasons": []})
        return await create_job(j["type"], j["params"], u["username"])

    # ---- clusters / topology ---------------------------------------------------------
    def _service_public(x: dict) -> dict:
        out = {k: x[k] for k in ("id", "cluster_id", "host_id", "kind", "port", "version", "datadir", "server_id",
                                 "gtid_domain_id", "mode", "monitor_user", "admin_user", "observed_at", "created_at")}
        out["desired"] = jloads(x["desired_json"], {})
        obs = jloads(x["observed_json"], {})
        out["observed"] = {k: v for k, v in obs.items() if k != "discovery"}
        out["discovery"] = obs.get("discovery")
        # observed_at is the last attempt: when that failed, the rest is from an earlier one
        out["stale"] = obs.get("sql_ok") is False or not x["observed_at"] or time.time() - x["observed_at"] > 3 * s.collect_sql_interval
        return out

    @app.get("/api/clusters")
    def clusters(u: dict = Depends(user)):
        out = []
        for c in svc.db.all("SELECT * FROM clusters ORDER BY id"):
            c["desired"] = jloads(c.pop("desired_json"), {})
            c["observed"] = jloads(c.pop("observed_json"), {})
            c["services"] = []
            for x in svc.db.all("SELECT s.*, h.name AS host_name, h.address, h.state AS host_state FROM services s "
                                "JOIN hosts h ON h.id=s.host_id WHERE cluster_id=?", (c["id"],)):
                sp = _service_public(x)
                sp.update(host_name=x["host_name"], address=x["address"], host_state=x["host_state"],
                          host_state_label=STATE_LABELS.get(x["host_state"]),
                          db_cert=next((v for v in dbcert.view(svc.db, x["host_id"]) if v["port"] == x["port"]), None))
                c["services"].append(sp)
            c["links"] = svc.db.all("SELECT * FROM replication_links WHERE cluster_id=?", (c["id"],))
            out.append(c)
        return out

    @app.get("/api/clusters/{cluster_id}/forget-impact")
    def cluster_forget_impact(cluster_id: int, u: dict = Depends(admin)):
        return unregister(unreg.cluster_impact, cluster_id)

    @app.post("/api/clusters/{cluster_id}/forget")
    def forget_cluster(cluster_id: int, b: Forget, u: dict = Depends(admin)):
        """Remove a cluster from DBOC's metadata only. Remote servers are not touched. Refused while an access layer fronts it."""
        r = unregister(unreg.forget_cluster, cluster_id, b.confirm, u["username"])
        svc.collector.drop_history(r["host_ids"], r.pop("service_ids"))
        for hid in r.pop("host_ids"):
            set_host_state(svc.db, hid, "registered", "클러스터 등록 해제 (원격 변경 없음)")
        return r

    # ---- replication (phase 2) ------------------------------------------------------
    def cluster_or_404(cluster_id: int) -> dict:
        c = svc.db.one("SELECT * FROM clusters WHERE id=?", (cluster_id,))
        if not c:
            raise HTTPException(404, "클러스터 없음")
        return c

    class AddReplica(BaseModel):
        host_id: int
        port: int = 3306

    @app.post("/api/clusters/{cluster_id}/replicas")
    async def add_replica(cluster_id: int, b: AddReplica, u: dict = Depends(changer)):
        cluster_or_404(cluster_id); host_or_404(b.host_id)
        return await create_job("add-replica", {"cluster_id": cluster_id, "host_id": b.host_id, "port": b.port}, u["username"])

    @app.post("/api/clusters/{cluster_id}/check")
    async def repl_check(cluster_id: int, u: dict = Depends(changer)):
        # CHECKSUM TABLE loads every member: operators only, one at a time per cluster
        cluster_or_404(cluster_id)
        busy = svc.db.one("SELECT id FROM jobs WHERE cluster_id=? AND type='repl-check' AND status IN "
                          "('awaiting-approval','queued','running','verifying') ORDER BY id DESC LIMIT 1", (cluster_id,))
        if busy:
            raise HTTPException(409, f"이 클러스터의 복제 점검(작업 #{busy['id']})이 이미 진행 중입니다")
        return await create_job("repl-check", {"cluster_id": cluster_id}, u["username"])

    class Candidate(BaseModel):
        candidate_service_id: int | None = None

    @app.post("/api/clusters/{cluster_id}/switchover")
    async def switchover(cluster_id: int, b: Candidate, u: dict = Depends(changer)):
        cluster_or_404(cluster_id)
        if not b.candidate_service_id:
            raise HTTPException(422, "승격 후보를 선택하세요")
        return await create_job("switchover", {"cluster_id": cluster_id, "candidate_service_id": b.candidate_service_id}, u["username"])

    @app.post("/api/clusters/{cluster_id}/failover")
    async def failover(cluster_id: int, b: Candidate, u: dict = Depends(changer)):
        cluster_or_404(cluster_id)
        return await create_job("failover", {"cluster_id": cluster_id, "candidate_service_id": b.candidate_service_id}, u["username"])

    class Rejoin(BaseModel):
        service_id: int

    @app.post("/api/clusters/{cluster_id}/rejoin")
    async def rejoin(cluster_id: int, b: Rejoin, u: dict = Depends(changer)):
        cluster_or_404(cluster_id)
        return await create_job("rejoin", {"cluster_id": cluster_id, "service_id": b.service_id}, u["username"])

    @app.get("/api/clusters/{cluster_id}/replication")
    def replication_view(cluster_id: int, u: dict = Depends(user)):
        c = cluster_or_404(cluster_id)
        obs = (jloads(c["observed_json"], {}) or {}).get("replication")
        check = svc.db.one("SELECT id, status, finished_at, result_json FROM jobs WHERE cluster_id=? AND type='repl-check' "
                           "AND status IN ('succeeded','failed') ORDER BY id DESC LIMIT 1", (cluster_id,))
        if check:
            r = jloads(check.pop("result_json"), {}) or {}
            check["consistency"] = r.get("consistency")
            check["status_snapshot"] = r.get("status")
        roles = svc.db.all("SELECT id, type, title, status, created_at, finished_at FROM jobs WHERE cluster_id=? AND type IN "
                           "('add-replica','switchover','failover','rejoin') ORDER BY id DESC LIMIT 10", (cluster_id,))
        return {"cluster": {"id": c["id"], "name": c["name"], "topology": c["topology"], "desired": jloads(c["desired_json"], {})},
                "observed": obs, "observed_age_s": (time.time() - obs["ts"]) if obs else None,
                "last_check": check, "role_jobs": roles,
                "interval_s": s.collect_sql_interval}

    # ---- galera (phase 3) --------------------------------------------------------------
    class GaleraConvert(BaseModel):
        seed_service_id: int | None = None
        galera_name: str | None = None

    @app.post("/api/clusters/{cluster_id}/galera/convert")
    async def galera_convert(cluster_id: int, b: GaleraConvert, u: dict = Depends(admin)):
        # destructive reconfiguration of every member: administrators only, typed approval on the seed host
        cluster_or_404(cluster_id)
        return await create_job("galera-create", {"cluster_id": cluster_id, "seed_service_id": b.seed_service_id,
                                                  "galera_name": b.galera_name}, u["username"])

    @app.post("/api/clusters/{cluster_id}/galera/recover")
    async def galera_recover(cluster_id: int, u: dict = Depends(admin)):
        cluster_or_404(cluster_id)
        return await create_job("galera-recover", {"cluster_id": cluster_id}, u["username"])

    @app.post("/api/clusters/{cluster_id}/galera/revert")
    async def galera_revert(cluster_id: int, u: dict = Depends(admin)):
        cluster_or_404(cluster_id)
        return await create_job("galera-revert", {"cluster_id": cluster_id}, u["username"])

    class GaleraResync(BaseModel):
        service_id: int

    @app.post("/api/clusters/{cluster_id}/galera/resync")
    async def galera_resync(cluster_id: int, b: GaleraResync, u: dict = Depends(admin)):
        cluster_or_404(cluster_id)
        return await create_job("galera-resync", {"cluster_id": cluster_id, "service_id": b.service_id}, u["username"])

    class GaleraCheck(BaseModel):
        conflict: bool = False

    @app.post("/api/clusters/{cluster_id}/galera/check")
    async def galera_check(cluster_id: int, b: GaleraCheck, u: dict = Depends(changer)):
        cluster_or_404(cluster_id)
        busy = svc.db.one("SELECT id FROM jobs WHERE cluster_id=? AND type='galera-check' AND status IN "
                          "('awaiting-approval','queued','running','verifying') ORDER BY id DESC LIMIT 1", (cluster_id,))
        if busy:
            raise HTTPException(409, f"이 클러스터의 Galera 점검(작업 #{busy['id']})이 이미 진행 중입니다")
        return await create_job("galera-check", {"cluster_id": cluster_id, "conflict": b.conflict}, u["username"])

    @app.get("/api/clusters/{cluster_id}/galera")
    def galera_view(cluster_id: int, u: dict = Depends(user)):
        c = cluster_or_404(cluster_id)
        d = jloads(c["desired_json"], {}) or {}
        obs = (jloads(c["observed_json"], {}) or {}).get("galera")
        g = dict(d.get("galera") or {})
        members_ = svc.db.all("SELECT s.id, s.host_id, h.name AS host_name, h.address, s.port, s.server_id, s.desired_json FROM services s "
                              "JOIN hosts h ON h.id=s.host_id WHERE s.cluster_id=? ORDER BY s.id", (cluster_id,))
        for m in members_:
            dj = jloads(m.pop("desired_json"), {}) or {}
            m["role"], m["local_gtid_domain_id"] = dj.get("role"), dj.get("local_gtid_domain_id")
        host_ids = [m["host_id"] for m in members_]
        q_ = ",".join("?" * len(host_ids)) or "NULL"
        jobs_ = svc.db.all(f"SELECT id, type, title, status, created_at, finished_at, host_id, params_json, result_json FROM jobs "
                           f"WHERE (cluster_id=? AND type LIKE 'galera-%') OR (type='service-control' AND host_id IN ({q_}) "
                           f"AND created_at >= ?) ORDER BY id DESC LIMIT 20",
                           (cluster_id, *host_ids, g.get("created_at") or 0))
        out_jobs = []
        for j in jobs_:
            prm = jloads(j.pop("params_json"), {}) or {}
            res = jloads(j.pop("result_json"), {}) or {}
            j["action"] = prm.get("action")
            j["transfer"] = ((res.get("galera") or {}).get("transfer") or {}).get("kind")
            j["decision"] = res.get("decision")
            j["joins"] = {n: (x.get("transfer") or {}).get("kind") for n, x in (res.get("joins") or res.get("starts") or {}).items()}
            j["conflict"] = res.get("conflict")
            j["consistency"] = ((res.get("verified") or {}).get("consistency") or {}).get("verdict")
            out_jobs.append(j)
        return {"cluster": {"id": c["id"], "name": c["name"], "topology": c["topology"]},
                "galera": {k: g.get(k) for k in ("cluster_name", "seed_service_id", "server_id", "wsrep_gtid_domain_id", "sst_method",
                                                  "provider", "gcache", "created_job", "created_at", "state_uuid", "history")},
                "converted_from": ((d.get("pre_galera") or {}).get("topology")),
                "members": members_, "observed": obs, "observed_age_s": (time.time() - obs["ts"]) if obs else None,
                "jobs": out_jobs, "interval_s": s.collect_sql_interval}

    # ---- backups -------------------------------------------------------------------------
    class BackupReq(BaseModel):
        source_service_id: int | None = None
        databases: list[str] | None = None

    @app.post("/api/clusters/{cluster_id}/backups")
    async def backup_create(cluster_id: int, b: BackupReq, u: dict = Depends(changer)):
        cluster_or_404(cluster_id)
        return await create_job("backup", {"cluster_id": cluster_id, "source_service_id": b.source_service_id,
                                           "databases": b.databases}, u["username"])

    class ReplApply(BaseModel):
        service_id: int
        action: str = Field(pattern="^(pause|resume)$")

    @app.post("/api/clusters/{cluster_id}/repl-apply")
    async def repl_apply(cluster_id: int, b: ReplApply, u: dict = Depends(changer)):
        cluster_or_404(cluster_id)
        return await create_job("repl-apply", {"cluster_id": cluster_id, "service_id": b.service_id, "action": b.action}, u["username"])

    @app.post("/api/clusters/{cluster_id}/repl-guard")
    async def repl_guard(cluster_id: int, u: dict = Depends(changer)):
        cluster_or_404(cluster_id)
        return await create_job("repl-guard", {"cluster_id": cluster_id}, u["username"])

    @app.get("/api/backups")
    def backups(u: dict = Depends(user)):
        out = []
        for r in svc.db.all("SELECT b.*, c.name AS cluster_name FROM backups b LEFT JOIN clusters c ON c.id=b.cluster_id ORDER BY b.id DESC"):
            m = jloads(r.pop("manifest_json"), {}) or {}
            r["manifest"] = {k: m.get(k) for k in ("databases", "files", "tables", "consistent_point", "source_role", "version", "location", "note", "tool")}
            r["verify_detail"] = jloads(r["verify_detail"], None) if r["verify_detail"] else None
            out.append(r)
        return out

    class VerifyReq(BaseModel):
        host_id: int | None = None

    @app.post("/api/backups/{backup_id}/verify")
    async def backup_verify(backup_id: int, b: VerifyReq, u: dict = Depends(changer)):
        return await create_job("backup-verify", {"backup_id": backup_id, "host_id": b.host_id}, u["username"])

    class RestoreReq(BaseModel):
        databases: list[str] | None = None

    @app.post("/api/backups/{backup_id}/restore")
    async def backup_restore(backup_id: int, b: RestoreReq, u: dict = Depends(admin)):
        bk = svc.db.one("SELECT cluster_id FROM backups WHERE id=?", (backup_id,))
        if not bk:
            raise HTTPException(404, "백업 없음")
        if bk["cluster_id"] is None:
            raise HTTPException(409, {"message": "이 백업의 클러스터는 DBOC에서 등록 해제되어 복원할 대상이 없습니다 (백업 기록과 파일은 그대로 있습니다)", "reasons": []})
        return await create_job("restore", {"backup_id": backup_id, "databases": b.databases, "cluster_id": bk["cluster_id"]}, u["username"])

    class Rename(BaseModel):
        name: str

    @app.post("/api/clusters/{cluster_id}/rename")
    def rename_cluster(cluster_id: int, b: Rename, u: dict = Depends(changer)):
        """DBOC metadata only (the deployment marker on nodes keeps the original name as history)."""
        c = cluster_or_404(cluster_id)
        if not valid_name(b.name):
            raise HTTPException(422, "이름은 영문/숫자/./- 만 사용할 수 있습니다")
        if svc.db.one("SELECT 1 AS x FROM clusters WHERE name=? AND id<>?", (b.name, cluster_id)):
            raise HTTPException(409, "이미 있는 이름입니다")
        svc.db.execute("UPDATE clusters SET name=? WHERE id=?", (b.name, cluster_id))
        svc.db.audit(u["username"], "cluster.rename", c["name"], {"to": b.name})
        return {"ok": True}

    @app.get("/api/topology/validate")
    def topo_validate(u: dict = Depends(user)):
        return validate_topology(svc.db, stale_s=3 * s.collect_sql_interval)

    # ---- SQL console ----------------------------------------------------------------
    class SQLReq(BaseModel):
        service_id: int
        sql: str = Field(max_length=20000)
        write: bool = False
        no_cancel_ok: bool = False          # said on the screen, after CannotCancel: run it although it may not be possible to stop it

    running = collections.Counter()         # user -> statements that have not ended: one user must not take every thread of the console

    @app.post("/api/sql")
    async def sql(b: SQLReq, u: dict = Depends(user)):
        x = svc.db.one("SELECT s.*, h.address, h.name AS host_name FROM services s JOIN hosts h ON h.id=s.host_id WHERE s.id=?",
                       (b.service_id,))
        if not x:
            raise HTTPException(404, "서비스 없음")
        stmt = strip_sql(b.sql)
        if not stmt:
            raise HTTPException(400, "빈 SQL")
        stmt = stmt.rstrip(";").strip()
        if ";" in stmt and ";" in _strip_comments_outside_literals(stmt):
            raise HTTPException(400, "한 번에 하나의 문장만 실행할 수 있습니다")
        read_kind = is_read_statement(stmt)
        if b.write:
            if u["role"] not in CHANGE_ROLES:
                raise HTTPException(403, "쓰기 SQL은 관리자/운영자만 실행할 수 있습니다")
            if x["mode"] != "managed" or not x["admin_secret_ref"]:
                raise HTTPException(403, "관찰 전용 서비스에서는 쓰기 SQL을 실행하지 않습니다")
            user_, ref = x["admin_user"], x["admin_secret_ref"]
        else:
            if not read_kind:
                raise HTTPException(400, "읽기 모드에서는 SELECT/SHOW/DESCRIBE/EXPLAIN만 실행할 수 있습니다. 변경은 '쓰기 모드'를 사용하세요.")
            # Managed: admin account inside a READ ONLY transaction so table data is readable;
            # observe: the operator-supplied import account only.
            if x["mode"] == "managed" and x["admin_secret_ref"] and u["role"] in CHANGE_ROLES:
                user_, ref = x["admin_user"], x["admin_secret_ref"]
            elif x["mode"] != "managed" and u["role"] not in CHANGE_ROLES:      # an account of somebody's own database, often one that reads every table
                raise HTTPException(403, "가져온(관찰) 서비스의 SQL은 관리자/운영자만 실행할 수 있습니다 — 가져올 때 받은 DB 계정으로 실행하기 때문입니다")
            else:
                user_, ref = x["monitor_user"], x["monitor_secret_ref"]
        if running[u["username"]] >= 2:
            raise HTTPException(429, "이 계정의 문장 2개가 아직 실행 중입니다. 끝난 뒤 다시 실행하세요")
        pw = svc.secrets.get(ref)
        t0 = time.time()
        model_role, is_primary = None, None
        if b.write:
            model_role = (jloads(x["desired_json"], {}) or {}).get("role")
            c = svc.db.one("SELECT topology, desired_json FROM clusters WHERE id=?", (x["cluster_id"],)) if x["cluster_id"] else None
            if c and c["topology"] == "replication":
                is_primary = (jloads(c["desired_json"], {}) or {}).get("primary_service_id") == x["id"]
            # model check first (no connection needed), then the live check on the node itself
            why = sqlexec.write_block_reason(model_role=model_role, is_model_primary=is_primary, read_only=None, channels=0)
            if why:
                svc.db.audit(u["username"], "sql.write-refused", f"{x['host_name']}:{x['port']}", {"sql": redact_sql(stmt, False)[:2000], "reason": why})
                raise HTTPException(409, why)
        running[u["username"]] += 1
        code = sent = cancelled = None
        try:
            if b.write:
                r = await sqlexec.guarded_write(x["address"], x["port"], user_, pw, stmt, model_role=model_role,
                                                is_model_primary=is_primary, no_cancel_ok=b.no_cancel_ok)
            else:
                r = await _read_only_query(x["address"], x["port"], user_, pw, stmt)
            err = unknown = result = None
        except sqlexec.WriteRefused as e:
            svc.db.audit(u["username"], "sql.write-refused", f"{x['host_name']}:{x['port']}", {"sql": redact_sql(stmt, False)[:2000], "reason": str(e)})
            raise HTTPException(409, str(e))
        except sqlexec.NotVerified as e:
            svc.db.audit(u["username"], "sql.write-refused" if b.write else "sql.read-refused", f"{x['host_name']}:{x['port']}", {"sql": redact_sql(stmt, False)[:2000], "reason": "확인되지 않은 서버라 보내지 않음"})
            raise HTTPException(400, {"message": str(e), "unverified": x["host_id"]})
        except sqlexec.CannotCancel as e:       # a question to the person, nothing was run
            raise HTTPException(409, {"message": str(e), "no_cancel": True})
        except sqlexec.SQLError as e:
            r, err, unknown = None, str(e), b.write and isinstance(e, sqlexec.ResultUnknown)
            code, sent, cancelled = e.code, b.write and isinstance(e, sqlexec.StatementError), isinstance(e, sqlexec.Cancelled)
            result = "모름 (적용됐을 수 있음)" if unknown else "한도를 넘어 취소함 (일부가 남아 있을 수 있음)" if cancelled else None
        except Exception as e:      # not foreseen; its text can quote the statement
            at = traceback.extract_tb(e.__traceback__)[-1]
            log.error("sql console: %s at %s:%s", type(e).__name__, at.filename, at.lineno)
            r, err, unknown, result = None, f"예상하지 못한 오류 ({type(e).__name__})", b.write, "모름 (적용됐을 수 있음)"
        finally:
            running[u["username"]] -= 1
        svc.db.audit(u["username"], "sql.write" if b.write else "sql.read", f"{x['host_name']}:{x['port']}",
                     {"sql": redact_sql(stmt, not err)[:2000], "as": user_, "error": err and f"SQL 오류 {code if isinstance(code, int) else '번호 없음'}", "ms": round((time.time() - t0) * 1000), **({"result": result} if result and b.write else {}), **({"no_cancel_ok": True} if b.write and b.no_cancel_ok else {})})
        if unknown:
            raise HTTPException(504, {"message": err, "unknown": True})
        if err:
            raise HTTPException(400, {"message": err, "sent": True, **({"cancelled": True} if cancelled else {})} if sent else err)
        # a browser reads numbers as doubles: larger integers go as text
        rows = [[str(v) if isinstance(v, int) and abs(v) > 2 ** 53 - 1 else v for v in row] for row in r.rows]
        # a response of its own: the framework's encoder takes seconds for a wide result, and everybody waits
        return JSONResponse({"columns": r.columns, "rows": rows, "rowcount": r.rowcount, "truncated": r.truncated,
                             "duration_ms": round(r.duration * 1000, 1), "executed_as": user_, "host": x["host_name"]})

    # ---- access layer: ProxySQL (phase 4) ------------------------------------------------
    def layer_or_404(layer_id: int) -> dict:
        l = svc.db.one("SELECT * FROM proxy_layers WHERE id=?", (layer_id,))
        if not l:
            raise HTTPException(404, "접속 계층 없음")
        return l

    def layer_public(l: dict, detail: bool = False) -> dict:
        d = jloads(l["desired_json"], {}) or {}
        o = jloads(l["observed_json"], {}) or {}
        c = svc.db.one("SELECT id, name, topology FROM clusters WHERE id=?", (l["cluster_id"],))
        ins = svc.db.all("SELECT i.id, i.host_id, i.port, i.admin_port, i.version, i.observed_at, h.name AS host_name, h.address, h.lab_safe "
                         "FROM proxy_instances i JOIN hosts h ON h.id=i.host_id WHERE i.layer_id=? ORDER BY i.id", (l["id"],))
        oi = o.get("instances") or {}
        for i in ins:
            x = oi.get(i["host_name"]) or {}
            i["observed"] = x if detail else {k: x.get(k) for k in ("level", "text", "admin_ok", "service", "qps", "ts")}
            i["observed_age_s"] = (time.time() - x["ts"]) if x.get("ts") else None
        out = {"id": l["id"], "name": l["name"], "cluster": c, "status": d.get("status"), "topology": d.get("topology"),
               "policy": {**pxa.DEFAULT_POLICY, **(d.get("policy") or {})}, "hostgroups": pxa.HG, "series": d.get("series"),
               "users": d.get("users") or [], "drained": d.get("drained") or [], "deployed_at": d.get("deployed_at"),
               "verdict": o.get("verdict"), "alerts": o.get("alerts") or [], "cluster_sync": o.get("cluster_sync"),
               "expected_writer": o.get("expected_writer"), "observed_age_s": (time.time() - o["ts"]) if o.get("ts") else None,
               "instances": ins, "stale_topology": bool(c and d.get("topology") and d.get("topology") != c["topology"]),
               "probe_user": pxa.PROBE_USER, "app_port": pxa.APP_PORT, "writer_hint": pxa.WRITER_HINT}
        if detail:
            out["members"] = svc.db.all("SELECT s.id, h.name AS host_name, h.address, s.port FROM services s JOIN hosts h ON h.id=s.host_id "
                                        "WHERE s.cluster_id=? AND s.kind='mariadb' ORDER BY s.id", (l["cluster_id"],))
            jobs_ = svc.db.all("SELECT id, type, title, status, created_at, finished_at, error, result_json FROM jobs WHERE type LIKE 'proxy-%' "
                               "AND (json_extract(params_json, '$.layer_id')=? OR (type='proxy-deploy' AND cluster_id=?)) ORDER BY id DESC LIMIT 30",
                               (l["id"], l["cluster_id"]))
            timeline_given = False
            for j in jobs_:
                r = jloads(j.pop("result_json"), {}) or {}
                keys = ("attempts", "acked", "failed", "gaps", "switches", "lost_acked", "writes_by_backend")
                j["traffic"] = {k: (r.get("traffic") or {}).get(k) for k in keys} if r.get("traffic") else None
                if j["traffic"] and not timeline_given:      # per-second chart only for the latest traffic test
                    j["traffic"]["timeline"] = r["traffic"].get("timeline")
                    timeline_given = True
                j["probes"] = {n: {k: v.get(k) for k in ("ok", "problems", "distribution", "raw", "writer", "readers", "error")} for n, v in (r.get("probes") or {}).items()} or None
                j["client"] = r.get("client")
                j["sync"] = r.get("sync")
                j["recovered_s"] = r.get("recovered_s")
            out["jobs"] = jobs_
            out["role_jobs"] = svc.db.all("SELECT id, type, title, status, created_at, finished_at, json_extract(result_json, '$.proxy_follow') AS proxy_follow "
                                          "FROM jobs WHERE cluster_id=? AND type IN ('switchover','failover','rejoin','galera-create','galera-revert','galera-recover') "
                                          "ORDER BY id DESC LIMIT 10", (l["cluster_id"],))
            for j in out["role_jobs"]:
                j["proxy_follow"] = jloads(j["proxy_follow"], None) if j["proxy_follow"] else None
            out["events"] = svc.db.all("SELECT * FROM events WHERE scope=? ORDER BY id DESC LIMIT 40", (f"proxy:{l['id']}",))
            out["interval_s"] = 5
        return out

    @app.get("/api/proxies")
    def proxies(u: dict = Depends(user)):
        return [layer_public(l) for l in svc.db.all("SELECT * FROM proxy_layers ORDER BY id")]

    @app.get("/api/proxies/{layer_id}")
    def proxy_detail(layer_id: int, u: dict = Depends(user)):
        return layer_public(layer_or_404(layer_id), detail=True)

    @app.get("/api/proxies/{layer_id}/forget-impact")
    def proxy_forget_impact(layer_id: int, u: dict = Depends(admin)):
        return unregister(unreg.layer_impact, layer_id)

    @app.post("/api/proxies/{layer_id}/forget")
    def forget_proxy(layer_id: int, b: Forget, u: dict = Depends(admin)):
        """Remove an access layer from DBOC's metadata only. The ProxySQL servers keep running and serving applications."""
        return unregister(unreg.forget_layer, layer_id, b.confirm, u["username"])

    class ProxyPolicy(BaseModel):
        read_split: bool | None = None
        reads_on_writer: bool | None = None
        max_lag_s: int | None = Field(None, ge=0, le=3600)
        max_writers: int | None = Field(None, ge=1, le=9)
        max_transactions_behind: int | None = Field(None, ge=0, le=1000000)

    class ProxyDeploy(BaseModel):
        host_ids: list[int]
        name: str | None = Field(None, max_length=41)
        policy: ProxyPolicy | None = None

    @app.post("/api/clusters/{cluster_id}/proxy")
    async def proxy_deploy(cluster_id: int, b: ProxyDeploy, u: dict = Depends(admin)):
        cluster_or_404(cluster_id)
        pol = {k: v for k, v in (b.policy.model_dump() if b.policy else {}).items() if v is not None}
        return await create_job("proxy-deploy", {"cluster_id": cluster_id, "host_ids": b.host_ids, "name": b.name, "policy": pol}, u["username"])

    @app.post("/api/proxies/{layer_id}/configure")
    async def proxy_configure(layer_id: int, b: ProxyPolicy, u: dict = Depends(admin)):
        layer_or_404(layer_id)
        pol = {k: v for k, v in b.model_dump().items() if v is not None}
        return await create_job("proxy-configure", {"layer_id": layer_id, "policy": pol}, u["username"])

    class ProxyBackend(BaseModel):
        service_id: int
        action: str = Field(pattern="^(drain|online)$")

    @app.post("/api/proxies/{layer_id}/backend")
    async def proxy_backend(layer_id: int, b: ProxyBackend, u: dict = Depends(changer)):
        layer_or_404(layer_id)
        return await create_job("proxy-backend", {"layer_id": layer_id, "service_id": b.service_id, "action": b.action}, u["username"])

    class ProxyUser(BaseModel):
        action: str = Field(pattern="^(add|remove)$")
        username: str = Field(min_length=3, max_length=32)
        database: str | None = Field(None, max_length=64)
        privileges: str | None = Field(None, pattern="^(rw|ro)$")
        password: str | None = Field(None, max_length=128)

    @app.post("/api/proxies/{layer_id}/users")
    async def proxy_user(layer_id: int, b: ProxyUser, u: dict = Depends(admin)):
        layer_or_404(layer_id)
        prm = {"layer_id": layer_id, "action": b.action, "username": b.username, "database": b.database, "privileges": b.privileges}
        if b.action == "add":
            prm["secret_password"] = b.password or ""
        return await create_job("proxy-user", prm, u["username"])

    class ProxyService(BaseModel):
        action: str = Field(pattern="^(start|stop|restart|crash|crash-hold)$")

    @app.post("/api/proxy-instances/{instance_id}/service")
    async def proxy_service(instance_id: int, b: ProxyService, u: dict = Depends(changer)):
        if not svc.db.one("SELECT 1 AS x FROM proxy_instances WHERE id=?", (instance_id,)):
            raise HTTPException(404, "ProxySQL 인스턴스 없음")
        return await create_job("proxy-service", {"instance_id": instance_id, "action": b.action}, u["username"])

    @app.post("/api/proxies/{layer_id}/check")
    async def proxy_check(layer_id: int, u: dict = Depends(changer)):
        layer_or_404(layer_id)
        busy = svc.db.one("SELECT id FROM jobs WHERE type='proxy-check' AND status IN ('queued','running','verifying') "
                          "AND json_extract(params_json, '$.layer_id')=?", (layer_id,))
        if busy:
            raise HTTPException(409, f"라우팅 점검(작업 #{busy['id']})이 이미 진행 중입니다")
        return await create_job("proxy-check", {"layer_id": layer_id}, u["username"])

    class ProxyTraffic(BaseModel):
        seconds: int = Field(60, ge=10, le=600)
        rate: float = Field(5, ge=1, le=50)

    @app.post("/api/proxies/{layer_id}/traffic")
    async def proxy_traffic(layer_id: int, b: ProxyTraffic, u: dict = Depends(changer)):
        layer_or_404(layer_id)
        busy = svc.db.one("SELECT id FROM jobs WHERE type='proxy-traffic' AND status IN ('queued','running','verifying') "
                          "AND json_extract(params_json, '$.layer_id')=?", (layer_id,))
        if busy:
            raise HTTPException(409, f"트래픽 시험(작업 #{busy['id']})이 이미 진행 중입니다")
        return await create_job("proxy-traffic", {"layer_id": layer_id, "seconds": b.seconds, "rate": b.rate}, u["username"])

    # ---- operations timeline ----------------------------------------------------------------
    @app.get("/api/events")
    def events(limit: int = 100, scope: str | None = None, since: float | None = None, u: dict = Depends(user)):
        """One timeline: collector-observed transitions (ProxySQL, Galera, backups, scheduler), host state changes and
        finished change jobs. Every row says where it came from."""
        limit = max(1, min(limit, 500))
        since = since or 0
        out = []
        q_scope = " AND scope=?" if scope else ""
        for e in svc.db.all(f"SELECT * FROM events WHERE ts>=?{q_scope} ORDER BY id DESC LIMIT ?", (since, *( [scope] if scope else []), limit)):
            out.append({"ts": e["ts"], "source": e["source"], "severity": e["severity"], "scope": e["scope"], "title": e["title"], "detail": e["detail"]})
        if not scope or scope.startswith("host:"):
            hq = " AND e.host_id=?" if scope else ""
            hp = [int(scope.split(":")[1])] if scope else []
            for e in svc.db.all(f"SELECT e.*, h.name FROM host_events e JOIN hosts h ON h.id=e.host_id WHERE e.ts>=?{hq} ORDER BY e.id DESC LIMIT ?",
                                (since, *hp, limit)):
                sev = "bad" if e["to_state"] in ("unreachable", "down", "blocked", "fenced") else "warn" if e["to_state"] in ("degraded", "maintenance", "configuring") else "good" if e["to_state"] in ("operational", "ready") else "info"
                out.append({"ts": e["ts"], "source": "host", "severity": sev, "scope": f"host:{e['host_id']}",
                            "title": f"{e['name']} 상태 {STATE_LABELS.get(e['from_state'], e['from_state'] or '-')} → {STATE_LABELS.get(e['to_state'], e['to_state'])}",
                            "detail": e["reason"]})
        if not scope:
            for j in svc.db.all("SELECT id, type, title, status, finished_at, error, created_by FROM jobs WHERE finished_at>=? AND status IN "
                                "('succeeded','failed','interrupted') AND type NOT IN ('preflight','proxy-check') ORDER BY finished_at DESC LIMIT ?",
                                (since, limit)):
                out.append({"ts": j["finished_at"], "source": "job", "severity": "good" if j["status"] == "succeeded" else "bad",
                            "scope": f"job:{j['id']}", "title": f"작업 #{j['id']} {j['title']} — {j['status']}",
                            "detail": (j["error"] or "") + (f" (실행: {j['created_by']})" if j["created_by"].startswith("scheduler") else "")})
        out.sort(key=lambda x: x["ts"] or 0, reverse=True)
        return out[:limit]

    # ---- backup policies / storage (phase 4) -------------------------------------------------
    class BackupPolicyReq(BaseModel):
        interval_min: int = Field(ge=10, le=10080)
        keep: int = Field(ge=1, le=100)
        verify: bool = True
        enabled: bool = True

    @app.get("/api/backup-policies")
    def backup_policies(u: dict = Depends(user)):
        rows = svc.db.all("SELECT p.*, c.name AS cluster_name FROM backup_policies p JOIN clusters c ON c.id=p.cluster_id ORDER BY p.id")
        for r in rows:
            r["backups"] = svc.db.one("SELECT COUNT(*) AS n, SUM(CASE WHEN pruned_at IS NULL THEN size ELSE 0 END) AS bytes, "
                                      "SUM(CASE WHEN pruned_at IS NOT NULL THEN 1 ELSE 0 END) AS pruned FROM backups WHERE policy_id=?", (r["id"],))
        return rows

    @app.post("/api/clusters/{cluster_id}/backup-policy")
    def backup_policy_set(cluster_id: int, b: BackupPolicyReq, u: dict = Depends(admin)):
        c = cluster_or_404(cluster_id)
        if c["mode"] != "managed":
            raise HTTPException(409, "관리 클러스터만 예약 백업을 둡니다")
        now = time.time()
        row = svc.db.one("SELECT * FROM backup_policies WHERE cluster_id=?", (cluster_id,))
        if row:
            svc.db.execute("UPDATE backup_policies SET interval_min=?, keep=?, verify=?, enabled=?, next_run_at=? WHERE id=?",
                           (b.interval_min, b.keep, int(b.verify), int(b.enabled), (row["last_run_at"] or now) + b.interval_min * 60, row["id"]))
            pid = row["id"]
        else:
            pid = svc.db.insert("INSERT INTO backup_policies(cluster_id, enabled, interval_min, keep, verify, created_by, created_at, next_run_at) "
                                "VALUES (?,?,?,?,?,?,?,?)", (cluster_id, int(b.enabled), b.interval_min, b.keep, int(b.verify), u["username"], now,
                                                            now + b.interval_min * 60))
        svc.db.audit(u["username"], "backup.policy", c["name"], b.model_dump())
        return svc.db.one("SELECT * FROM backup_policies WHERE id=?", (pid,))

    @app.post("/api/backup-policies/{policy_id}/run")
    async def backup_policy_run(policy_id: int, u: dict = Depends(changer)):
        pol = svc.db.one("SELECT * FROM backup_policies WHERE id=?", (policy_id,))
        if not pol:
            raise HTTPException(404, "정책 없음")
        if svc.db.one("SELECT id FROM jobs WHERE type IN ('backup','backup-verify') AND status IN ('awaiting-approval','queued','running','verifying') "
                      "AND json_extract(params_json, '$.policy_id')=?", (policy_id,)):
            raise HTTPException(409, "이 정책의 백업/검증이 이미 진행 중입니다")
        try:
            jid = await svc.scheduler.run_now(pol, actor=u["username"])
        except (StepFailed, SSHError) as e:
            raise unreachable(e)
        if not jid:
            raise HTTPException(409, "백업 계획이 거부되었습니다 — 이벤트에서 이유를 확인하세요")
        return job_detail(jid)

    @app.get("/api/backups/storage")
    def backup_storage(u: dict = Depends(user)):
        import shutil as _sh
        from .mariadb.backup import backup_root
        root = backup_root()
        du = _sh.disk_usage(root)
        on_disk = 0
        for f in root.rglob("*"):
            if f.is_file():
                on_disk += f.stat().st_size
        by = svc.db.all("SELECT c.name AS cluster, b.purpose, COUNT(*) AS n, SUM(b.size) AS bytes FROM backups b LEFT JOIN clusters c ON c.id=b.cluster_id "
                        "WHERE b.status='ok' AND b.pruned_at IS NULL GROUP BY c.name, b.purpose ORDER BY 1, 2")
        return {"root": str(root), "used_bytes": on_disk, "fs_total": du.total, "fs_free": du.free, "by_purpose": by,
                "scheduler_tick": svc.scheduler.last_tick}

    # ---- overview / audit -----------------------------------------------------------
    @app.get("/api/overview")
    def overview(u: dict = Depends(user)):
        hosts = svc.db.all("SELECT state, COUNT(*) AS n FROM hosts GROUP BY state")
        return {
            "hosts": {r["state"]: r["n"] for r in hosts},
            "state_labels": STATE_LABELS,
            "clusters": svc.db.one("SELECT COUNT(*) AS n FROM clusters")["n"],
            "active_jobs": svc.db.all("SELECT id, title, status FROM jobs WHERE status IN ('awaiting-approval','queued','running','verifying') ORDER BY id DESC"),
            "recent_jobs": svc.db.all("SELECT id, title, status, finished_at FROM jobs WHERE status IN ('succeeded','failed','interrupted','cancelled') ORDER BY id DESC LIMIT 8"),
            # the last value that was stored, not the last attempt: with every server down or a full disk the loops still run
            "collector": {k: svc.db.one("SELECT MAX(ts) AS t FROM observations WHERE name=? AND error IS NULL", (n,))["t"] for k, n in (("sql", "mariadb"), ("os", "os"))},
            "controller": {"ip": s.controller_ip, "port": s.listen_port},
            "now": time.time(),
        }

    @app.get("/api/audit")
    def audit(limit: int = 200, u: dict = Depends(admin)):
        return svc.db.all("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (min(limit, 1000),))

    # ---- static UI ---------------------------------------------------------------------
    mimetypes.add_type("image/webp", ".webp")  # not in every distro mime table; nosniff needs the right type
    mimetypes.add_type("font/woff2", ".woff2")  # fonts of the shared foundation (Pretendard, JetBrains Mono)
    app.mount("/static", _StaticGzip(StaticFiles(directory=STATIC)), name="static")

    @app.get("/")
    def index():
        return Response(_versioned_index(), media_type="text/html; charset=utf-8")

    # Public Security & Trust summary (read-only, no session): the static record that 제품 소개 shows after sign-in.
    @app.get("/trust")
    def trust_page():
        return Response(_versioned_index("trust.html"), media_type="text/html; charset=utf-8")

    return app


_COMMENT_RE = re.compile(r"(/\*.*?\*/)|(--[^\n]*)|(#[^\n]*)", re.S)
_READ_RE = re.compile(r"^\s*(SELECT|SHOW|DESC|DESCRIBE|EXPLAIN|WITH)\b", re.I)


def strip_sql(sql: str) -> str:
    """Remove comments outside string literals is complex; we strip only leading comments and
    reject executable comments (/*! ... */) which could hide statements."""
    s = sql.strip()
    if "/*!" in s or "/*M!" in s:
        raise HTTPException(400, "실행형 주석(/*! */)은 허용하지 않습니다")
    while True:
        m = _COMMENT_RE.match(s)
        if not m:
            break
        s = s[m.end():].lstrip()
    return s


def is_read_statement(stmt: str) -> bool:
    if not _READ_RE.match(stmt):
        return False
    # SELECT ... INTO OUTFILE/DUMPFILE writes files on the server; SELECT ... FOR UPDATE takes locks.
    # Conservative: reject if either the raw text or the normalized text (comments removed) matches.
    return not any(_write_like(t) for t in (stmt.upper(), _strip_comments_outside_literals(stmt).upper()))


def _write_like(text: str) -> bool:
    """Linear token scan (no backtracking): an INTO before some OUTFILE/DUMPFILE, INTO @var, or a FOR before
    some UPDATE. Deliberately broad — a false positive only refuses a read."""
    words = re.findall(r"[A-Z_]+|@", text)
    first_into = first_for = None
    for i, w in enumerate(words):
        if w == "INTO":
            first_into = i if first_into is None else first_into
            if i + 1 < len(words) and words[i + 1] == "@":
                return True
        elif w in ("OUTFILE", "DUMPFILE") and first_into is not None:
            return True
        elif w == "FOR":
            first_for = i if first_for is None else first_for
        elif w == "UPDATE" and first_for is not None:
            return True
    return False


def _strip_comments_outside_literals(stmt: str) -> str:
    """One pass, MariaDB-like quoting: drop comments, blank '...' / "..." literals and `...` identifiers
    (backslash escapes only inside quote literals, doubled quotes allowed). Unterminated quote -> raise."""
    out, i, n = [], 0, len(stmt)
    while i < n:
        c = stmt[i]
        if c in "'\"`":
            j = i + 1
            while j < n:
                if c != "`" and stmt[j] == "\\":
                    j += 2; continue
                if stmt[j] == c:
                    if j + 1 < n and stmt[j + 1] == c:  # doubled quote
                        j += 2; continue
                    break
                j += 1
            if j >= n:
                raise HTTPException(400, "따옴표가 닫히지 않은 문장입니다")
            out.append(c + c); i = j + 1; continue
        if stmt.startswith("/*", i):
            j = stmt.find("*/", i + 2); i = n if j < 0 else j + 2; out.append(" "); continue
        if c == "#" or (stmt.startswith("--", i) and (i + 2 >= n or stmt[i + 2] in " \t\n")):
            j = stmt.find("\n", i); i = n if j < 0 else j; out.append(" "); continue
        out.append(c); i += 1
    return "".join(out)


async def _read_only_query(host, port, user, pw, stmt):
    return await asyncio.get_running_loop().run_in_executor(sqlexec.CONSOLE, sqlexec.read_only, host, port, user, pw, stmt)


# ---- static delivery: content-hashed URLs + gzip (static only; API responses are never compressed,
# so secrets in them can't be probed through compression side channels) ----
_INDEX_CACHE: dict = {}


def _versioned_index(page: str = "index.html") -> str:
    import hashlib
    names = ("app.css", "app.js", "dboc.brand.css", "brand/maestro-tab.png", "hn/dist/hn-boot.js", "hn/dist/hn-foundation.js", "hn/dist/hn-fonts.css",
             "hn/dist/hn-foundation.css", "trust-public.js")
    looks = tuple(sorted((STATIC / "skins").glob("*.css")))          # DBOC's rules for a chosen design: {} in the page is its name
    key = tuple((STATIC / n).stat().st_mtime_ns for n in names + (page,)) + tuple(p.stat().st_mtime_ns for p in looks)
    cached = _INDEX_CACHE.get(page)
    if not cached or cached[0] != key:
        html = (STATIC / page).read_text()
        for n in names:
            v = hashlib.sha256((STATIC / n).read_bytes()).hexdigest()[:12]
            html = html.replace(f'"/static/{n}"', f'"/static/{n}?v={v}"')
        v = hashlib.sha256(b"".join(p.read_bytes() for p in looks)).hexdigest()[:12]
        html = html.replace('/static/skins/{}.css"', f'/static/skins/{{}}.css?v={v}"')
        cached = _INDEX_CACHE[page] = (key, html)
    return cached[1]


class _StaticGzip:
    def __init__(self, app):
        self.gz = GZipMiddleware(app, minimum_size=1024)

    async def __call__(self, scope, receive, send):
        await self.gz(scope, receive, send)
