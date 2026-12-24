#!/usr/bin/env python3
"""Security & Trust: validate the public verification record and build docs/SECURITY_AND_TRUST.md from it.

The record dboc/static/trust/security-trust.json is the single source for the web screen (제품 소개),
the pre-login page (/trust) and the public report. Edit the record, then run:
    python3 -I scripts/build_trust_report.py            # validate + write docs/SECURITY_AND_TRUST.md
    python3 -I scripts/build_trust_report.py --check    # validate + fail if the report is out of date (used by tests)
No network, no Controller data, standard library only."""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "dboc" / "static" / "trust" / "security-trust.json"
REPORT = ROOT / "docs" / "SECURITY_AND_TRUST.md"

STATUSES = ["PASS", "FAIL", "NOT TESTED", "N/A", "BLOCKED", "RETEST REQUIRED", "DEFERRED", "MITIGATED", "ACCEPTED RISK"]
AREAS = [("01", "sast", "SAST"), ("02", "sca", "SCA"), ("03", "secret", "Secret Scanning"), ("04", "dast", "DAST"),
         ("05", "malware", "Malware Scanning"), ("06", "network", "Network Analysis"), ("07", "behavior", "Behavior Analysis"),
         ("08", "integrity", "Integrity Check"), ("09", "input", "Input Validation"), ("10", "access", "Access Control")]
# results that claim a check was carried out: they need a date, versioned tools and evidence
RAN = {"PASS", "FAIL", "MITIGATED", "ACCEPTED RISK", "RETEST REQUIRED"}
NOT_RUN = {"NOT TESTED", "N/A", "BLOCKED", "DEFERRED"}
FINDING_STATES = {"fixed": "수정됨", "accepted": "위험 수용", "open": "미해결", "false_positive": "오탐"}
SEVERITIES = ["Critical", "High", "Medium", "Low", "Info"]
# nothing internal in a public record: lab addresses, home paths, key material, password assignments
FORBIDDEN = [(r"\b(10|192\.168|172\.(1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b", "private IPv4 address"),
             (r"/home/[a-z_][\w-]*", "home directory path"), (r"-----BEGIN [A-Z ]*PRIVATE KEY", "private key"),
             (r"(?i)\b(password|passwd|secret|token)\s*[=:]\s*\S{6,}", "credential assignment"),
             (r"INITIAL_ADMIN_PASSWORD|master\.key", "secret file name")]


def load():
    return json.loads(DATA.read_text(encoding="utf-8"))


def validate(d):
    errs = []
    e = errs.append
    raw = DATA.read_text(encoding="utf-8")
    for rx, what in FORBIDDEN:
        m = re.search(rx, raw)
        if m:
            e(f"public record contains a {what}: {m.group(0)[:40]!r}")
    for k in ("schema", "product", "version", "record", "stage", "valid_days", "repository", "scope", "statuses", "checks",
              "product_checks", "findings", "residual_risks", "functional_tests", "limits"):
        if k not in d:
            e(f"missing field {k}")
    if errs:
        return errs
    if [s["id"] for s in d["statuses"]] != STATUSES:
        e("statuses must list the nine standard states in the standard order")
    if not re.fullmatch(r"[0-9a-f]{40}", d["record"].get("basis_commit", "")):
        e("record.basis_commit must be a full commit hash")
    ver = (ROOT / "VERSION").read_text().strip()
    if d["version"] != ver:
        e(f"record version {d['version']} differs from VERSION {ver}")
    got = [(c.get("id"), c.get("key"), c.get("area")) for c in d["checks"]]
    if got != AREAS:
        e(f"checks must be the ten common areas in order, got {got}")

    def ran_ok(c, where):
        st = c.get("status")
        if st not in STATUSES:
            e(f"{where}: unknown status {st!r}")
            return
        if st in RAN:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", c.get("date") or ""):
                e(f"{where}: {st} needs the date it was checked")
            if not c.get("tools") or not all(t.get("name") for t in c["tools"]):
                e(f"{where}: {st} needs the tools that were run")
            if not c.get("evidence"):
                e(f"{where}: {st} needs public evidence")
            if not c.get("commit"):
                e(f"{where}: {st} needs the commit that was checked")
        if st in NOT_RUN and (c.get("date") or c.get("tools")):
            e(f"{where}: {st} must not carry a check date or tools (nothing ran)")

    for c in d["checks"]:
        ran_ok(c, f"check {c['id']}")
        if c["status"] in NOT_RUN and not (c.get("plan") or {}).get("scope"):
            e(f"check {c['id']}: {c['status']} needs a plan (what will be checked, with which tools)")
    for c in d["product_checks"]:
        ran_ok(c, f"product check {c.get('id')}")
    for f in d["findings"]:
        if f.get("severity") not in SEVERITIES:
            e(f"finding {f.get('id')}: severity {f.get('severity')!r}")
        if f.get("state") not in FINDING_STATES:
            e(f"finding {f.get('id')}: state {f.get('state')!r}")
        if f.get("state") == "fixed" and not re.fullmatch(r"[0-9a-f]{7,40}", f.get("fixed_in") or ""):
            e(f"finding {f.get('id')}: fixed needs the commit of the fix")
        if not f.get("retest"):
            e(f"finding {f.get('id')}: needs the retest")
    for t in d["functional_tests"]:
        if not (t.get("date") and t.get("result") and t.get("tools")):
            e(f"functional test {t.get('id')}: needs date, tools and result")
    # every cited document must exist in this repository and be part of the public release: a reader of the public
    # record has to be able to open it (development reports stay private and cannot be evidence)
    for doc in sorted({x["doc"] for x in _evidence(d)}):
        if not (ROOT / doc).exists():
            e(f"cited document does not exist: {doc}")
        elif not public_file(doc):
            e(f"cited document is not in the public release: {doc}")
    return errs


