/* Security & Trust — renders the public verification record (static/trust/security-trust.json).
   One module for both places that show it: 제품 소개 (signed in, app.js) and the pre-login page /trust (trust-public.js),
   so the two can never disagree. The Markdown report docs/SECURITY_AND_TRUST.md is built from the same file
   (scripts/build_trust_report.py). HTML strings with every value escaped; no inline style or script (CSP). */

export const TRUST_URL = "/static/trust/security-trust.json";

const ST = {                       // state = colour + glyph + word (shared rule); brand colour is never a state
  PASS: ["good", "✓"], FAIL: ["bad", "✕"], "NOT TESTED": ["none", ""], "N/A": ["none", "–"], BLOCKED: ["warn", "!"],
  "RETEST REQUIRED": ["warn", "↻"], DEFERRED: ["info", "…"], MITIGATED: ["info", "◐"], "ACCEPTED RISK": ["warn", "!"],
};
const NOT_RUN = new Set(["NOT TESTED", "N/A", "BLOCKED", "DEFERRED"]);
const SEV = { Critical: "bad", High: "bad", Medium: "warn", Low: "info", Info: "none" };
const FSTATE = { fixed: ["good", "수정됨"], accepted: ["warn", "위험 수용"], open: ["bad", "미해결"], false_positive: ["none", "오탐"] };

export async function loadTrust() {
  const r = await fetch(TRUST_URL, { cache: "no-cache", credentials: "omit" });
  if (!r.ok) throw new Error(`보안 검증 기록을 읽지 못했습니다 (HTTP ${r.status})`);
  return r.json();
}

const daysSince = (iso) => Math.max(0, Math.floor((Date.now() - Date.parse(`${iso}T00:00:00+09:00`)) / 86400000));

