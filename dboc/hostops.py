"""Host identity cleanup (VM-clone leftovers): hostname + /etc/hosts 127.0.1.1 line + machine-id.

Why it is safe for a managed DB node (checked before and after, never assumed):
- SSH host keys live in /etc/ssh and are not touched, so DBOC's pinned fingerprint stays valid.
- IPv4 must be static (NetworkManager 'manual'): a new machine-id can change a DHCP client id.
- MariaDB keeps running; report_host/log_bin/relay_log names in 60-dboc.cnf are explicit, not
  hostname-derived. The MainPID is compared before/after to prove no restart happened.
- Old values are saved on the node (/var/lib/dboc-backup/identity-<ts>/) and in the job result,
  with the exact rollback commands.
"""
from __future__ import annotations

import re
import time

from .db import jdumps
from .jobs import JobContext, JobDefinition, PlanBlocked, Step, StepFailed
from .preflight import controller_identity
from .ssh import q

HOSTNAME_RE = re.compile(r"^(?=.{1,63}$)[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
BACKUP = "/var/lib/dboc-backup"


async def _snapshot(ssh) -> dict:
    r = await ssh.run("hostname; cat /etc/machine-id; grep -m1 '^127\\.0\\.1\\.1' /etc/hosts || echo -; "
                      "ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub | cut -d' ' -f2; "
                      "systemctl show mariadb -p MainPID --value 2>/dev/null || echo 0; "
                      "readlink /var/lib/dbus/machine-id || echo -", sudo=True)
    lines = (r.stdout.strip().splitlines() + ["-"] * 6)[:6]
    return {"hostname": lines[0], "machine_id": lines[1], "hosts_line": lines[2], "ssh_ed25519": lines[3],
            "mariadb_pid": lines[4], "dbus_link": lines[5]}


async def _plan(ctx: JobContext) -> dict:
    p, h = ctx.params, ctx.host
    if not h or not h["hostkey_public"]:
        raise PlanBlocked("호스트 키를 먼저 신뢰해야 합니다.")
    new = (p.get("new_hostname") or "").strip().lower()
    if not HOSTNAME_RE.match(new):
        raise PlanBlocked("호스트명은 영문 소문자·숫자·하이픈, 63자 이하여야 합니다.")
    p["new_hostname"] = new
    p["regenerate_machine_id"] = bool(p.get("regenerate_machine_id", True))
    ssh = await ctx.ssh()
    cur = await _snapshot(ssh)
    # Per active connection: method + addresses. The managed address must sit on a 'manual' connection.
    r = await ssh.run("for c in $(nmcli -g UUID connection show --active 2>/dev/null); do "
                      "echo \"$(nmcli -g ipv4.method connection show \"$c\") $(nmcli -g IP4.ADDRESS connection show \"$c\" | tr '\\n' ' ')\"; done", log=False)
    ctx.log("info", "활성 연결(ipv4.method 주소): " + r.stdout.strip().replace("\n", " | "))
    line = next((l for l in r.stdout.splitlines() if (h["address"] + "/") in l), "")
    if not line:
        raise PlanBlocked(f"관리 주소 {h['address']}가 NetworkManager 활성 연결에서 확인되지 않습니다.", [r.stdout])
    if not line.startswith("manual "):
        raise PlanBlocked("IPv4가 정적(manual)으로 확인되지 않습니다 — machine-id 변경이 DHCP 주소에 영향을 줄 수 있어 중단합니다.",
                          [line])
    if cur["dbus_link"] not in ("/etc/machine-id", "-"):
        raise PlanBlocked("/var/lib/dbus/machine-id가 /etc/machine-id 링크가 아닙니다 — 수동 확인 필요", [cur["dbus_link"]])
    others = [o["name"] for o in ctx.db.all("SELECT name, facts_json FROM hosts WHERE id<>?", (h["id"],))
              if f'"hostname": "{new}"' in (o["facts_json"] or "")]
    if others:
        raise PlanBlocked(f"다른 등록 호스트가 이미 hostname '{new}'을 사용합니다: {others}")
    ctl = controller_identity()
    ctx.data["before"] = cur
    return {
        "summary": f"{h['name']}: hostname '{cur['hostname']}' → '{new}'"
                   + (", machine-id 재생성" if p["regenerate_machine_id"] else ""),
        "target": {"host": h["name"], "address": h["address"]},
        "current": {**cur, "controller_hostname": ctl.get("hostname"),
                    "controller_machine_id_same": ctl.get("machine_id") == cur["machine_id"]},
        "changes": [
            {"kind": "backup", "path": f"{BACKUP}/identity-<ts>/", "detail": "machine-id, hostname, hosts 원본 보관"},
            {"kind": "hostname", "detail": f"hostnamectl set-hostname {new}"},
            {"kind": "file", "path": "/etc/hosts", "detail": f"127.0.1.1 줄 → '127.0.1.1\\t{new}' (없으면 추가)"},
        ] + ([{"kind": "machine-id", "detail": "rm /etc/machine-id && systemd-machine-id-setup; systemctl restart systemd-journald"}]
             if p["regenerate_machine_id"] else []),
        "not_changed": "SSH 호스트 키, IP(정적), sshd 설정, MariaDB 서비스·데이터(재시작 없음), DBOC 신뢰 지문",
        "data_impact": "없음 — DB 데이터와 설정 파일은 건드리지 않습니다",
        "downtime": "없음 (SSH·MariaDB 재시작 없음; journald만 재시작)",
        "rollback": _rollback_text(cur, "<ts>"),
    }


def _rollback_text(cur: dict, ts: str) -> str:
    return (f"sudo cp -a {BACKUP}/identity-{ts}/machine-id /etc/machine-id && "
            f"sudo cp -a {BACKUP}/identity-{ts}/hosts /etc/hosts && "
            f"sudo hostnamectl set-hostname {cur['hostname']} && sudo systemctl restart systemd-journald")


def _steps(ctx: JobContext) -> list[Step]:
    p = ctx.params

    async def backup(ctx: JobContext):
        ssh = await ctx.ssh()
        before = await _snapshot(ssh)
        ctx.data["before"] = before
        ts = time.strftime("%Y%m%d-%H%M%S")
        ctx.data["ts"] = ts
        d = f"{BACKUP}/identity-{ts}"
        r = await ssh.run(f"install -d -m 0700 {q(d)} && cp -a /etc/machine-id /etc/hosts /etc/hostname {q(d)}/ && ls -l {q(d)}", sudo=True)
        if not r.ok:
            raise StepFailed("원본 백업 실패", r.stderr)
        ctx.result["before"] = before
        ctx.result["rollback"] = _rollback_text(before, ts)
        return f"{d} (hostname={before['hostname']}, machine-id={before['machine_id'][:12]}…, mariadb PID {before['mariadb_pid']})"

    async def set_hostname(ctx: JobContext):
        ssh = await ctx.ssh()
        new = p["new_hostname"]
        r = await ssh.run(f"hostnamectl set-hostname {q(new)} && "
                          f"if grep -q '^127\\.0\\.1\\.1' /etc/hosts; then sed -i 's/^127\\.0\\.1\\.1.*/127.0.1.1\\t'{q(new)}'/' /etc/hosts; "
                          f"else printf '127.0.1.1\\t%s\\n' {q(new)} >> /etc/hosts; fi && hostname && grep '^127\\.0\\.1\\.1' /etc/hosts", sudo=True)
        if not r.ok or new not in r.stdout:
            raise StepFailed("hostname 변경 실패", r.stderr or r.stdout)
        r = await ssh.run("sudo -n true 2>&1 | head -2; echo rc=$?", log=True)
        if "unable to resolve" in r.stdout:
            raise StepFailed("sudo가 새 호스트명을 해석하지 못합니다 (/etc/hosts 확인)", r.stdout)
        return f"hostname={new}, /etc/hosts 127.0.1.1 갱신"

    async def machine_id(ctx: JobContext):
        if not p["regenerate_machine_id"]:
            return "요청하지 않음 (건너뜀)"
        ssh = await ctx.ssh()
        old = ctx.data["before"]["machine_id"]
        r = await ssh.run("rm -f /etc/machine-id && systemd-machine-id-setup && cat /etc/machine-id && "
                          "systemctl restart systemd-journald && systemctl is-active systemd-journald", sudo=True)
        new = (r.stdout.strip().splitlines() or [""])[-2] if r.ok else ""
        if not r.ok or not re.fullmatch(r"[0-9a-f]{32}", new) or new == old:
            # never leave the node without a machine-id: restore the backup
            await ssh.run(f"test -s /etc/machine-id || cp -a {BACKUP}/identity-{ctx.data['ts']}/machine-id /etc/machine-id", sudo=True)
            raise StepFailed("machine-id 재생성 실패 — 원본을 복원했습니다", r.stderr or r.stdout)
        return f"{old[:12]}… → {new[:12]}…, journald 재시작"

    async def verify(ctx: JobContext):
        await ctx.close()  # prove a *fresh* SSH session works with the same pinned host key
        ssh = await ctx.ssh()
        after = await _snapshot(ssh)
        before = ctx.data["before"]
        problems = []
        if after["hostname"] != p["new_hostname"]:
            problems.append(f"hostname={after['hostname']}")
        if after["ssh_ed25519"] != before["ssh_ed25519"]:
            problems.append("SSH 호스트 키가 바뀜")
        if before["mariadb_pid"] not in ("0", "-") and after["mariadb_pid"] != before["mariadb_pid"]:
            problems.append(f"MariaDB PID 변경 {before['mariadb_pid']}→{after['mariadb_pid']} (재시작 발생)")
        ctl = controller_identity()
        if p["regenerate_machine_id"] and after["machine_id"] == ctl.get("machine_id"):
            problems.append("machine-id가 여전히 Controller와 같음")
        r = await ssh.run(f"ip -4 -o addr show scope global | grep -c {q(ctx.host['address'] + '/')}", log=False)
        if r.stdout.strip() in ("", "0"):
            problems.append("관리 IP가 사라짐")
        if problems:
            raise StepFailed("검증 실패: " + "; ".join(problems), "작업 결과의 rollback 명령으로 되돌릴 수 있습니다.")
        ctx.result["after"] = after
        # keep stored facts current so Preflight uniqueness checks see the new identity
        import json
        f = json.loads(ctx.host["facts_json"] or "{}")
        f.update(hostname=after["hostname"], machine_id=after["machine_id"])
        ctx.db.execute("UPDATE hosts SET facts_json=? WHERE id=?", (jdumps(f), ctx.host["id"]))
        return (f"새 SSH 세션 OK(호스트 키 동일 {after['ssh_ed25519'][:20]}…), hostname={after['hostname']}, "
                f"machine-id {after['machine_id'][:12]}…, MariaDB PID {after['mariadb_pid']} 유지, IP 유지")

    return [
        Step("backup", "현재 식별자 기록·원본 백업", backup),
        Step("hostname", "hostname·/etc/hosts 변경", set_hostname),
        Step("machine_id", "machine-id 재생성·journald 재시작", machine_id),
        Step("verify", "새 SSH 세션·호스트 키·IP·MariaDB 무중단 검증", verify, verify=True),
    ]


HOST_IDENTITY = JobDefinition(
    type="host-identity", plan=_plan, steps=_steps,
    title=lambda ctx: f"호스트 식별자 정리: {ctx.host['name']} → {ctx.params.get('new_hostname')}",
    risk="medium", requires_approval=True, changes_remote=True,
)