def public_file(path):
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        from make_release import INCLUDE, match
    finally:
        sys.path.pop(0)
    return match(path, INCLUDE)


def _evidence(d):
    for c in d["checks"]:
        yield from (x for x in c.get("related", []) if x.get("doc"))
        yield from c.get("evidence", [])
    for group in ("product_checks", "findings", "functional_tests"):
        for c in d[group]:
            yield from c.get("evidence", [])
    yield from ({"doc": r["doc"]} for r in d["residual_risks"] if r.get("doc"))


def tally(items):
    n = {}
    for c in items:
        n[c["status"]] = n.get(c["status"], 0) + 1
    return " · ".join(f"{s} {n[s]}" for s in STATUSES if s in n)


def link(doc, section=None):
    rel = "../" + doc if not doc.startswith("docs/") else doc[5:]
    label = f"`{doc}`" + (f" — {section}" if section else "")
    return f"[{label}]({rel})"


def build(d):
    rec, repo = d["record"], d["repository"]
    ran = sum(c["status"] not in NOT_RUN for c in d["checks"])
    open_high = sum(f["state"] == "open" and f["severity"] in ("Critical", "High") for f in d["findings"])
    tools = lambda c: ", ".join(f"{t['name']} {t.get('version', '')}".strip() for t in c.get("tools", [])) or "–"
    out = [f"# {d['product']} 보안 검증 현황 (Security & Trust)", "",
           f"> 이 문서는 `{repo['data']}`에서 `scripts/build_trust_report.py`로 만듭니다. 웹 화면(**제품 소개 › Security & Trust**)과",
           "> 로그인 전 공개 요약(`/trust`)도 같은 파일을 읽습니다. 이 문서를 직접 고치지 말고 기록을 고친 뒤 다시 만드세요.", "",
           "이 기록은 안전을 보장하는 인증이 아닙니다. 무엇을 실제로 검사했고, 무엇을 고쳤으며, 무엇을 아직 검사하지 않았는지 적은 것입니다.", "",
           f"**현재 단계: {d['stage']['status']}** — {d['stage']['text']}", "",
           "## 요약", "", "| 항목 | 값 |", "|---|---|",
           f"| 제품 | {d['product']} {d['version']} |",
           f"| 기록 기준 커밋 | `{rec['basis_commit']}` ({rec['basis_commit_date'][:10]}) |",
           f"| 기록일 | {rec['date']} |",
           f"| 공통 검사 실제 실행 | 10개 중 {ran}개 |",
           f"| 공통 검사 상태 | {tally(d['checks'])} |",
           f"| DBOC 특화 검증 상태 | {tally(d['product_checks'])} |",
           f"| 이 목록에 적은 중대(Critical/High) 발견 가운데 미해결 | {open_high or '없음'}{'건' if open_high else ''} |",
           f"| 기록 유효 기간 | 기록일로부터 {d['valid_days']}일 (지나면 화면에 경고) |", "",
           rec["note"], "",
           "## 검증 범위", "", d["scope"], "",
           "## 공통 보안 검사 10개 분야", "",
           "HackNyang Suite 공통 Security Assurance 기준의 10개 분야입니다. 분야마다 범위, 결과, 검증하지 못한 부분, 공개 근거를 적습니다. 검사하지 않은 분야는 계획만 적습니다. ACCEPTED RISK는 통과가 아닙니다.", "",
           "| ID | 분야 | 결과 | 검사 일자 | 도구 |", "|---|---|---|---|---|"]
    for c in d["checks"]:
        planned = ", ".join(c.get("plan", {}).get("tools", []))
        out.append(f"| {c['id']} | {c['area']} — {c['name']} | **{c['status']}** | {c.get('date') or '–'} | {tools(c) if c.get('tools') else ('계획: ' + planned if planned else '–')} |")
    out.append("")
    for c in d["checks"]:
        out += [f"### {c['id']} {c['area']} — {c['name']}: {c['status']}", ""]
        if c.get("plan"):
            out.append(f"- **검증 계획**: {c['plan']['scope']} (도구: {', '.join(c['plan']['tools'])})")
        for key, label in (("scope", "범위"), ("result", "결과"), ("gap", "검증하지 못한 부분")):
            if c.get(key):
                out.append(f"- **{label}**: {c[key]}")
        if c.get("commit"):
            out.append(f"- **검증 커밋**: `{c['commit']}`" + (f" · {c['kind']}" if c.get("kind") else ""))
        if c.get("evidence"):
            out.append("- **근거**: " + ", ".join(link(x["doc"], x.get("section")) for x in c["evidence"]))
        for r in c.get("related", []):
            out.append(f"- **관련 기록(부분, 이 분야의 검사 아님)**: {r['text']}" + (f" {link(r['doc'], r.get('section'))}" if r.get("doc") else ""))
        out.append("")
    out += ["## DBOC 특화 검증", "", "DB 운영 도구라서 따로 확인한 항목입니다. 실제 실행 기록이 있는 것만 PASS입니다.", "",
            "| ID | 검증 | 결과 | 일자 | 검증 커밋 | 환경 | 도구 |", "|---|---|---|---|---|---|---|"]
    for c in d["product_checks"]:
        out.append(f"| {c['id']} | {c['name']} | **{c['status']}** | {c.get('date') or '–'} | {('`' + c['commit'] + '`') if c.get('commit') else '–'} | {c.get('kind') or '–'} | {tools(c)} |")
    out.append("")
    for c in d["product_checks"]:
        out += [f"### {c['id']} {c['name']}: {c['status']}", "", f"- **범위**: {c['scope']}"]
        if c.get("result"):
            out.append(f"- **결과**: {c['result']}")
        out.append(f"- **검증하지 못한 부분**: {c['gap']}")
        if c.get("evidence"):
            out.append("- **근거**: " + ", ".join(link(x["doc"], x.get("section")) for x in c["evidence"]))
        out.append("")
    out += ["## 발견 사항과 수정 이력", "", "위험도는 DBOC 개발 중의 자체 평가입니다. 공격 절차, 내부 주소, 계정 정보는 싣지 않습니다.", "",
            "| ID | 문제 | 위험도 | 발견 | 처리 | 재검사 | 남은 제한 |", "|---|---|---|---|---|---|---|"]
    for f in d["findings"]:
        state = FINDING_STATES[f["state"]] + (f" (`{f['fixed_in']}`)" if f.get("fixed_in") else "")
        out.append(f"| {f['id']} | {f['title']}. {f['risk']} | {f['severity']} | {f['found_on']}, {f['found_by']} | {state}: {f['fix']} | {f['retest']} | {f['residual']} |")
    out += ["", "## 남은 위험", ""]
    out += [f"- **{r['id']}** {r['text']}" + (f" ({link(r['doc'])})" if r.get("doc") else "") for r in d["residual_risks"]]
    out += ["", "## 기능 테스트 기록 (보안 검사 아님)", "", "기능이 설계대로 동작하는지 확인한 기록입니다. 위 공통 보안 검사를 대신하지 않습니다.", "",
            "| ID | 시험 | 환경 | 일자 | 커밋 | 도구 | 결과 |", "|---|---|---|---|---|---|---|"]
    for t in d["functional_tests"]:
        out.append(f"| {t['id']} | {t['name']} | {t['kind']} | {t['date']} | {('`' + t['commit'] + '`') if t.get('commit') else '–'} | {t['tools']} | {t['result']} |")
    out += ["", "## 알려진 한계", ""] + [f"- {x}" for x in d["limits"]]
    out += ["", "## 상태 기준", "", "| 상태 | 의미 |", "|---|---|"] + [f"| {s['id']} | {s['meaning']} |" for s in d["statuses"]]
    out += ["", "## 공개와 연결", "",
            f"- 기록 파일: `{repo['data']}` (웹 화면과 이 문서의 공통 원본)",
            f"- 로그인 전 공개 요약: Controller의 `/trust` (같은 파일을 읽음, 로그인·쿠키 불필요)",
            f"- 저장소: {repo['url']} — {'공개됨' if repo['published'] else '아직 이 기록을 올리지 않음'}. {repo['note']}", ""]
    return "\n".join(out)


def main():
    d = load()
    errs = validate(d)
    if errs:
        print("security-trust.json is not valid:", *errs, sep="\n  - ", file=sys.stderr)
        return 1
    text = build(d)
    if "--check" in sys.argv:
        if not REPORT.exists() or REPORT.read_text(encoding="utf-8") != text:
            print(f"{REPORT.relative_to(ROOT)} is out of date: run python3 -I scripts/build_trust_report.py", file=sys.stderr)
            return 1
        print("security-trust.json valid, report up to date")
        return 0
    REPORT.write_text(text, encoding="utf-8")
    print(f"wrote {REPORT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