export function renderTrust(d, esc, { publicPage = false } = {}) {
  const repo = d.repository || {};
  const chip = (s) => { const [c, g] = ST[s] || ["none", ""]; return `<span class="st ${c} tst"><i aria-hidden="true">${g}</i>${esc(s)}</span>`; };
  const doc = (x) => {
    if (!x || !x.doc) return "";
    const label = `${x.doc}${x.section ? ` — ${x.section}` : ""}`;
    return repo.published
      ? `<a class="mono" href="${esc(`${repo.url}/blob/${repo.branch || "main"}/${x.doc}`)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>`
      : `<span class="mono" title="GitHub 공개 전: 저장소 안의 경로">${esc(label)}</span>`;
  };
  const tools = (c) => (c.tools || []).map((t) => `${t.name} ${t.version || ""}`.trim()).join(", ");
  const n = {}; d.checks.forEach((c) => { n[c.status] = (n[c.status] || 0) + 1; });
  const ran = d.checks.filter((c) => !NOT_RUN.has(c.status)).length;
  const openHigh = d.findings.filter((f) => f.state === "open" && ["Critical", "High"].includes(f.severity)).length;
  const pc = {}; d.product_checks.forEach((c) => { pc[c.status] = (pc[c.status] || 0) + 1; });
  const age = daysSince(d.record.date);
  const short = d.record.basis_commit.slice(0, 7);
  const kv = (k, v) => (v ? `<dt>${esc(k)}</dt><dd>${v}</dd>` : "");

  /* one cell per common area: untested work is as visible as a pass */
  const strip = `<ol class="tr-strip" aria-label="공통 보안 검사 10개 분야의 상태">${d.checks.map((c) => `<li class="${(ST[c.status] || ["none"])[0]}">
      <button type="button" data-trust-jump="tc-${esc(c.id)}" title="${esc(`${c.id} ${c.area}: ${c.status}`)}"><span class="mono">${esc(c.id)}</span><b>${esc(c.area)}</b>${chip(c.status)}</button></li>`).join("")}</ol>`;

  const checkRow = (c, kind) => `<details class="tr-row" id="${kind}-${esc(c.id)}">
      <summary><span class="tr-id mono">${esc(c.id)}</span><span class="tr-name">${c.area ? `<b>${esc(c.area)}</b> ` : ""}${esc(c.name)}</span>
        <span class="tr-st">${chip(c.status)}</span><span class="tr-date mono">${esc(c.date || "–")}</span><span class="tr-tools">${esc(tools(c) || (c.plan ? `계획: ${c.plan.tools.join(", ")}` : "–"))}</span></summary>
      <dl class="tr-detail">
        ${c.plan ? kv("검증 계획", `${esc(c.plan.scope)} <span class="muted">(도구: ${esc(c.plan.tools.join(", "))})</span>`) : ""}
        ${(c.related || []).length ? kv("관련 기록 (부분)", `<ul class="plain">${c.related.map((r) => `<li>${esc(r.text)}${r.doc ? `<br>${doc(r)}` : ""}</li>`).join("")}</ul><p class="small muted">부분 기록은 이 분야의 검사를 대신하지 않습니다.</p>`) : ""}
        ${c.scope ? kv("범위", esc(c.scope)) : ""}
        ${c.result ? kv("결과", esc(c.result)) : ""}
        ${c.commit ? kv("검증 커밋", `<span class="mono">${esc(c.commit)}</span>${c.kind ? ` · ${esc(c.kind)}` : ""}`) : ""}
        ${c.status !== "NOT TESTED" && tools(c) ? kv("도구와 버전", esc(tools(c))) : ""}
        ${c.gap ? kv("검증하지 못한 부분", esc(c.gap)) : ""}
        ${(c.evidence || []).length ? kv("근거", c.evidence.map(doc).join("<br>")) : ""}
      </dl></details>`;
  const table = (rows, kind, head) => `<div class="tr-table" role="list">
      <div class="tr-head" aria-hidden="true"><span>ID</span><span>${head}</span><span>결과</span><span>일자</span><span>도구</span></div>
      ${rows.map((c) => checkRow(c, kind)).join("")}</div>`;

  const findings = `<div class="tr-table tr-findings">${d.findings.map((f) => { const [fc, fl] = FSTATE[f.state] || ["none", f.state];
      return `<details class="tr-row"><summary><span class="tr-id mono">${esc(f.id)}</span><span class="tr-name">${esc(f.title)}</span>
        <span class="tr-st"><span class="sev ${SEV[f.severity] || "none"}">${esc(f.severity)}</span></span>
        <span class="tr-date mono">${esc(f.found_on)}</span><span class="tr-tools"><span class="st ${fc}"><i aria-hidden="true">${fc === "good" ? "✓" : "!"}</i>${esc(fl)}</span>${f.fixed_in ? ` <span class="mono muted">${esc(f.fixed_in)}</span>` : ""}</span></summary>
        <dl class="tr-detail">${kv("발견", esc(f.found_by))}${kv("위험", esc(f.risk))}${kv("수정", esc(f.fix))}${kv("재검사", esc(f.retest))}${kv("남은 제한", esc(f.residual))}${(f.evidence || []).length ? kv("근거", f.evidence.map(doc).join("<br>")) : ""}</dl></details>`; }).join("")}</div>`;

  const ftests = `<div class="tablewrap"><table class="tr-ftests"><thead><tr><th>시험</th><th>환경</th><th>일자</th><th>커밋</th><th>결과</th></tr></thead><tbody>
      ${d.functional_tests.map((t) => `<tr><td><b>${esc(t.name)}</b><div class="small muted">${esc(t.tools)}</div></td><td class="nowrap">${esc(t.kind)}</td>
        <td class="small num nowrap">${esc(t.date)}</td><td class="mono small">${esc(t.commit || "–")}</td><td class="small">${esc(t.result)}<div class="muted">${esc(t.scope)}</div></td></tr>`).join("")}</tbody></table></div>`;

  const legend = `<dl class="tr-legend">${d.statuses.map((s) => `<div><dt>${chip(s.id)}</dt><dd>${esc(s.meaning)}</dd></div>`).join("")}</dl>`;

  return `<div class="trust">
    ${age > d.valid_days ? `<div class="callout warn"><b>기록한 지 ${age}일이 지났습니다.</b> 이후 바뀐 코드와 새로 알려진 취약점은 반영되지 않았습니다.</div>` : ""}
    <section class="panel tr-top">
      <div class="tr-stage">
        <div class="tr-stage-head"><span class="tr-kicker">Security &amp; Trust</span>${chip(d.stage.status)}</div>
        <h2>공통 보안 검사 10개 분야 중 실제로 실행한 검사 <span class="num">${ran}</span>개</h2>
        <p>${esc(d.stage.text)}</p>
        ${strip}
        <p class="small muted tr-strip-note">칸을 누르면 아래에서 그 분야의 범위·결과·근거(검사하지 않은 분야는 계획)를 엽니다.</p>
      </div>
      <dl class="tr-facts">
        <div><dt>제품</dt><dd>${esc(d.product)} <span class="mono">${esc(d.version)}</span></dd></div>
        <div><dt>기록 기준 커밋</dt><dd class="mono" title="${esc(d.record.basis_commit)}">${esc(short)}</dd></div>
        <div><dt>기록일</dt><dd><span class="num">${esc(d.record.date)}</span> <span class="muted">(${age ? `${age}일 전` : "오늘"})</span></dd></div>
        <div><dt>DBOC 특화 검증</dt><dd>${Object.entries(pc).map(([s, k]) => `${esc(s)} ${k}`).join(" · ")}</dd></div>
        <div><dt>발견·수정 이력</dt><dd>${d.findings.length}건 <span class="muted">(이 목록에 적은 것 가운데 미해결 중대 위험 ${openHigh ? `${openHigh}건` : "없음"})</span></dd></div>
      </dl>
    </section>

    <section class="panel section flush"><div class="section-head"><h2>공통 보안 검사 10개 분야</h2><span class="small muted">HackNyang Suite 공통 Security Assurance 기준</span></div>
      ${table(d.checks, "tc", "분야")}</section>

    <section class="panel section flush"><div class="section-head"><h2>DBOC 특화 검증</h2><span class="small muted">DB 운영 도구라서 따로 확인한 항목 · 실행 기록이 있는 것만 PASS</span></div>
      ${table(d.product_checks, "pc", "검증")}</section>

    <section class="panel section flush"><div class="section-head"><h2>발견 사항과 수정 이력</h2><span class="small muted">위험도는 개발 중 자체 평가 · 공격 절차와 내부 정보는 싣지 않음</span></div>
      ${findings}</section>

    <div class="cols even section">
      <section class="panel"><div class="section-head"><h2>남은 위험</h2></div>
        <ul class="tr-list">${d.residual_risks.map((r) => `<li><span class="mono faint">${esc(r.id)}</span> ${esc(r.text)}</li>`).join("")}</ul></section>
      <section class="panel"><div class="section-head"><h2>검증 범위와 한계</h2></div>
        <p class="small">${esc(d.scope)}</p>
        <ul class="tr-list">${d.limits.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></section>
    </div>

    <section class="panel section flush"><div class="section-head"><h2>기능 테스트 기록</h2><span class="small muted">보안 검사가 아닙니다 · 기능이 설계대로 동작하는지 확인한 기록</span></div>
      ${ftests}</section>

    <section class="panel section"><div class="section-head"><h2>상태 기준</h2><span class="small muted">ACCEPTED RISK와 MITIGATED는 통과가 아닙니다</span></div>${legend}</section>

    <p class="small muted tr-source">이 화면, 로그인 전 공개 요약${publicPage ? "" : ` (<a href="/trust" target="_blank" rel="noopener">/trust</a>)`}, 공개 보고서 ${doc({ doc: repo.report })}는 같은 기록 파일
      <a class="mono" href="${TRUST_URL}" target="_blank" rel="noopener">security-trust.json</a>에서 만듭니다. ${esc(repo.published ? "" : repo.note || "")}</p>
  </div>`;
}

/* strip cells open the matching row below and bring it into view (no hash links: the app router owns location.hash) */
export function bindTrust(root) {
  root.querySelectorAll("[data-trust-jump]").forEach((b) => b.addEventListener("click", () => {
    const row = root.querySelector(`#${CSS.escape(b.dataset.trustJump)}`);
    if (!row) return;
    row.open = true;
    row.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "center" });
    row.querySelector("summary")?.focus({ preventScroll: true });
  }));
}
