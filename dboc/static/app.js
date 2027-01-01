/* HackNyang DBOC Web UI — vanilla JS, no build step.
   Everything rendered comes from the API (real observations). Nothing is mocked; unbuilt features are labelled as such. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const escLines = (v) => esc(v).replace(/\n/g, "<br>");
const p2 = (n) => String(n).padStart(2, "0");
const fmtTime = (t) => { if (!t) return "-"; const d = new Date(t * 1000); return `${p2(d.getHours())}:${p2(d.getMinutes())}:${p2(d.getSeconds())}`; };
/* local time as YYYY-MM-DD HH:MM:SS: one line in every table, sorts as text, the form DB tools use */
const fmtTs = (t) => { if (!t) return "-"; const d = new Date(t * 1000); return `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())} ${fmtTime(t)}`; };
const ago = (t) => { if (!t) return "-"; const s = Math.max(0, Math.round(Date.now() / 1000 - t)); return s < 60 ? `${s}초 전` : s < 3600 ? `${Math.round(s / 60)}분 전` : s < 86400 ? `${Math.round(s / 3600)}시간 전` : `${Math.round(s / 86400)}일 전`; };
const dur = (s) => (s == null ? "-" : s < 60 ? `${s.toFixed(1)}초` : s < 3600 ? `${Math.floor(s / 60)}분 ${Math.round(s % 60)}초` : s < 86400 ? `${Math.floor(s / 3600)}시간 ${Math.round((s % 3600) / 60)}분` : `${Math.floor(s / 86400)}일 ${Math.round((s % 86400) / 3600)}시간`);
const fmtNum = (x) => (x == null ? "—" : Math.abs(x) >= 100 ? x.toFixed(0) : x.toFixed(2).replace(/\.?0+$/, ""));
const gib = (kb) => (kb == null ? "—" : `${(kb / 1048576).toFixed(1)} GiB`);
let ME = null;
let timers = [];
const clearTimers = () => { timers.forEach(clearInterval); timers = []; };
/* a view's timer lives and dies with its container: once that has left the page it neither starts nor keeps running.
   One per container: a view that draws itself again replaces its timer instead of adding one. */
const tick = (v, fn, ms) => { if (!v.isConnected) return; clearInterval(v._tick); const t = v._tick = setInterval(() => (v.isConnected ? fn() : clearInterval(t)), ms); timers.push(t); };
/* something here would be lost by drawing the view again: a field in use or already changed, or an open refusal */
const editing = (v) => !!v._edited || !!v.querySelector("input:focus, select:focus, textarea:focus, .replfo:not(.hidden), .unreg");
/* the roles changed under a view that is being filled in: what was typed stays, the choices made for the old roles do not work any more */
function outdated(v) {
  if ($("[data-changed]", v)) return;
  $(".pagehead", v).insertAdjacentHTML("afterend", `<div class="callout" role="alert" data-changed><b>이 화면을 연 뒤 역할이나 상태가 바뀌었습니다.</b> 아래 선택과 단추는 바뀌기 전의 것입니다. <button>다시 불러오기</button></div>`);
  $("[data-changed] button", v).addEventListener("click", route);
  $$(".ractions button, [data-svc]", v).forEach((b) => { b.disabled = true; });
}
const canChange = () => ME && ["admin", "operator"].includes(ME.role);

async function api(path, opts = {}) {
  const o = { method: opts.method || "GET", headers: { "X-DBOC": "1" }, credentials: "same-origin" };
  if (opts.timeout) o.signal = AbortSignal.timeout(opts.timeout);
  if (opts.body !== undefined) { o.headers["Content-Type"] = "application/json"; o.body = JSON.stringify(opts.body); }
  const r = await fetch("/api" + path, o);
  let data = null;
  try { data = await r.json(); } catch { /* empty */ }
  if (r.status === 401 && path !== "/login") { showLogin(); const e = new Error("로그인이 필요합니다"); e.status = 401; throw e; }
  if (!r.ok) {
    const d = data && data.detail;
    const msg = typeof d === "string" ? d : d && d.message ? d.message + (d.reasons && d.reasons.length ? "\n• " + d.reasons.join("\n• ") : "") : `HTTP ${r.status}`;
    const e = new Error(msg); e.status = r.status; e.detail = d; throw e;
  }
  return data;
}

/* ---- design and brightness: the shared foundation (hn/dist) keeps both. hn-boot.js applies the stored choice before the first paint,
   HN fires 'hn:theme' and 'hn:design' on window. Inside the frame its own buttons switch; the sign-in page has the one painted here. ---- */
const THEME_ICON = {
  dark: '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>',
  light: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
};
const curTheme = () => (document.documentElement.dataset.theme === "light" ? "light" : "dark");
function paintThemeButtons() {
  const t = curTheme(), next = t === "light" ? "dark" : "light";
  $$("[data-theme-toggle]").forEach((b) => {
    b.setAttribute("data-hn-theme-toggle", "");
    b.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true">${THEME_ICON[next]}</svg><span>${next === "light" ? "라이트" : "다크"}</span>`;
    b.setAttribute("aria-label", `${next === "light" ? "라이트" : "다크"} 테마로 전환`); b.title = b.getAttribute("aria-label");
  });
}
window.addEventListener("hn:theme", () => { paintThemeButtons(); window.dispatchEvent(new Event("dboc-theme")); });
function toast(msg, bad = false) {
  const t = $("#toast"); t.textContent = msg; t.className = "toast" + (bad ? " bad" : "");
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.add("hidden"), bad ? 9000 : 4000);
}
const fail = (e) => toast(e.message || String(e), true);

/* ---- unregister (server / cluster / access layer): DBOC metadata only ---------------------------------------
   One panel for all three: shows what the server reports (GET .../forget-impact), refuses while something blocks it,
   and enables the button only when the exact name is typed. Rendered inside the calling view `v` (never document-wide),
   so a late response from an earlier screen cannot touch the current one. */
const UNREG_KIND = { hosts: "서버", clusters: "클러스터", proxies: "접속 계층" };
const unregList = (rows, empty) => rows.length ? `<ul class="small unreg-list">${rows.map((r) => `<li>${esc(r.label)}${r.count > 1 ? ` <b>${esc(String(r.count))}</b>` : ""}</li>`).join("")}</ul>` : `<p class="small muted">${esc(empty)}</p>`;
async function openUnregister(v, slot, kind, id, done) {
  if (!slot || !v.isConnected) return;
  let imp;
  try { imp = await api(`/${kind}/${id}/forget-impact`); } catch (e) { fail(e); return; }
  if (!v.isConnected || !slot.isConnected) return;
  const lbl = UNREG_KIND[kind], blocked = imp.blockers.length > 0;
  slot.innerHTML = `<section class="panel section unreg" aria-label="${esc(lbl)} 등록 해제">
    <div class="section-head"><h2>${esc(lbl)} 등록 해제: <span class="mono">${esc(imp.name)}</span></h2></div>
    <div class="callout info small">DBOC의 메타데이터만 지웁니다. 원격 서버의 MariaDB·ProxySQL·데이터·복제 설정은 바꾸지 않고, VM도 건드리지 않습니다.</div>
    ${blocked ? `<div class="callout bad small" role="alert"><b>지금은 해제할 수 없습니다.</b><ul class="unreg-list">${imp.blockers.map((b) => `<li>${esc(b)}</li>`).join("")}</ul></div>` : ""}
    <div class="cols even">
      <div><h3>지워지는 것 (DBOC 안)</h3>${unregList(imp.removes, "없음")}</div>
      <div><h3>그대로 남는 것</h3>${unregList(imp.keeps, "없음")}</div>
    </div>
    <h3>원격 서버</h3><ul class="small unreg-list">${imp.remote.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
    <h3>해제한 뒤 알아둘 점</h3><ul class="small unreg-list">${imp.limits.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
    <form class="unreg-form" autocomplete="off">
      <label for="unregname">확인하려면 ${esc(lbl)} 이름 <b class="mono">${esc(imp.name)}</b>을(를) 그대로 입력하세요</label>
      <input id="unregname" name="confirm" ${blocked ? "disabled" : ""} spellcheck="false" autocapitalize="off">
      <div class="row"><button type="button" data-unreg-cancel>취소</button><button type="submit" class="danger" data-unreg-run disabled>${esc(lbl)} 등록 해제</button></div>
    </form></section>`;
  const f = $(".unreg-form", slot), run = $("[data-unreg-run]", slot), input = $("#unregname", slot);
  input.addEventListener("input", () => { run.disabled = blocked || input.value !== imp.name; });
  $("[data-unreg-cancel]", slot).addEventListener("click", () => { slot.innerHTML = ""; });
  f.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (blocked || input.value !== imp.name) return;
    run.disabled = true; input.disabled = true;
    try { await api(`/${kind}/${id}/forget`, { method: "POST", body: { confirm: input.value } }); toast(`${lbl} 등록을 해제했습니다 (원격 서버는 바꾸지 않았습니다)`); done(); }
    catch (e) { fail(e); if (slot.isConnected) { input.disabled = false; run.disabled = input.value !== imp.name; } }
  });
  input.focus();
}

/* ---- status vocabulary: colour + glyph + word, never colour alone ---- */
const GLYPH = { good: "✓", warn: "!", bad: "✕", info: "•", none: "" };
const HOST_STATE = {
  registered: ["none", "등록됨"], checking: ["info", "점검 중"], ready: ["good", "준비됨"], blocked: ["bad", "점검 차단"],
  configuring: ["info", "구성 중"], operational: ["good", "운영"], maintenance: ["warn", "유지보수"], warning: ["warn", "주의"],
  failed: ["bad", "장애"], unreachable: ["bad", "미연결"], fenced: ["bad", "격리됨"],
};
const JOB_STATE = {
  "awaiting-approval": ["warn", "승인 대기"], queued: ["info", "대기"], running: ["info", "실행 중"], verifying: ["info", "검증 중"],
  succeeded: ["good", "성공"], failed: ["bad", "실패"], cancelled: ["none", "취소됨"], interrupted: ["bad", "중단됨"],
};
const CHECK = { pass: ["good", "통과"], warn: ["warn", "경고"], block: ["bad", "차단"], info: ["info", "정보"] };
const RISK = { low: "낮음", medium: "중간", high: "높음" };
const JOB_TYPE = { preflight: "Preflight", "deploy-standalone": "배포", "service-control": "서비스 제어", "import-observe": "가져오기", "host-identity": "식별자 정리",
  "add-replica": "Replica 추가", "repl-check": "복제 점검", switchover: "Switchover", failover: "Failover", rejoin: "재합류",
  backup: "백업", "backup-verify": "백업 복원 검증", restore: "백업 복원", "repl-apply": "복제 적용 중지/재개", "repl-guard": "복제 비밀번호 보호",
  "galera-create": "Galera 전환", "galera-recover": "Galera 복구", "galera-resync": "Galera 재동기화", "galera-check": "Galera 점검", "galera-revert": "Galera 되돌리기",
  "proxy-deploy": "ProxySQL 구축", "proxy-configure": "접속 계층 재구성", "proxy-backend": "백엔드 드레인/복귀", "proxy-user": "앱 사용자",
  "proxy-service": "ProxySQL 서비스", "proxy-check": "라우팅 점검", "proxy-traffic": "트래픽 시험" };
const ROLE = { standalone: "Standalone", primary: "Primary", replica: "Replica", galera: "Galera 노드", "galera-member": "Galera 구성원 (wsrep_on=ON)" };
const stOf = (map, k) => map[k] || ["none", k];
const status = (map, k, big = false) => { const [c, l] = stOf(map, k); return `<span class="st ${c}${big ? " big" : ""}"><i aria-hidden="true">${GLYPH[c]}</i>${esc(l)}</span>`; };
const isActive = (s) => ["queued", "running", "verifying"].includes(s);

/* ---- small SVG pieces (attributes only, CSP-safe) ---- */
function meter(pct) {
  if (pct == null) return "";
  const p = Math.max(0, Math.min(100, pct)), cls = p >= 90 ? "bad" : p >= 75 ? "warn" : "";
  return `<svg class="meter" viewBox="0 0 100 4" preserveAspectRatio="none" aria-hidden="true"><rect class="track" width="100" height="4" rx="2"/><rect class="fill ${cls}" width="${p}" height="4" rx="2"/></svg>`;
}
function spark(points, minutes) {
  if (!points || !points.length) return `<div class="faint small">데이터 없음</div>`;
  const now = Date.now() / 1000, x0 = now - minutes * 60;
  const ys = points.map((p) => p[1]); const hi = Math.max(...ys), lo = Math.min(0, ...ys), span = hi - lo || 1;
  const gaps = points.slice(1).map((p, i) => p[0] - points[i][0]).sort((a, b) => a - b);
  const gapMax = (gaps[Math.floor(gaps.length / 2)] || 30) * 3;
  let d = "";
  points.forEach((p, i) => { const x = ((p[0] - x0) / (now - x0)) * 100, y = 28 - ((p[1] - lo) / span) * 26;
    d += (i === 0 || p[0] - points[i - 1][0] > gapMax ? "M" : "L") + x.toFixed(1) + "," + y.toFixed(1); });
  return `<svg viewBox="0 0 100 30" preserveAspectRatio="none" aria-hidden="true"><line class="base" x1="0" x2="100" y1="29" y2="29" vector-effect="non-scaling-stroke"/><path d="${d}" vector-effect="non-scaling-stroke"/></svg>`;
}

/* Topology glyphs: one small drawing per configuration Maestro builds. Filled node = accepts writes, hollow = read-only,
   dashed = proxy (the rule the Architecture Explorer stage uses). Decorative next to a text label, so aria-hidden. */
const TOPO_GLYPH = {
  standalone: '<rect class="w" x="3" y="7" width="14" height="14" rx="3.5"/>',
  replication: '<path d="M15 14h6.5M21.5 14 28 7.5M21.5 14l6.5 6.5"/><rect class="w" x="3" y="8" width="12" height="12" rx="3"/><rect class="r" x="28" y="2" width="11" height="11" rx="2.8"/><rect class="r" x="28" y="15" width="11" height="11" rx="2.8"/>',
  galera: '<path d="M22 8 11 20M22 8l11 12M12 21h20"/><rect class="w" x="16.5" y="1.5" width="11" height="11" rx="2.8"/><rect class="w" x="5" y="15.5" width="11" height="11" rx="2.8"/><rect class="w" x="28" y="15.5" width="11" height="11" rx="2.8"/>',
  proxysql: '<path d="M8 14h6.5M25.5 14 31 7.5M25.5 14l5.5 6.5"/><circle class="r" cx="5" cy="14" r="3"/><rect class="p" x="14.5" y="7.5" width="11" height="13" rx="2.8"/><rect class="w" x="31" y="2" width="10" height="10" rx="2.6"/><rect class="r" x="31" y="16" width="10" height="10" rx="2.6"/>',
};
const topoGlyph = (k) => `<svg class="tg" viewBox="0 0 44 28" aria-hidden="true">${TOPO_GLYPH[k] || TOPO_GLYPH.standalone}</svg>`;

/* ---- navigation ---- */
const ICON = {
  overview: '<path d="M3 13h7V3H3zM14 21h7V11h-7zM3 21h7v-5H3zM14 7h7V3h-7z"/>',
  inventory: '<rect x="3" y="4" width="18" height="6" rx="1.5"/><rect x="3" y="14" width="18" height="6" rx="1.5"/><path d="M7 7h.01M7 17h.01"/>',
  topology: '<circle cx="12" cy="5" r="2.5"/><circle cx="5" cy="19" r="2.5"/><circle cx="19" cy="19" r="2.5"/><path d="M12 7.5v4M12 11.5 6.5 17M12 11.5l5.5 5.5"/>',
  monitor: '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
  deploy: '<path d="M12 3v12M7 10l5 5 5-5M4 20h16"/>',
  import: '<path d="M4 4h16v6H4zM12 21v-8M8 17l4 4 4-4"/>',
  jobs: '<path d="M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01"/>',
  sql: '<ellipse cx="12" cy="5.5" rx="7.5" ry="2.5"/><path d="M4.5 5.5v13c0 1.4 3.4 2.5 7.5 2.5s7.5-1.1 7.5-2.5v-13M4.5 12c0 1.4 3.4 2.5 7.5 2.5s7.5-1.1 7.5-2.5"/>',
  audit: '<path d="M12 3 4 6v6c0 5 3.5 8 8 9 4.5-1 8-4 8-9V6z"/><path d="m9 12 2 2 4-4"/>',
  basics: '<path d="M12 6.5C10.2 5 7.6 4.5 4 4.5v13c3.6 0 6.2.5 8 2 1.8-1.5 4.4-2 8-2v-13c-3.6 0-6.2.5-8 2zM12 6.5v13"/>',
  explore: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/><path d="M10 6.5h4.5a3 3 0 0 1 3 3V14M6.5 10v4.5a3 3 0 0 0 3 3H14"/>',
  compare: '<path d="M12 3v18M4 7h5M4 12h5M4 17h5M15 7h5M15 12h5M15 17h5"/>',
  design: '<path d="M4 20h16M6 16l9.5-9.5 3 3L9 19H6z"/><path d="m13.5 8.5 3 3"/>',
  academy: '<path d="M3 8l9-4 9 4-9 4z"/><path d="M7 10.2V15c0 1.4 2.2 2.5 5 2.5s5-1.1 5-2.5v-4.8M21 8v5"/>',
  about: '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5M12 8h.01"/>',
  password: '<rect x="5" y="10.5" width="14" height="10" rx="2"/><path d="M8.5 10.5V7.5a3.5 3.5 0 0 1 7 0v3"/>',
  proxy: '<circle cx="5" cy="12" r="2.5"/><circle cx="19" cy="6" r="2.5"/><circle cx="19" cy="18" r="2.5"/><path d="M7.5 12h4M11.5 12 16.6 7.2M11.5 12l5.1 4.8"/>',
  events: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
  backup: '<path d="M4 7c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3z"/><path d="M4 7v5c0 1.7 3.6 3 8 3M20 7v3"/><path d="M15 17.5a3 3 0 1 0 1-2.2M15 13v2.5h2.5"/>',
};
const NAV = [      /* group, its icon (all that the rail of two designs shows), pages */
  ["운영", "overview", [["overview", "개요"], ["inventory", "서버"], ["topology", "클러스터"], ["proxy", "접속 계층"], ["monitor", "모니터"], ["events", "이벤트"]]],
  ["학습·설계", "academy", [["basics", "DB 기초"], ["explore", "아키텍처 탐색"], ["compare", "비교"], ["design", "설계"], ["academy", "학습 과제·용어"]]],
  ["변경", "deploy", [["deploy", "구축"], ["import", "가져오기"], ["jobs", "작업"]]],
  ["데이터 보호", "backup", [["backup", "백업"]]],
  ["도구", "sql", [["sql", "SQL 콘솔"], ["audit", "감사 로그"]]],
  ["제품·계정", "about", [["about", "제품 소개·보안 검증"], ["password", "비밀번호 변경"]]],
];
/* ---- the frame: one DOM for the four designs (HN.createShell). Changing the design is CSS only, so a half-filled form stays. ---- */
let SHELL = null;
const navIcon = (k) => () => { const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("class", "hn-i"); s.setAttribute("aria-hidden", "true"); s.innerHTML = ICON[k]; return s; };
const shellConfig = () => ({
  brand: { family: "HackNyang DBOC", name: "Maestro", href: "#/overview", mascot: { src: MAESTRO_CAT, alt: "" } },
  nav: NAV.map(([label, ic, items], i) => ({ id: `g${i}`, label, icon: navIcon(ic), items: items.map(([id, l]) => ({ id, label: l, href: `#/${id}`, icon: navIcon(id) })) })),
  storagePrefix: "dboc", main: $("#page"), status: [pulseBar], actions: [passwordLink()], user: { name: `${ME.username} (${ME.role})`, onLogout: logout },
});
/* one step away on every page, a phone too */
function passwordLink() {
  const a = Object.assign(document.createElement("a"), { className: "hn-btn ghost icon", href: "#/password", title: "비밀번호 변경" });
  a.setAttribute("aria-label", "비밀번호 변경"); a.append(navIcon("password")()); return a;
}
const pulseBar = Object.assign(document.createElement("div"), { id: "pulse", className: "pulse" });
pulseBar.setAttribute("aria-live", "polite");
function showShell() {
  $("#auth").classList.add("hidden"); $("#shell").classList.remove("hidden");
  if (SHELL) { SHELL.setUser(shellConfig().user); return; }
  if (!window.HN) {      /* that one file did not arrive: say so on the page, there is nothing else to show */
    $("#shell").innerHTML = `<div class="callout bad"><b>화면의 틀을 받지 못했습니다.</b> 새로고침하세요. 계속 나오면 Controller의 연결을 확인하세요. (hn-foundation.js)</div>`;
    throw new Error("화면의 틀을 받지 못했습니다. 새로고침하세요");
  }
  HN.setLabels({ ember: "엠버", target: "서버 상태: {n}" });
  SHELL = HN.createShell($("#shell"), shellConfig());
  const at = $(".hn-crumb", SHELL.el); at.setAttribute("role", "navigation"); at.setAttribute("aria-label", "현재 위치");
  window.addEventListener("hn:design", paintPlace);      /* after the frame's own listener, which draws the path again without our part */
}
/* The menu drawer of a phone and the design picker close on every way to another page (Back, the brand, a link) and at the sign-in screen: the page behind is inert. */
function closeFrame() { if (SHELL) SHELL.setImmersive(false); }
async function logout() { await api("/logout", { method: "POST" }).catch(() => {}); showLogin(); }

/* The status bar and the overview page both need /overview at the same moment: share one request. */
function overviewOnce() {
  const now = Date.now();
  if (!overviewOnce.p || now - overviewOnce.t > 1500) { overviewOnce.t = now; overviewOnce.p = api("/overview", { timeout: 4500 }); overviewOnce.p.catch(() => { overviewOnce.p = null; }); }
  return overviewOnce.p;
}

/* ---- live status bar (every page): real counts from /api/overview, every 10 s, and every 5 s while there is no answer ---- */
const pulse = { missed: 0, at: 0, n: 0 };
async function refreshPulse() {
  if (!ME || !SHELL) return;
  const o = await overviewOnce().catch(() => null);
  if (!ME) return;
  if (!o) {      /* one lost request is no news; two in a row: the numbers on the screen are from before */
    if (++pulse.missed >= 2) { fleetTarget("Controller 응답 없음", `마지막 갱신 ${pulse.at ? ago(pulse.at) : "없음"}`, "crit");
      pulseBar.innerHTML = `<span class="item"><span class="dot bad"></span>Controller 응답 없음 · 마지막 갱신 ${pulse.at ? ago(pulse.at) : "없음"}</span>`; }
    return;
  }
  pulse.missed = 0; pulse.at = Date.now() / 1000;
  const total = Object.values(o.hosts).reduce((a, b) => a + b, 0);
  const bad = ["failed", "unreachable", "fenced", "blocked"].reduce((a, k) => a + (o.hosts[k] || 0), 0);
  const warn = ["warning", "maintenance"].reduce((a, k) => a + (o.hosts[k] || 0), 0);
  const waiting = o.active_jobs.filter((j) => j.status === "awaiting-approval");
  const running = o.active_jobs.filter((j) => isActive(j.status));
  const age = (t) => (t ? Math.round(o.now - t) : null);
  const sqlAge = age(o.collector.sql), osAge = age(o.collector.os);
  const fresh = (sqlAge ?? osAge) != null && (sqlAge ?? 0) < 40 && (osAge ?? 0) < 90, when = (a) => (a == null ? "미측정" : a < 120 ? `${a}초 전` : ago(Date.now() / 1000 - a));
  /* a phone shows the name only, and it is what a screen reader reads: trouble goes there */
  const trouble = [bad ? `장애 ${bad}` : "", warn ? `주의 ${warn}` : ""].filter(Boolean).join(" · "), calm = total ? "이상 없음" : "등록 전";
  fleetTarget(trouble || `서버 ${total}대`, trouble ? `서버 ${total}대` : calm, bad ? "crit" : warn ? "warn" : undefined);
  pulseBar.innerHTML = `<span class="hn-sr">서버 ${total}대, ${trouble || calm}</span>
    ${waiting.length ? `<a href="#/jobs/${waiting[0].id}"><span class="dot warn"></span>승인 대기 <b>${waiting.length}</b></a>` : ""}
    <a href="#/jobs"><span class="dot ${running.length ? "info" : ""}"></span>실행 중 작업 <b class="num">${running.length}</b></a>
    <span class="item" title="마지막으로 값을 수집해 저장한 때"><span class="dot ${fresh ? "good" : total ? "warn" : ""}"></span>${fresh || (sqlAge ?? osAge) == null ? "" : "관측 오래됨 · "}수집 SQL ${when(sqlAge)} / OS ${when(osAge)}</span>`;
  SHELL.setBadge("jobs", waiting.length);
}
/* drawn again only when it says something new, so the keyboard and a screen reader are not disturbed every ten seconds */
function fleetTarget(name, note, state) {
  const now = [name, note, state].join("|"); if (now === fleetTarget.was) return; fleetTarget.was = now;
  SHELL.setTarget({ name, note, state, onOpen: () => { location.hash = "#/inventory"; } });
}

/* ---- auth screens ---- */
async function boot() {
  // setup and session checks in parallel (one round trip instead of two on every load)
  const [st, me] = await Promise.all([api("/setup"), fetch("/api/me", { credentials: "same-origin" }).then((r) => (r.ok ? r.json() : null)).catch(() => null)]);
  if (st.needs_setup) return showSetup();
  if (!me) return showLogin();
  ME = me;
  $("#toast").classList.add("hidden"); // a login error toast must not follow the user into the app
  showShell();
  refreshPulse();
  clearInterval(boot._p); boot._p = setInterval(() => (pulse.missed || ++pulse.n % 2 === 0) && refreshPulse(), 5000);
  route();
}

const BRAND = `<div class="brand"><span class="m-ava" aria-hidden="true"><img src="/static/brand/maestro-176.png" alt="" width="176" height="176" decoding="async"></span><span class="brand-t"><small class="brand-pre">HackNyang <i>DBOC</i></small><b>Maestro</b><small class="brand-ko">마에스트로 · Database Operations Controller</small></span></div>`;
/* The product card of HackNyang DBOC Maestro (1774×887) and the round cat picture alone; scripts/brand_crop.py makes both. */
const MAESTRO_IMG = "/static/brand/dboc-maestro-banner.webp";
const MAESTRO_CAT = "/static/brand/maestro-176.png";
const MAESTRO_ALT = "HackNyang DBOC Maestro(마에스트로) — Database Operations Controller. DB 중앙통제·오케스트레이션. ① DB 아키텍처 학습·설계: Standalone·Replication·Galera 구조 비교와 선택. ② DB 중앙통제·오케스트레이션: 다중 MariaDB 노드의 자동 구축·구성·클러스터 통합 제어. ③ 장애 대응·복구·운영 검증: SQL 라우팅·장애 전환·백업·복원 실습.";
const maestroCard = (cls) => `<figure class="maestro ${cls}"><img src="${MAESTRO_IMG}" width="1774" height="887" alt="${esc(MAESTRO_ALT)}" decoding="async"></figure>`;

/* Sign-in and first setup share one layout: the brand stage (official card + the configurations Maestro builds) on the card's own
   navy, and the form in a panel that follows the light/dark theme. The stage states only what the product does: no live data
   is readable before sign-in. */
const LOCK_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="5" y="10.5" width="14" height="10" rx="2"/><path d="M8.5 10.5V7.5a3.5 3.5 0 0 1 7 0v3"/></svg>';
const SIGNIN_TOPOS = [["standalone", "Standalone", "단일 노드 구축과 운영"], ["replication", "Replication", "GTID 복제와 역할 전환"],
  ["galera", "Galera Cluster", "3노드 동기 클러스터"], ["proxysql", "ProxySQL", "읽기·쓰기 분리 접속 계층"]];
function authLayout(formHtml) {
  return `<div class="signin">
    <div class="signin-tools"><button type="button" class="ghost small-btn theme-btn" data-theme-toggle data-hn-theme-toggle></button></div>
    <section class="signin-stage" aria-label="HackNyang DBOC Maestro 제품 소개">
      <h2 class="signin-claim">MariaDB 클러스터를 구축하고, 운영하고, 복구합니다</h2>
      <p class="signin-sub">서버 등록부터 복제와 Galera 전환, 접속 계층, 백업 복원 검증까지 한 Controller에서 다룹니다. 모든 변경은 계획, 승인, 로그가 남는 작업으로 실행됩니다.</p>
      ${maestroCard("auth-card")}
      <ul class="signin-topos" aria-label="Maestro가 구축하고 운영하는 구성">${SIGNIN_TOPOS.map(([k, n, d]) => `<li>${topoGlyph(k)}<b>${n}</b><span>${d}</span></li>`).join("")}</ul>
    </section>
    <section class="signin-panel">${formHtml}</section>
    <p class="signin-foot"><span>HackNyang DBOC Maestro</span><span>자체 호스팅 Controller, HTTPS 전용</span><a href="/trust">보안 검증 공개 요약</a></p>
  </div>`;
}
/* Caps Lock notice for password fields, and a busy state on the submit button while the request runs */
function bindAuthForm(form, onSubmit) {
  const caps = $(".caps", form), btn = $("button.primary", form), label = btn.textContent;
  const onKey = (ev) => { if (caps && ev.getModifierState) caps.classList.toggle("hidden", !ev.getModifierState("CapsLock")); };
  $$("input[type=password]", form).forEach((i) => { i.addEventListener("keyup", onKey); i.addEventListener("keydown", onKey); i.addEventListener("blur", () => caps && caps.classList.add("hidden")); });
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    btn.disabled = true; btn.textContent = "확인하는 중…"; form.classList.remove("failed");
    try { await onSubmit(new FormData(form)); }
    catch (e) { fail(e); form.classList.add("failed"); btn.disabled = false; btn.textContent = label;
      const pw = $("input[name=password]", form); if (pw) { pw.focus(); pw.select(); } }
  });
}

function showSetup() {
  $("#shell").classList.add("hidden");
  const a = $("#auth"); a.classList.remove("hidden");
  a.innerHTML = authLayout(`<form id="f" class="signin-form">${BRAND}<h1>초기 설정</h1><p class="lead">이 Controller의 첫 관리자 계정을 만듭니다. 계정이 생기면 이 화면은 다시 열리지 않습니다.</p>
    <label for="u">관리자 ID</label><input id="u" name="username" required minlength="3" autocomplete="username" spellcheck="false">
    <label for="p">비밀번호 <span class="hint">10자 이상</span></label><input id="p" name="password" type="password" required minlength="10" autocomplete="new-password">
    <label for="p2">비밀번호 확인</label><input id="p2" name="password2" type="password" required autocomplete="new-password">
    <p class="caps hidden" role="status">Caps Lock이 켜져 있습니다</p>
    <div class="actions"><button class="primary">관리자 만들기</button></div>
    <p class="login-note">${LOCK_ICON}<span>설정이 끝나기 전에는 먼저 접속한 사람이 관리자를 만들 수 있습니다. Controller 로컬 또는 관리자의 SSH 터널에서만 여세요.</span></p></form>`);
  paintThemeButtons();
  $("#u").focus();
  bindAuthForm($("#f"), async (f) => {
    if (f.get("password") !== f.get("password2")) throw new Error("비밀번호가 일치하지 않습니다");
    await api("/setup", { method: "POST", body: { username: f.get("username"), password: f.get("password") } });
    await api("/login", { method: "POST", body: { username: f.get("username"), password: f.get("password") } }); boot();
  });
}

function showLogin() {
  clearTimers(); clearInterval(boot._p); ME = null; closeFrame();
  $("#shell").classList.add("hidden");
  const a = $("#auth"); a.classList.remove("hidden");
  a.innerHTML = authLayout(`<form id="f" class="signin-form">${BRAND}<h1>로그인</h1><p class="lead">Controller <code>${esc(location.host)}</code></p>
    <label for="u">ID</label><input id="u" name="username" required autocomplete="username" spellcheck="false">
    <label for="p">비밀번호</label><input id="p" name="password" type="password" required autocomplete="current-password">
    <p class="caps hidden" role="status">Caps Lock이 켜져 있습니다</p>
    <div class="actions"><button class="primary">로그인</button></div>
    <p class="login-note">${LOCK_ICON}<span>세션은 12시간 유지됩니다. 작업과 관리 변경은 작업 이력과 감사 로그에 기록됩니다.</span></p></form>`);
  paintThemeButtons();
  $("#u").focus();
  bindAuthForm($("#f"), async (f) => { await api("/login", { method: "POST", body: { username: f.get("username"), password: f.get("password") } }); boot(); });
}

paintThemeButtons();
/* ---- router ---- */
const routes = {
  overview: viewOverview, inventory: viewInventory, hosts: viewHost, deploy: viewDeploy, import: viewImport,
  topology: viewTopology, monitor: viewMonitor, jobs: viewJobs, sql: viewSQL, audit: viewAudit, about: viewAbout, backup: viewBackups,
  password: viewPassword,
  basics: (v, arg) => basics(v, arg),
  explore: explorer("viewExplore"), compare: explorer("viewCompare"), design: explorer("viewDesign"), academy: explorer("viewAcademy"),
  proxy: (v, arg) => proxyMod(v, (m, h) => (arg ? m.viewProxy(v, arg, h) : m.viewProxyList(v, arg, h))), events: (v, arg) => proxyMod(v, (m, h) => m.viewEvents(v, arg, h)),
};
/* Access layer (ProxySQL) and the operations timeline: a separate module loaded on first use. */
let PROXYMOD = null;
const proxyHelpers = (v) => ({ esc, api, page, toast, status, ago, fmtTs, fmtNum, empty, canChange, me: () => ME, jobState: JOB_STATE, addTimer: (fn, ms) => tick(v, fn, ms), unregister: (slot, kind, id, done) => openUnregister(v, slot, kind, id, done) });
async function proxyMod(v, fn) {
  PROXYMOD = PROXYMOD || import("/static/proxy.js").catch((e) => { PROXYMOD = null; throw e; });
  return fn(await PROXYMOD, proxyHelpers(v));
}
/* Architecture Explorer / Academy: a separate teaching module, loaded on first use. It never calls a write API. */
let EXPLORER = null;
function explorer(fn) {
  return async (v, arg) => {
    EXPLORER = EXPLORER || import("/static/explorer.js").catch((e) => { EXPLORER = null; throw e; });
    const m = await EXPLORER;
    return m[fn](v, arg, { esc, api, page, toast });
  };
}
/* DB 기초: the course for beginners. Its files are loaded on first use. It is not given the API: it only shows files. */
let BASICS = null;
async function basics(v, arg) {
  BASICS = BASICS || import("/static/basics.js").catch((e) => { BASICS = null; throw e; });
  return (await BASICS).viewBasics(v, arg, { esc, page, toast });
}
function route() {
  let demo=document.documentElement.dataset.courseDemo;
  if (demo===undefined) {
    try { demo=sessionStorage.getItem("dboc.basics.demo"); } catch { /* storage denied */ }
  }
  const lecture=demo==="yes";
  document.documentElement.toggleAttribute("data-lecture",lecture && /^#\/(basics|explore|compare|design|academy)(\/|$)/.test(location.hash));
  clearTimers();
  closeFrame();
  const [name, arg] = (location.hash.replace(/^#\//, "") || "overview").split("/");
  if (name === "roadmap") { location.replace("#/about"); return; }  /* old link: the roadmap moved to README, the page is gone */
  markPlace(name, arg);
  /* every navigation gets its own container: a slow view that finishes after the user has moved on
     writes into the detached one instead of over the page now on screen */
  const prev = $("#view"), v = prev.cloneNode(false); prev.replaceWith(v);
  v.innerHTML = `<p class="muted">불러오는 중…</p>`;
  v.addEventListener("input", () => { v._edited = true; });
  (routes[name] || viewOverview)(v, arg).catch((e) => { v.innerHTML = `<div class="callout bad">${esc(e.message)}</div>`; });
  v.focus({ preventScroll: true }); $("#page").scrollTop = 0;
}
window.addEventListener("hashchange", () => ME && route());
/* Where we are. A page under a menu entry (a server, a job …) marks that entry and adds its own name to the path of the top bar. */
const safeDecode = (x) => { try { return decodeURIComponent(x); } catch { return x; } };
let PLACE = "";
const UNIT_NAME = (arg) => (arg === "lab" ? "실습 준비" : safeDecode(arg).split(":")[0].replace(/^T/, "이론 ").replace(/^S/, "SQL "));
function markPlace(name, arg) {
  const id = name === "hosts" ? "inventory" : routes[name] ? name : "overview";
  PLACE = !arg || ["about", "password"].includes(name) ? "" : name === "hosts" ? `서버 #${arg}` : name === "jobs" ? `작업 #${arg}` : name === "basics" ? UNIT_NAME(arg) : safeDecode(arg);
  SHELL.setActive(id); paintPlace();
}
function paintPlace() {
  const at = SHELL && $(".hn-crumb", SHELL.el); if (!at || !PLACE || $(".item", at)) return;
  at.append(Object.assign(document.createElement("span"), { className: "sec item", textContent: `/ ${PLACE}` }));
}
const page = (title, desc, actions = "") => `<div class="pagehead"><div><div class="title"><h1>${title}</h1></div>${desc ? `<p>${desc}</p>` : ""}</div>${actions ? `<div class="row">${actions}</div>` : ""}</div>`;
const empty = (title, body) => `<div class="empty"><b>${title}</b>${body || ""}</div>`;
function bindRows(v) { $$("tr[data-href]", v).forEach((tr) => tr.addEventListener("click", (e) => { if (e.target.closest("a,button")) return; location.hash = tr.dataset.href; })); }

/* ======================================================================
   Overview — fleet board
   ====================================================================== */
function attentionItems(hosts, o) {
  const items = [];
  for (const h of hosts) {
    const [c, l] = stOf(HOST_STATE, h.state);
    if (["bad", "warn"].includes(c)) items.push({ lvl: c, title: `${h.name}: ${l}`, body: h.state_reason, href: `#/hosts/${h.id}` });
    if (!h.hostkey_fingerprint) items.push({ lvl: "info", title: `${h.name}: 호스트 키 확인 필요`, body: "지문을 조회해 다른 경로로 확인한 뒤 신뢰해야 SSH 작업을 시작할 수 있습니다.", href: `#/hosts/${h.id}` });
    for (const c of h.db_certs || []) if (c.level !== "good") items.push({ lvl: c.level, title: `${h.name}:${c.port} ${DB_CERT[c.state][1]}`, body: c.text, href: `#/hosts/${h.id}` });
    for (const [k, x] of Object.entries(h.observations || {})) {
      if (x.error && h.services.length) items.push({ lvl: "warn", title: `${h.name}: ${k} 수집 실패`, body: x.error, href: `#/hosts/${h.id}` });
      else if (x.age_s > 120 && h.services.length) items.push({ lvl: "warn", title: `${h.name}: ${k} 관측값이 오래됨`, body: `${ago(x.ts)} 수집`, href: `#/hosts/${h.id}` });
    }
    const pw = (h.preflight?.checks || []).filter((c) => c.status === "warn");
    if (pw.length) items.push({ lvl: "info", title: `${h.name}: Preflight 경고 ${pw.length}건`, body: pw.map((c) => c.title).join(", "), href: `#/hosts/${h.id}` });
  }
  for (const j of o.active_jobs.filter((j) => j.status === "awaiting-approval"))
    items.push({ lvl: "warn", title: `작업 #${j.id} 승인 대기`, body: j.title, href: `#/jobs/${j.id}` });
  const dayAgo = o.now - 86400;
  for (const j of o.recent_jobs.filter((j) => ["failed", "interrupted"].includes(j.status) && j.finished_at > dayAgo).slice(0, 3))
    items.push({ lvl: "info", title: `작업 #${j.id} ${stOf(JOB_STATE, j.status)[1]}`, body: `${j.title} — ${ago(j.finished_at)}`, href: `#/jobs/${j.id}` });
  const order = { bad: 0, warn: 1, info: 2 };
  return items.sort((a, b) => order[a.lvl] - order[b.lvl]);
}

function heroLine(hosts) {
  if (!hosts.length) return ["none", "아직 등록된 서버가 없습니다"];
  const bad = hosts.filter((h) => stOf(HOST_STATE, h.state)[0] === "bad").length;
  const warn = hosts.filter((h) => stOf(HOST_STATE, h.state)[0] === "warn").length;
  const ok = hosts.filter((h) => h.state === "operational").length;
  if (bad) return ["bad", `서버 ${hosts.length}대 중 ${bad}대에 장애가 있습니다`];
  if (warn) return ["warn", `서버 ${hosts.length}대 중 ${warn}대에 주의가 필요합니다`];
  if (ok === hosts.length) return ["good", `서버 ${hosts.length}대가 모두 정상 운영 중입니다`];
  return ["info", `서버 ${hosts.length}대 중 ${ok}대 운영, ${hosts.length - ok}대 준비 중`];
}

const OLD_S = 120;    /* older than this is not a current value */
function nodeTile(s, h, sp) {
  const [c, l] = stOf(HOST_STATE, s.host_state);
  const db = h?.observations?.mariadb, os = h?.observations?.os;
  const dv = db && !db.error && (s.stale || db.age_s <= OLD_S) ? db.value : null, ov = os && !os.error && (s.stale || os.age_s <= OLD_S) ? os.value : null;   /* a stale tile says so and gives the date */
  const seen = db?.ts || os?.ts;
  return `<a class="tile ${c}${s.stale ? " stale" : ""}" href="#/hosts/${s.host_id}">
    <div class="tile-top"><div><div class="tile-name">${esc(s.host_name)}</div><div class="tile-addr">${esc(s.address)}:${s.port}</div></div>${status(HOST_STATE, s.host_state)}</div>
    <div class="tile-role"><b class="role r-${esc(s.observed.role || "none")}">${esc(ROLE[s.observed.role] || s.observed.role || "역할 미확인")}</b><span class="muted small">${esc((s.version || "").replace(/-log$/, ""))}</span></div>
    ${s.stale ? `<p class="tile-stale">관측 오래됨${seen ? `. 아래는 ${ago(seen)}에 수집한 값입니다` : ""}</p>` : ""}
    <dl><div><dt>server_id</dt><dd>${esc(s.server_id ?? "—")}</dd></div><div><dt>GTID</dt><dd class="mono small">${esc(s.observed.gtid_binlog_pos || "—")}</dd></div><div><dt>연결</dt><dd>${dv ? `${dv.threads_connected}/${dv.max_connections}` : "미측정"}</dd></div>
      <div><dt>가동</dt><dd>${dv ? dur(dv.uptime_s) : "미측정"}</dd></div><div><dt>메모리</dt><dd>${ov?.mem_used_pct != null ? `${ov.mem_used_pct}%` : "미측정"}</dd></div><div><dt>데이터 디스크</dt><dd>${ov ? `${ov.data_fs_used_pct ?? ov.root_fs_used_pct}%` : "미측정"}</dd></div></dl>
    ${sp ? `<div class="sparks"><div class="spark">QPS <span class="v">${dv?.qps != null ? fmtNum(dv.qps) : "미측정"}</span>${spark(sp.qps, 30)}</div><div class="spark">CPU <span class="v">${ov?.cpu_pct != null ? `${ov.cpu_pct}%` : "미측정"}</span>${spark(sp.cpu, 30)}</div></div>` : ""}
  </a>`;
}

async function viewOverview(v, _arg, refresh = false) {
  const [o, hosts, clusters, strip] = await Promise.all([overviewOnce(), api("/hosts"), api("/clusters"),
    proxyMod(v, (m, h) => m.overviewStrip(h)).catch(() => null)]);
  const byId = Object.fromEntries(hosts.map((h) => [h.id, h]));
  const svcHosts = [...new Set(clusters.flatMap((c) => c.services.map((s) => s.host_id)))];
  const sparks = Object.fromEntries(await Promise.all(svcHosts.map(async (id) => {
    const [q, c] = await Promise.all([api(`/hosts/${id}/metrics?name=qps&minutes=30`), api(`/hosts/${id}/metrics?name=cpu_pct&minutes=30`)]).catch(() => [{ points: [] }, { points: [] }]);
    return [id, { qps: q.points, cpu: c.points }];
  })));
  const [hc, hl] = heroLine(hosts);
  const att = attentionItems(hosts, o);
  const sev = (k) => att.filter((i) => i.lvl === k).length;
  const sevs = [["bad", "장애"], ["warn", "주의"], ["info", "참고"]].filter(([k]) => sev(k)).map(([k, l]) => `<span><span class="dot ${k}"></span>${l} <b class="num">${sev(k)}</b></span>`).join("");
  const spare = hosts.filter((h) => !h.services.length);
  const jobs = [...o.active_jobs, ...o.recent_jobs].slice(0, 8);
  const nextStep = (h) => !h.hostkey_fingerprint ? "다음 단계: 호스트 키 신뢰" : !h.preflight ? "다음 단계: Preflight 실행" : h.preflight.summary.import_suggested ? "기존 DB 감지 — 가져오기 가능" : h.preflight.summary.deploy_allowed ? "배포 가능" : "Preflight 차단 항목 해결 필요";

  v.innerHTML = `
    <section class="hero ${hc}"><div class="hero-main"><span class="hero-state ${hc}" aria-hidden="true">${GLYPH[hc] || "–"}</span>
        <div><h1 class="${hc}">${esc(hl)}</h1>
        <p class="muted">Controller <span class="mono">${esc(o.controller.ip)}:${o.controller.port}</span>. 표시되는 값은 모두 실제 노드에서 수집한 관측값이며, 수집하지 못한 값은 '미측정'으로 표시합니다.</p></div></div>
      <div class="facts"><a class="fact" href="#/topology"><b>${clusters.length}</b><span>클러스터</span></a><a class="fact" href="#/inventory"><b>${hosts.length}</b><span>서버</span></a>
        <a class="fact" href="#/topology"><b>${clusters.reduce((a, c) => a + c.services.length, 0)}</b><span>DB 서비스</span></a><a class="fact" href="#/jobs"><b>${o.active_jobs.length}</b><span>진행 중 작업</span></a></div></section>
    <div class="cols">
      <div class="board">
        ${clusters.map((c) => `<section class="rack"><div class="rack-head">${topoGlyph(c.topology)}<h2><a href="#/topology">${esc(c.name)}</a></h2>
            <div class="meta"><span class="tag">${esc(c.topology)}</span><span class="tag">${c.origin === "deployed" ? "DBOC 배포" : "가져옴"}</span><span class="tag">${c.mode === "managed" ? "관리" : "관찰 전용"}</span><span class="tag">${esc(c.support_tier)}</span><span class="tag">자동화 ${esc(c.automation_level)}</span></div></div>
          <div class="rack-body">${c.services.map((s) => nodeTile(s, byId[s.host_id], sparks[s.host_id])).join("")}
            ${c.topology === "standalone" ? '<p class="note">단일 노드 구성입니다. 첫 Replica를 추가하는 방법은 <a href="#/topology">클러스터</a> 화면에 있습니다.</p>' : ""}</div></section>`).join("")
          || `<section class="rack">${empty("아직 클러스터가 없습니다", `<p>서버를 등록하고 Preflight를 통과하면 <a href="#/deploy">새 클러스터를 구축</a>하거나 <a href="#/import">기존 DB를 가져올</a> 수 있습니다.</p>`)}</section>`}
        ${strip && strip.layers ? `<section class="rack"><div class="rack-head">${topoGlyph("proxysql")}<h2><a href="#/proxy">접속 계층</a></h2><div class="meta"><span class="tag">ProxySQL</span><span class="tag">앱 → Proxy → DB</span></div></div><div class="rack-body">${strip.layers}</div></section>` : ""}
        ${spare.length ? `<section class="rack"><div class="rack-head"><h2>클러스터에 속하지 않은 서버</h2></div><div class="rack-body">${spare.map((h) => `<a class="tile ${stOf(HOST_STATE, h.state)[0]}" href="#/hosts/${h.id}">
            <div class="tile-top"><div><div class="tile-name">${esc(h.name)}</div><div class="tile-addr">${esc(h.address)}</div></div>${status(HOST_STATE, h.state)}</div>
            <div class="tile-role"><span class="muted small">${esc(h.facts.os_pretty || "OS 미수집")}</span></div><p class="small">${esc(nextStep(h))}</p></a>`).join("")}</div></section>` : ""}
      </div>
      <div>
        <section class="panel"><div class="section-head"><h2>확인 필요 <span class="count-n num">${att.length}</span></h2><span class="sevs small">${sevs}</span></div>
          ${att.length ? `<ul class="attention capped" tabindex="0" aria-label="확인 필요 항목 ${att.length}건">${att.map((i) => `<li><span class="dot ${i.lvl}"></span><div><a href="${i.href}">${esc(i.title)}</a>${i.body ? `<p>${esc(i.body)}</p>` : ""}</div></li>`).join("")}</ul>` : '<p class="muted">지금 확인할 항목이 없습니다.</p>'}</section>
        ${strip && strip.events ? `<section class="panel"><div class="section-head"><h2>최근 이벤트</h2><a class="small" href="#/events">타임라인</a></div><ul class="timeline compact">${strip.events}</ul></section>` : ""}
        <section class="panel"><div class="section-head"><h2>최근 작업</h2><a class="small" href="#/jobs">전체 보기</a></div>
          ${jobs.length ? `<ul class="feed">${jobs.map((j) => `<li><a href="#/jobs/${j.id}">#${j.id} ${esc(j.title)}</a>${status(JOB_STATE, j.status)}<span class="when">${j.finished_at ? ago(j.finished_at) : "진행 중"}</span></li>`).join("")}</ul>` : '<p class="muted">아직 실행된 작업이 없습니다.</p>'}</section>
        <section class="panel"><div class="section-head"><h2>바로 가기</h2></div><div class="actions"><a class="btn" href="#/inventory">서버 등록</a><a class="btn" href="#/deploy">클러스터 구축</a><a class="btn" href="#/import">기존 DB 가져오기</a></div></section>
      </div>
    </div>`;
  if (!refresh) tick(v, () => (location.hash.startsWith("#/overview") || location.hash === "" || location.hash === "#/") && viewOverview(v, null, true).catch(() => {}), 15000);
}

/* ======================================================================
   Inventory
   ====================================================================== */
function hostTable(hosts) {
  if (!hosts.length) return empty("등록된 서버가 없습니다", "<p>아래 '서버 등록'에서 첫 서버를 추가하세요.</p>");
  return `<div class="tablewrap"><table><thead><tr><th>서버</th><th>상태</th><th>OS</th><th>DB 서비스</th><th>CPU</th><th>메모리</th><th>데이터 디스크</th><th>SSH</th></tr></thead><tbody>
    ${hosts.map((h) => { const os = h.observations.os, ssh = h.observations.ssh; const ov = os && !os.error && os.age_s <= OLD_S ? os.value : null;
      return `<tr class="click" data-href="#/hosts/${h.id}"><td><a href="#/hosts/${h.id}"><b>${esc(h.name)}</b></a><div class="mono small muted">${esc(h.address)}</div></td>
      <td>${status(HOST_STATE, h.state)}<div class="small muted">${esc(h.state_reason || "")}</div></td>
      <td class="small">${esc(h.facts.os_pretty || "미수집")}<div class="muted">${esc(h.facts.arch || "")}</div></td>
      <td class="small">${h.services.map((s) => `${esc(s.kind)} ${esc((s.version || "").replace(/-log$/, ""))}<div class="muted">${s.mode === "managed" ? "관리" : "관찰 전용"}</div>`).join("") || '<span class="muted">없음</span>'}</td>
      <td class="num">${ov?.cpu_pct != null ? `${ov.cpu_pct}%` : '<span class="muted">미측정</span>'}</td>
      <td class="num">${ov ? `${ov.mem_used_pct}%${meter(ov.mem_used_pct)}` : '<span class="muted">미측정</span>'}</td>
      <td class="num">${ov ? `${ov.data_fs_used_pct ?? ov.root_fs_used_pct}%${meter(ov.data_fs_used_pct ?? ov.root_fs_used_pct)}` : '<span class="muted">미측정</span>'}</td>
      <td class="small">${ssh ? (ssh.error ? status(CHECK, "block").replace("차단", "실패") : `${status(CHECK, "pass").replace("통과", "OK")} <span class="muted num">${ssh.value.rtt_ms}ms</span>`) : '<span class="muted">미측정</span>'}</td></tr>`; }).join("")}</tbody></table></div>`;
}

async function viewInventory(v) {
  const [hosts, creds] = await Promise.all([api("/hosts"), api("/credentials")]);
  v.innerHTML = `${page("서버", "서버는 등록, 호스트 키 신뢰, SSH 테스트, Preflight 순서로 준비합니다. 행을 누르면 서버 상세로 이동합니다.")}
    <section class="panel flush" id="hosttable">${hostTable(hosts)}</section>
    <div class="section"><details class="fold" ${hosts.length ? "" : "open"}><summary>서버 등록</summary><div class="body">
      <form id="addhost"><div class="form">
        <div><label>이름 (DBOC 안에서 고유)</label><input name="name" required placeholder="db-02"></div>
        <div><label>IP 주소</label><input name="address" required placeholder="192.0.2.30"></div>
        <div><label>SSH 포트</label><input name="ssh_port" type="number" value="22"></div>
        <div><label>SSH 사용자</label><input name="ssh_user" required placeholder="dboc-ops"></div>
        <div><label>SSH 자격 증명</label><select name="credential_id" required>${creds.map((c) => `<option value="${c.id}">${esc(c.name)} (${esc(c.key_type)})</option>`).join("")}</select></div>
        <div><label>사이트 라벨</label><input name="site" value="default"></div>
      </div><div class="actions"><button class="primary" ${creds.length ? "" : "disabled"}>서버 등록</button>${creds.length ? '<span class="muted small">등록만 합니다. 원격 서버에는 아직 접속하지 않습니다.</span>' : '<span class="muted">먼저 아래에서 SSH 자격 증명을 추가하세요.</span>'}</div></form>
    </div></details></div>
    <div class="section"><details class="fold" ${creds.length ? "" : "open"}><summary>SSH 자격 증명 <span class="muted small">${creds.length}개</span></summary><div class="body">
      <p class="small muted">개인키는 마스터 키로 암호화해 저장하며 화면, API, 로그에 다시 표시하지 않습니다. 공개키만 보여 줍니다.</p>
      <div class="tablewrap"><table><thead><tr><th>이름</th><th>종류</th><th>지문</th><th>출처</th><th>공개키</th></tr></thead><tbody>${creds.map((c) => `<tr><td>${esc(c.name)}</td><td>${esc(c.key_type)}</td><td class="mono small">${esc(c.fingerprint)}</td><td>${c.origin === "generated" ? "DBOC 생성" : "가져옴"}</td><td><textarea readonly rows="2" aria-label="공개키">${esc(c.public_key)}</textarea></td></tr>`).join("") || '<tr><td colspan="5" class="muted">없음</td></tr>'}</tbody></table></div>
      <div class="grid2 mt">
        <form id="genkey" class="panel"><h3>새 키 만들기 (ed25519)</h3><label>이름</label><input name="name" required placeholder="dboc-key"><div class="actions"><button>키 만들기</button></div>
          <p class="small muted">만든 공개키를 대상 서버의 ~/.ssh/authorized_keys에 추가하세요.</p></form>
        <form id="impkey" class="panel"><h3>기존 개인키 가져오기</h3><label>이름</label><input name="name" required><label>OpenSSH 개인키</label><textarea name="private_key" rows="4" required placeholder="-----BEGIN OPENSSH PRIVATE KEY-----"></textarea>
          <label>암호 (있는 경우)</label><input name="passphrase" type="password" autocomplete="off"><div class="actions"><button>키 가져오기</button></div></form>
      </div></div></details></div>`;
  bindRows(v);
  tick(v, async () => { const n = await api("/hosts").catch(() => null); if (n) { $("#hosttable", v).innerHTML = hostTable(n); bindRows(v); } }, 15000);
  $("#addhost", v).addEventListener("submit", async (ev) => {
    ev.preventDefault(); const f = Object.fromEntries(new FormData(ev.target));
    f.ssh_port = +f.ssh_port; f.credential_id = +f.credential_id;
    try { const h = await api("/hosts", { method: "POST", body: f }); toast(`${h.name} 등록됨`); location.hash = `#/hosts/${h.id}`; } catch (e) { fail(e); }
  });
  $("#genkey", v).addEventListener("submit", async (ev) => { ev.preventDefault(); try { await api("/credentials/generate", { method: "POST", body: Object.fromEntries(new FormData(ev.target)) }); toast("키를 만들었습니다"); viewInventory(v); } catch (e) { fail(e); } });
  $("#impkey", v).addEventListener("submit", async (ev) => { ev.preventDefault(); try { await api("/credentials/import", { method: "POST", body: Object.fromEntries(new FormData(ev.target)) }); viewInventory(v); toast("키를 가져왔습니다 (암호화 저장)"); } catch (e) { fail(e); } });
}

/* ======================================================================
   Host detail
   ====================================================================== */
function vitals(h) {
  const os = h.observations.os, db = h.observations.mariadb, ssh = h.observations.ssh;
  const ov = os && !os.error ? os.value : null, dv = db && !db.error ? db.value : null;
  const cell = (label, val, sub, m) => `<div class="vital"><span>${label}</span><b>${val}</b>${m ?? ""}<small>${sub || "&nbsp;"}</small></div>`;
  const na = '<span class="muted">미측정</span>';
  const old = [os, db].filter((x) => x && !x.error && x.age_s > OLD_S).map((x) => x.ts).sort()[0];
  return `${old ? `<p class="vitals-stale"><span class="st warn"><i aria-hidden="true">!</i>관측 오래됨</span> 아래 수치는 ${ago(old)}에 마지막으로 수집한 값입니다. 지금 값이 아닙니다.</p>` : ""}<div class="vitals${old ? " stale" : ""}">
    ${cell("CPU", ov?.cpu_pct != null ? `${ov.cpu_pct}%` : na, ov ? `${ov.cpus} vCPU · load ${esc(ov.load?.[0] ?? "—")}` : "", ov ? meter(ov.cpu_pct) : "")}
    ${cell("메모리", ov ? `${ov.mem_used_pct}%` : na, ov ? `${gib(ov.mem_total_kb)} 중 ${gib(ov.mem_total_kb - ov.mem_avail_kb)}` : "", ov ? meter(ov.mem_used_pct) : "")}
    ${cell("데이터 디스크", ov ? `${ov.data_fs_used_pct ?? ov.root_fs_used_pct}%` : na, "/var/lib/mysql 파일시스템", ov ? meter(ov.data_fs_used_pct ?? ov.root_fs_used_pct) : "")}
    ${cell("QPS", dv?.qps != null ? fmtNum(dv.qps) : na, dv ? `연결 ${dv.threads_connected}/${dv.max_connections}` : "")}
    ${cell("MariaDB 가동", dv ? dur(dv.uptime_s) : na, dv ? `버퍼풀 적중률 ${dv.bp_hit_pct != null ? dv.bp_hit_pct + "%" : "미측정"}` : "")}
    ${cell("SSH", ssh && !ssh.error ? `${ssh.value.rtt_ms}ms` : na, ssh ? `${ago(ssh.ts)} 확인` : "", "")}
  </div>`;
}

// active = good; transitional states are shown as in-progress, not as failures
function systemdState(st) {
  const c = st === "active" ? "good" : ["activating", "deactivating", "reloading"].includes(st) ? "info" : "bad";
  return `<span class="st ${c}"><i aria-hidden="true">${GLYPH[c]}</i>${esc(st)}</span>`;
}

function serviceSection(svc, o, h = {}) {
  const db = o.mariadb, sd = o.systemd_mariadb;
  const managed = svc.mode === "managed";
  return `<section class="panel section"><div class="section-head"><h2>MariaDB 서비스</h2>
      <div class="row">${managed ? '<span class="tag">관리</span>' : '<span class="tag">관찰 전용 (변경 불가)</span>'}<span class="tag">포트 ${svc.port}</span></div></div>
    <div class="svc-grid">
      <div><h3>원하는 상태 (Desired)</h3><dl class="kv"><dt>server_id</dt><dd>${svc.server_id ?? "-"}</dd><dt>gtid_domain_id</dt><dd>${svc.gtid_domain_id ?? "-"}</dd><dt>모니터 계정</dt><dd class="mono">${esc(svc.monitor_user)}</dd><dt>시리즈</dt><dd>${esc(svc.desired?.series || "-")}</dd></dl></div>
      <div><h3>systemd (SSH 관측)</h3>${sd && sd.value ? `<dl class="kv"><dt>상태</dt><dd>${systemdState(sd.value.ActiveState)}</dd><dt>PID</dt><dd class="num">${esc(sd.value.MainPID)}</dd><dt>기동</dt><dd class="small">${esc(sd.value.ActiveEnterTimestamp)}</dd><dt>재시작 횟수</dt><dd>${esc(sd.value.NRestarts)}</dd></dl><p class="small faint">${ago(sd.ts)} 수집</p>` : `<span class="muted">미측정</span>`}</div>
      <div><h3>SQL (관측)</h3>${svc.stale && db ? `<p class="small"><span class="st warn"><i aria-hidden="true">!</i>관측 오래됨</span> ${esc(o.sql?.error || "")}</p>` : ""}${db && db.value && !db.error ? `<dl class="kv"><dt>버전</dt><dd>${esc(db.value.version)}</dd><dt>관측 역할</dt><dd>${esc(ROLE[svc.observed.role] || svc.observed.role || "-")}</dd><dt>read_only</dt><dd>${esc(db.value.read_only)}</dd><dt>binlog</dt><dd>${esc(db.value.log_bin)}</dd><dt>GTID</dt><dd class="mono">${esc(db.value.gtid_binlog_pos || "(없음)")}</dd></dl><p class="small faint">${ago(db.ts)} 수집 · ${esc(db.source)}</p>`
        : `<span class="st bad"><i>✕</i>미측정</span> <span class="small">${esc(o.sql?.error || "")}</span>`}</div>
    </div>
    ${managed && canChange() ? `<hr class="sep"><div class="row"><button data-svc="start">시작</button><button data-svc="restart">재시작</button><button class="danger" data-svc="stop">중지</button><span class="small muted">시작은 바로 실행합니다. 중지와 재시작은 계획을 확인하고 호스트 이름을 입력해야 실행됩니다.</span></div>
      ${svc.desired?.role === "galera" ? (h.lab_safe ? `<div class="row mt"><button class="danger" data-svc="crash">장애 주입 (kill -9, 자동 재기동)</button><button class="danger" data-svc="crash-hold">장애 주입 후 정지 유지</button><span class="small muted">Galera 실습용(lab-safe 서버만). 계획에 남은 노드의 쿼럼 유지 여부가 표시됩니다.</span></div>` : '<p class="small muted mt">장애 주입은 lab-safe로 지정한 서버에서만 할 수 있습니다.</p>') : ""}` : ""}
  </section>`;
}

const DB_CERT = { ok: ["good", "확인됨"], "no-tls": ["warn", "DB 접속에 TLS가 없음"], unread: ["warn", "DB 접속 인증서를 확인하지 못함"], refused: ["bad", "인증서가 달라 DB 접속을 막음"] };
const certSection = (cs) => cs.length ? `<section class="panel section"><div class="section-head"><h2>DB 접속 인증서</h2><span class="muted small">서버에서 SSH로 읽어 고정한 지문</span></div>${cs.map((c) => `
    <p><b class="mono">:${c.port}</b> ${status(DB_CERT, c.state)}</p><p class="small">${esc(c.text)}</p>
    <dl class="kv small">${c.fingerprint ? `<dt>고정한 지문(SHA-256)</dt><dd class="mono">${esc(c.fingerprint)}</dd>` : ""}${c.previous ? `<dt>이전 지문</dt><dd class="mono">${esc(c.previous)}</dd><dt>바뀐 시각</dt><dd>${fmtTs(c.changed_at)}</dd>` : ""}
      ${c.checked_at ? `<dt>SSH로 확인한 시각</dt><dd>${fmtTs(c.checked_at)}</dd>` : ""}</dl>`).join("")}</section>` : "";
const obsRows = (o) => Object.entries(o).map(([k, x]) => `<tr><td>${esc(k)}</td><td class="small mono">${esc(x.source)}</td><td class="small">${ago(x.ts)}${x.age_s > 120 ? ' <span class="tag">오래됨</span>' : ""}</td>
      <td>${x.error ? `<span class="st bad"><i>✕</i>미측정</span> <span class="small">${esc(x.error)}</span>` : `<pre class="box">${esc(JSON.stringify(x.value, null, 1))}</pre>`}</td></tr>`).join("") || '<tr><td colspan="4" class="muted">수집된 값이 없습니다 (Preflight 통과 후 수집을 시작합니다).</td></tr>';

async function viewHost(v, id) {
  const h = await api(`/hosts/${id}`);
  const pf = h.preflight;
  const svc = h.services.find((s) => s.kind === "mariadb");
  const o = h.observations;
  const tab = sessionStorage.getItem("dboc_hosttab") || "preflight";
  const tabs = [["preflight", "Preflight", pf ? pf.checks.length : 0], ["obs", "관측값", Object.keys(o).length], ["facts", "시스템 정보", Object.keys(h.facts).length], ["events", "상태 이력", h.events.length], ["jobs", "작업", h.jobs.length]];
  v.innerHTML = `
    <div class="pagehead"><div><div class="title"><h1>${esc(h.name)}</h1>${status(HOST_STATE, h.state, true)}<span class="mono muted">${esc(h.address)}</span></div>
      <p>${esc(h.state_reason || "")} <span class="faint">· 상태 변경 ${ago(h.state_changed_at)}</span></p></div>
      <div class="row">${svc ? `<a class="btn" href="#/monitor/${h.id}">모니터</a><a class="btn" href="#/sql">SQL 콘솔</a>` : ""}</div></div>
    ${Object.keys(o).length ? vitals(h) : ""}
    <ol class="stepper">
      <li class="${h.hostkey_fingerprint ? "done" : ""}"><h3>호스트 키 신뢰</h3><div class="grow">
        ${h.hostkey_fingerprint ? `<dl class="kv small"><dt>지문</dt><dd class="mono">${esc(h.hostkey_fingerprint)}</dd><dt>종류</dt><dd>${esc(h.hostkey_type)}</dd><dt>신뢰 시각</dt><dd>${fmtTs(h.hostkey_trusted_at)}</dd></dl><p class="small muted">이후 키가 바뀌면 연결을 차단하고 서버를 '격리됨'으로 표시합니다.</p>`
          : `<p class="small">아직 신뢰한 호스트 키가 없습니다. 지문을 조회해 콘솔 등 다른 경로로 확인한 값과 비교한 뒤 신뢰하세요.</p>`}
        <div id="scanres"></div></div><div class="actions"><button id="scan">지문 조회</button></div></li>
      <li class="${h.hostkey_fingerprint && o.ssh && !o.ssh.error ? "done" : ""}"><h3>SSH 연결 확인</h3><div class="grow"><p class="small muted">고정한 호스트 키로 접속하고 비대화형 sudo 가능 여부를 확인합니다.</p>
        ${o.ssh ? `<p class="small">최근 수집: ${o.ssh.error ? `<span class="st bad"><i>✕</i>${esc(o.ssh.error)}</span>` : `${status(CHECK, "pass").replace("통과", "연결됨")} <span class="muted">${o.ssh.value.rtt_ms}ms, ${ago(o.ssh.ts)}</span>`}</p>` : ""}<div id="sshres"></div></div>
        <div class="actions"><button id="sshtest" ${h.hostkey_fingerprint ? "" : "disabled"}>SSH 테스트</button></div></li>
      <li class="${pf && pf.summary.blocks === 0 ? "done" : ""}"><h3>Preflight</h3><div class="grow">
        ${pf ? `<p>${status(CHECK, pf.summary.verdict)} <span class="small muted">차단 ${pf.summary.blocks}건, 경고 ${pf.summary.warnings}건 · ${ago(pf.at)} · <a href="#/jobs/${pf.job_id}">작업 #${pf.job_id}</a></span></p>
          ${pf.summary.import_suggested && !svc ? `<div class="callout small">기존 DB를 감지했습니다. <a href="#/import">가져오기</a>로 등록할 수 있습니다.</div>` : ""}` : '<p class="small muted">아직 실행하지 않았습니다. 원격 서버를 읽기만 하고 변경하지 않습니다.</p>'}</div>
        <div class="actions"><button id="pf" ${h.hostkey_fingerprint ? "" : "disabled"}>Preflight 실행</button>${!svc && pf && pf.summary.deploy_allowed ? `<a class="btn primary" href="#/deploy">MariaDB 배포</a>` : ""}</div></li>
    </ol>
    ${svc ? serviceSection(svc, o, h) : ""}
    ${svc ? `<details class="panel section" data-observe><summary>실습 전후 관측 비교 · 읽기 전용</summary>
      <p>이 서버에서 같은 실습을 하는 동안만 사용하세요. 페이지를 떠나면 고정한 값은 사라집니다.</p>
      <div class="row"><button data-compare="pin">실습 전 고정</button><button data-compare="again">다시 관찰</button><button data-compare="clear">비교 종료</button></div>
      <output aria-live="polite"></output></details>` : ""}
    ${certSection(h.db_certs || [])}
    ${(h.proxies || []).length ? `<section class="panel section"><div class="section-head"><h2>이 서버의 ProxySQL</h2></div><ul class="small plain">${h.proxies.map((x) => `<li><a href="#/proxy/${x.layer_id}">${esc(x.layer_name)}</a> — :${x.port} (관리 ${x.admin_port}) ${esc(x.version || "")} ${status({ good: ["good", "정상"], warn: ["warn", "주의"], bad: ["bad", "장애"], none: ["none", "미측정"] }, x.observed?.level || "none")} <span class="muted">${esc(x.observed?.text || "")}</span></li>`).join("")}</ul></section>` : ""}
    <div class="tabs" role="tablist">${tabs.map(([k, l, n]) => `<button role="tab" data-tab="${k}" class="${k === tab ? "on" : ""}" aria-selected="${k === tab}">${l}<span class="n">${n}</span></button>`).join("")}</div>
    <div data-pane="preflight" class="${tab === "preflight" ? "" : "hidden"}">${pf ? `<section class="panel flush"><div class="tablewrap"><table><thead><tr><th class="hide-sm">분류</th><th>항목</th><th>판정</th><th>근거</th></tr></thead><tbody>${pf.checks.map((c) => `<tr><td class="sub hide-sm">${esc(c.category)}</td><td>${esc(c.title)}</td><td>${status(CHECK, c.status)}</td><td class="small">${esc(c.detail)}</td></tr>`).join("")}</tbody></table></div></section>` : `<section class="panel">${empty("Preflight 결과가 없습니다", "<p>위에서 Preflight를 실행하세요.</p>")}</section>`}</div>
    <div data-pane="obs" class="${tab === "obs" ? "" : "hidden"}"><section class="panel flush"><div class="tablewrap"><table><thead><tr><th>항목</th><th>출처</th><th>수집</th><th>값 또는 실패 원인</th></tr></thead><tbody>
      ${obsRows(o)}</tbody></table></div></section></div>
    <div data-pane="facts" class="${tab === "facts" ? "" : "hidden"}"><section class="panel"><dl class="kv">${Object.entries(h.facts).map(([k, x]) => `<dt class="mono small">${esc(k)}</dt><dd class="mono small">${esc(Array.isArray(x) ? x.join(" ") : x)}</dd>`).join("") || '<span class="muted">없음</span>'}</dl></section></div>
    <div data-pane="events" class="${tab === "events" ? "" : "hidden"}"><section class="panel"><ul class="timeline">${h.events.map((e) => `<li><span class="dot ${stOf(HOST_STATE, e.to_state)[0]}"></span><div><b>${esc(HOST_STATE[e.from_state]?.[1] || e.from_state || "시작")} → ${esc(HOST_STATE[e.to_state]?.[1] || e.to_state)}</b> <span class="when">${fmtTs(e.ts)}</span><p>${esc(e.reason)}</p></div></li>`).join("") || '<li class="muted">없음</li>'}</ul></section></div>
    <div data-pane="jobs" class="${tab === "jobs" ? "" : "hidden"}"><section class="panel"><ul class="feed">${h.jobs.map((j) => `<li><a href="#/jobs/${j.id}">#${j.id} ${esc(j.title)}</a>${status(JOB_STATE, j.status)}<span class="when">${fmtTs(j.created_at)}</span></li>`).join("") || '<li class="muted">없음</li>'}</ul></section></div>
    ${ME.role === "admin" ? `<div class="actions section"><button class="danger" id="delhost">서버 등록 해제 (DBOC 메타데이터만)</button><span class="small muted">영향 범위를 먼저 보여 줍니다. 원격 서버는 바뀌지 않습니다.</span></div><div id="unreg-slot"></div>` : ""}`;

  const observe = $("[data-observe]",v);
  if(observe) observe.ontoggle=async()=>{
    if(!observe.open || observe.onclick) return;
    try {
      const {attachComparison}=await import("/static/observation.js");
      if(observe.isConnected && observe.open && !observe.onclick) attachComparison(observe,h.id,()=>api(`/hosts/${h.id}`),esc);
    } catch { $("output",observe).textContent="비교 도구를 열지 못했습니다. 다시 펼쳐 주세요."; }
  };
  $$("[data-tab]", v).forEach((b) => b.addEventListener("click", () => {
    sessionStorage.setItem("dboc_hosttab", b.dataset.tab);
    $$("[data-tab]", v).forEach((x) => { x.classList.toggle("on", x === b); x.setAttribute("aria-selected", x === b); });
    $$("[data-pane]", v).forEach((p) => p.classList.toggle("hidden", p.dataset.pane !== b.dataset.tab));
  }));
  $("#scan", v).addEventListener("click", async () => {
    try {
      const k = await api(`/hosts/${id}/hostkey/scan`, { method: "POST" });
      const yes = (t) => status(CHECK, "pass").replace("통과", t), no = (t) => status(CHECK, "block").replace("차단", t);
      $("#scanres", v).innerHTML = `<hr class="sep"><dl class="kv small"><dt>조회한 지문</dt><dd class="mono">${esc(k.fingerprint)}</dd><dt>종류</dt><dd>${esc(k.type)}</dd>
        <dt>Controller known_hosts</dt><dd>${k.known_hosts_match === true ? yes("일치") : k.known_hosts_match === false ? no("불일치") : '<span class="muted">항목 없음</span>'}</dd>
        ${k.trusted_fingerprint ? `<dt>신뢰한 지문과</dt><dd>${k.matches_trusted ? yes("일치") : no("다름 — 키 변경 의심")}</dd>` : ""}</dl>
        ${!k.trusted_fingerprint || !k.matches_trusted ? `<div class="actions"><button class="primary" id="trust">이 지문 신뢰</button></div>` : ""}`;
      const t = $("#trust", v);
      if (t) t.addEventListener("click", async () => {
        const replace = !!k.trusted_fingerprint;
        if (replace && !confirm("기존에 신뢰한 키를 교체합니다. 서버 재설치 등 키가 바뀐 이유를 확인했습니까?")) return;
        try { await api(`/hosts/${id}/hostkey/trust`, { method: "POST", body: { fingerprint: k.fingerprint, replace } }); toast("호스트 키를 신뢰했습니다"); viewHost(v, id); } catch (e) { fail(e); }
      });
    } catch (e) { fail(e); }
  });
  $("#sshtest", v).addEventListener("click", async () => {
    $("#sshres", v).innerHTML = '<p class="small muted">연결 중…</p>';
    try { const r = await api(`/hosts/${id}/ssh-test`, { method: "POST" });
      $("#sshres", v).innerHTML = r.ok ? `<p class="small">${status(CHECK, "pass").replace("통과", "성공")} ${esc(r.user_host.join(" / "))}, sudo -n ${r.sudo_nopasswd ? status(CHECK, "pass").replace("통과", "가능") : status(CHECK, "block").replace("차단", "불가")}</p>`
        : `<div class="callout bad small">${esc(r.kind)}: ${esc(r.error)}</div>`; } catch (e) { $("#sshres", v).innerHTML = ""; fail(e); }
  });
  $("#pf", v).addEventListener("click", async () => { try { const j = await api(`/hosts/${id}/preflight`, { method: "POST" }); location.hash = `#/jobs/${j.id}`; } catch (e) { fail(e); } });
  const del = $("#delhost", v);
  if (del) del.addEventListener("click", () => openUnregister(v, $("#unreg-slot", v), "hosts", id, () => { location.hash = "#/inventory"; }));
  $$("[data-svc]", v).forEach((b) => b.addEventListener("click", async () => {
    try { const j = await api(`/hosts/${id}/service`, { method: "POST", body: { action: b.dataset.svc } }); location.hash = `#/jobs/${j.id}`; } catch (e) { fail(e); }
  }));
  tick(v, async () => {
    if (!location.hash.startsWith(`#/hosts/${id}`)) return;
    const n = await api(`/hosts/${id}`).catch(() => null);
    if (!n || !v.isConnected) return;
    if (n.state !== h.state || n.preflight_at !== h.preflight_at) { if (!editing(v)) return viewHost(v, id); outdated(v); }
    if ($(".vitals", v)) { $(".vitals-stale", v)?.remove(); $(".vitals", v).outerHTML = vitals(n); }
    const ns = n.services.find((s) => s.kind === "mariadb"), t = document.createElement("div");
    if (ns && $(".svc-grid", v)) { t.innerHTML = serviceSection(ns, n.observations, n); $(".svc-grid", v).replaceWith($(".svc-grid", t)); }
    $('[data-pane="obs"] tbody', v).innerHTML = obsRows(n.observations);
  }, 10000);
}

/* ======================================================================
   Deploy / Import
   ====================================================================== */
async function viewDeploy(v) {
  const hosts = await api("/hosts");
  const cands = hosts.filter((h) => !h.services.length && h.hostkey_fingerprint);
  v.innerHTML = `${page("새 클러스터 구축", "프리셋과 노드를 고르면 실제로 바뀔 내용을 계획으로 먼저 보여 줍니다. 계획을 승인하면 DBOC Job Engine이 SSH로 원격 설치합니다.")}
    <section class="panel"><h3>프리셋</h3><div class="row">
      <label class="row"><input type="radio" name="preset" checked> Standalone <span class="muted small">(1차, 실노드 검증 완료)</span></label></div>
      <p class="small">Primary + Replica는 여기서 Standalone을 먼저 구축한 뒤 Replica를 추가해 만듭니다. <b>첫 Replica는 아직 화면에서 추가할 수 없고 API로만 됩니다</b>(<a href="#/topology">클러스터</a> 화면의 안내). 두 번째부터는 그 화면의 'Replica 추가'를 씁니다.</p>
      <p class="small">Galera 3노드는 3노드 복제 클러스터를 만든 뒤 <a href="#/topology">클러스터</a> 화면의 'Galera로 전환'으로 만듭니다 (3차, 실노드 검증 완료 — 빈 서버에서 바로 만드는 프리셋은 없음).</p>
      <p class="small">ProxySQL 접속 계층은 클러스터가 있을 때 <a href="#/proxy">접속 계층</a> 화면에서 구축합니다 (4차, 실노드 검증 완료).</p>
      <p class="small muted">자동 구축 미지원: <span class="tag todo">VIP·Keepalived·HAProxy</span> 구조와 동작은 <a href="#/explore">아키텍처 탐색</a>에서 학습·설계할 수 있습니다.</p></section>
    <form class="panel" id="f"><h3>배포 설정</h3><div class="form">
      <div><label>대상 서버</label><select name="host_id" required>${cands.map((h) => `<option value="${h.id}">${esc(h.name)} (${esc(h.address)}) — ${esc(HOST_STATE[h.state]?.[1] || h.state)}</option>`).join("")}</select></div>
      <div><label>클러스터 이름</label><input name="cluster_name" placeholder="비우면 <서버>-standalone"></div>
      <div><label>MariaDB 버전</label><select name="series"><option value="11.8">11.8 LTS (공식 저장소)</option></select></div>
      <div><label>포트</label><input name="port" type="number" value="3306"></div>
    </div><div class="actions"><button class="primary" ${cands.length ? "" : "disabled"}>계획 만들기</button><span class="muted small">${cands.length ? "계획 단계는 원격 서버를 읽기만 합니다." : "배포할 수 있는 서버가 없습니다. 호스트 키를 신뢰했고 DB 서비스가 등록되지 않은 서버가 필요합니다."}</span></div></form>
    <div id="out"></div>`;
  $("#f", v).addEventListener("submit", async (ev) => {
    ev.preventDefault(); const f = Object.fromEntries(new FormData(ev.target));
    f.host_id = +f.host_id; f.port = +f.port; if (!f.cluster_name) delete f.cluster_name;
    $("#out", v).innerHTML = '<p class="muted">원격 노드를 다시 점검하고 계획을 만드는 중… (읽기 전용)</p>';
    try { const j = await api("/deploy/standalone", { method: "POST", body: f }); location.hash = `#/jobs/${j.id}`; }
    catch (e) { $("#out", v).innerHTML = `<div class="callout bad"><b>계획이 차단되었습니다</b><pre>${esc(e.message)}</pre></div>`; }
  });
}

async function viewImport(v) {
  const hosts = await api("/hosts");
  const cands = hosts.filter((h) => !h.services.length && h.hostkey_fingerprint);
  v.innerHTML = `${page("기존 DB 가져오기", "이미 운영 중인 MariaDB를 바꾸지 않고 관찰 전용으로 등록합니다. 재시작, 설정 수정, 계정 생성을 하지 않으며 전후 스냅샷(PID, 설정 체크섬)으로 변경이 없었음을 증명합니다.")}
    <form class="panel" id="f"><div class="form">
      <div><label>서버 (호스트 키 신뢰 필요)</label><select name="host_id" required>${cands.map((h) => `<option value="${h.id}">${esc(h.name)} (${esc(h.address)})</option>`).join("")}</select></div>
      <div><label>포트</label><input name="port" type="number" value="3306"></div>
      <div><label>관찰용 DB 계정 (Controller IP에서 접속)</label><input name="db_user" required autocomplete="off"></div>
      <div><label>비밀번호</label><input name="db_password" type="password" required autocomplete="new-password"></div>
      <div><label>클러스터 이름</label><input name="cluster_name" placeholder="비우면 <서버>-imported"></div>
    </div>
    <p class="small muted mt">권장 권한: PROCESS, REPLICA MONITOR, BINLOG MONITOR, SHOW DATABASES, 스키마 통계용 SELECT. 비밀번호는 암호화해 저장하며, 수집기와 관리자·운영자가 SQL 콘솔에서 실행하는 읽기가 이 계정을 사용합니다.</p>
    <div class="actions"><button class="primary" ${cands.length ? "" : "disabled"}>가져오기 실행</button>${cands.length ? "" : '<span class="muted">가져올 수 있는 서버가 없습니다. 서버를 등록하고 호스트 키를 신뢰하세요. DB 서비스가 이미 등록된 서버는 대상에서 빠집니다.</span>'}</div></form><div id="out"></div>`;
  $("#f", v).addEventListener("submit", async (ev) => {
    ev.preventDefault(); const f = Object.fromEntries(new FormData(ev.target)); f.host_id = +f.host_id; f.port = +f.port; if (!f.cluster_name) delete f.cluster_name;
    try { const j = await api("/import", { method: "POST", body: f }); location.hash = `#/jobs/${j.id}`; }
    catch (e) { $("#out", v).innerHTML = `<div class="callout bad"><pre>${esc(e.message)}</pre></div>`; }
  });
}

/* ======================================================================
   Topology
   ====================================================================== */
/* data-live parts are replaced on every refresh. The rest (choices, buttons) belongs to the roles it was drawn for: when those change the
   page is drawn again, unless something is being filled in: then it says so, and the buttons stop working. */
async function topologyData() {
  const dated = (x) => { const o = x.observed; if (o && x.observed_age_s > OLD_S) [o.primary, ...Object.values(o.replicas || o.nodes || {})].forEach((n) => { if (n) n.old = true; }); if (o?.quorum && x.observed_age_s > OLD_S) o.quorum.verdict = "old"; return x; };
  const [clusters, rules, hosts] = await Promise.all([api("/clusters"), api("/topology/validate"), api("/hosts")]);
  const byId = Object.fromEntries(hosts.map((h) => [h.id, h]));
  const repl = Object.fromEntries(await Promise.all(clusters.filter((c) => c.topology === "replication")
    .map(async (c) => [c.id, await api(`/clusters/${c.id}/replication`).then(dated).catch(() => null)])));
  const gal = Object.fromEntries(await Promise.all(clusters.filter((c) => c.topology === "galera")
    .map(async (c) => [c.id, await api(`/clusters/${c.id}/galera`).then(dated).catch(() => null)])));
  const roles = JSON.stringify([clusters.map((c) => [c.id, c.name, c.topology, c.desired?.primary_service_id, c.services.map((s) => [s.id, s.desired?.role, s.desired?.apply_paused])]),
    hosts.map((h) => [h.id, h.state, h.services.length])]);
  return { clusters, rules, hosts, byId, repl, gal, roles };
}
function topologyHTML({ clusters, rules, hosts, byId, repl, gal }) {
  return `${page("클러스터", "노드 역할은 사람이 붙인 라벨이 아니라 관측값에서 계산합니다. 관측이 오래되면 '관측 오래됨'으로 표시합니다.")}
    <section class="panel"><div class="section-head"><h2>규칙 검증</h2><span class="muted small">server_id, 호스트명, GTID 도메인 충돌 점검</span></div>
      <div class="tablewrap" data-live="rules"><table><tbody>${rules.map((r) => `<tr><td>${esc(r.rule)}</td><td>${status(CHECK, r.level)}</td><td class="small">${esc(r.detail)}</td></tr>`).join("") || '<tr><td class="muted">규칙 결과 없음</td></tr>'}</tbody></table></div></section>
    ${clusters.map((c) => `<section class="panel section"><div class="section-head"><h2 class="with-tg">${topoGlyph(c.topology)}${esc(c.name)}</h2>
        <div class="row"><span class="tag">${esc(c.topology)}</span><span class="tag">${c.origin === "deployed" ? "DBOC 배포" : "가져옴"}</span><span class="tag">${c.mode === "managed" ? "관리" : "관찰 전용"}</span><span class="tag">${esc(c.support_tier)}</span><span class="tag">자동화 ${esc(c.automation_level)}</span></div></div>
      <div class="topo-canvas" data-live="tiles-${c.id}">${c.services.map((s) => nodeTile(s, byId[s.host_id], null)).join("")}</div>
      ${c.topology === "replication" ? replPanel(c, repl[c.id], hosts) : c.topology === "galera" ? galeraPanel(c, gal[c.id]) : `<p class="small muted">복제 없음 (Standalone).${c.mode === "managed" ? ` 첫 Replica는 아직 화면에서 추가할 수 없습니다. API로 계획을 만들고(<span class="mono">POST /api/clusters/${c.id}/replicas</span>, 절차는 docs/QUICKSTART.md 4절) <a href="#/jobs">작업</a> 화면에서 승인합니다. 두 번째 Replica부터는 이 화면에 'Replica 추가'가 나옵니다.` : ""}</p>`}
      <div data-live="errors-${c.id}">${c.services.map((s) => s.observed.sql_error ? `<div class="callout bad small">${esc(s.host_name)} SQL: ${esc(s.observed.sql_error)}</div>` : "").join("")}${c.services.map((s) => s.db_cert && s.db_cert.level !== "good" && !s.observed.sql_error ? `<div class="callout ${s.db_cert.level === "bad" ? "bad" : ""} small">${esc(s.host_name)} ${esc(DB_CERT[s.db_cert.state][1])}: ${esc(s.db_cert.text)}</div>` : "").join("")}</div>
      ${c.observed && c.observed.evidence ? `<h3 class="mt">가져오기 근거</h3><ul class="small">${c.observed.evidence.map((e) => `<li>${esc(e)}</li>`).join("")}</ul>${(c.observed.warnings || []).map((w) => `<div class="callout small">${esc(w)}</div>`).join("")}` : ""}
      ${ME.role === "admin" ? `<hr class="sep"><div class="row"><button class="danger" data-forget="${c.id}">DBOC에서 등록 해제</button><span class="small muted">영향 범위를 먼저 보여 줍니다. DBOC 메타데이터와 저장된 DB 자격 증명만 지우고 원격 MariaDB는 그대로입니다.</span></div><div data-unreg-slot="${c.id}"></div>` : ""}
    </section>`).join("") || `<section class="panel section">${empty("클러스터가 없습니다", `<p><a href="#/deploy">구축</a> 또는 <a href="#/import">가져오기</a>로 시작하세요.</p>`)}</section>`}`;
}
async function viewTopology(v) {
  const d = await topologyData();
  v.innerHTML = topologyHTML(d);
  bindRepl(v);
  bindGalera(v);
  tick(v, async () => {
    const n = await topologyData().catch(() => null);
    if (!n || !v.isConnected) return;
    if (n.roles !== d.roles) { if (!editing(v)) return route(); outdated(v); }
    const t = document.createElement("div"); t.innerHTML = topologyHTML(n);
    $$("[data-live]", v).forEach((a) => { const b = $(`[data-live="${a.dataset.live}"]`, t); if (b) a.replaceWith(b); else a.remove(); });
  }, 10000);
  $$("[data-forget]", v).forEach((b) => b.addEventListener("click", () => openUnregister(v, $(`[data-unreg-slot="${b.dataset.forget}"]`, v), "clusters", b.dataset.forget, () => viewTopology(v))));
}

/* ---- replication: graph, per-replica signals, actions ---- */
const LAG_ALERT_S = 30;
function replState(r) {
  if (r.old) return ["warn", "관측 오래됨"];
  if (!r.sql_ok) return ["bad", "수집 실패"];
  if (r.errant && r.errant.length) return ["bad", "errant GTID"];
  if (r.io !== "Yes" || r.sql !== "Yes") return ["bad", r.io === "Connecting" ? "재연결 중" : "복제 중지"];
  if (r.hb_lag_s == null) return ["info", "지연 미측정"];
  if (r.hb_lag_s >= LAG_ALERT_S) return ["warn", "지연"];
  return ["good", "정상"];
}
const secs = (x) => (x == null ? "미측정" : `${fmtNum(x)}초`);

function replGraph(c, rep, hosts) {
  const o = rep && rep.observed, pid = c.desired?.primary_service_id;
  const prim = c.services.find((s) => s.id === pid);
  const others = c.services.filter((s) => s.id !== pid);
  const W = 680, H = 236, nw = 168, nh = 58, px = W / 2 - nw / 2, py = 14, ry = 158;
  const step = W / Math.max(1, others.length);
  const node = (s, x, y, label, cls, sub) => `<g class="rg-node ${cls}"><rect x="${x}" y="${y}" width="${nw}" height="${nh}" rx="9"/>
    <text class="rg-name" x="${x + 14}" y="${y + 24}">${esc(s.host_name)}</text><text class="rg-role" x="${x + nw - 12}" y="${y + 24}" text-anchor="end">${esc(label)}</text>
    <text class="rg-sub" x="${x + 14}" y="${y + 44}">${esc(sub)}</text></g>`;
  let edges = "", nodes = "";
  const p = o && o.primary;
  if (prim) nodes += node(prim, px, py, "Primary", p && p.old ? "warn" : p && p.sql_ok && p.read_only === "OFF" ? "good" : "bad",
    p ? (p.old ? `관측 오래됨 · GTID ${p.gtid_binlog_pos || "-"}` : p.sql_ok ? `${p.read_only === "OFF" ? "쓰기 가능" : p.read_only ? "읽기 전용" : "쓰기 여부 미측정"} · GTID ${p.gtid_binlog_pos || "-"}` : "SQL 응답 없음") : "관측 없음");
  others.forEach((s, i) => {
    const x = step * i + step / 2 - nw / 2, r = o && o.replicas ? o.replicas[s.host_name] : null;
    const fenced = s.desired?.role === "fenced" || byHostState(hosts, s.host_id) === "fenced";
    if (fenced) { nodes += node(s, x, ry, "격리됨", "fenced", "재합류 전까지 복제 대상 아님"); return; }
    const [cls, word] = r ? replState(r) : ["info", "관측 없음"];
    nodes += node(s, x, ry, "Replica", cls, r ? `${GLYPH[cls]} ${word} · 지연 ${secs(r.hb_lag_s)}` : "관측 없음");
    const x1 = W / 2, y1 = py + nh, x2 = x + nw / 2, y2 = ry - 4;
    edges += `<line class="rg-edge ${cls}" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" marker-end="url(#rg-arr-${cls})"/>`;
    if (r) edges += `<text class="rg-elabel" x="${(x1 + x2) / 2 + (x2 >= x1 ? 8 : -8)}" y="${(y1 + y2) / 2}" text-anchor="${x2 >= x1 ? "start" : "end"}">${r.ssl === "Yes" ? "TLS · " : ""}GTID ${r.gtid_behind == null ? "?" : r.gtid_behind} 뒤</text>`;
  });
  const marker = (k) => `<marker id="rg-arr-${k}" class="rg-arr ${k}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0 10 5 0 10z"/></marker>`;
  return `<svg class="rgraph" viewBox="0 0 ${W} ${H}" role="img" aria-label="복제 흐름: ${esc(prim ? prim.host_name : "?")}에서 Replica ${others.length}대로">
    <defs>${["good", "warn", "bad", "info"].map(marker).join("")}</defs>${edges}${nodes}</svg>`;
}
const byHostState = (hosts, id) => (hosts.find((h) => h.id === id) || {}).state;

function replPanel(c, rep, hosts) {
  const o = rep && rep.observed, pid = c.desired?.primary_service_id;
  const others = c.services.filter((s) => s.id !== pid);
  const replicas = others.filter((s) => s.desired?.role === "replica");
  const fenced = others.filter((s) => s.desired?.role === "fenced");
  const age = rep && rep.observed_age_s;
  const rows = replicas.map((s) => { const r = o && o.replicas ? o.replicas[s.host_name] : null;
    if (!r) return `<tr><td>${esc(s.host_name)}</td><td colspan="8" class="muted">관측 없음</td></tr>`;
    return `<tr><td><a href="#/hosts/${r.host_id}">${esc(r.host)}</a></td><td>${status({ x: replState(r) }, "x")}</td>
      <td class="num">${esc(r.io || "-")} / ${esc(r.sql || "-")}</td><td class="num">${secs(r.hb_lag_s)}</td><td class="num">${r.sbm == null ? "NULL" : fmtNum(r.sbm) + "초"}</td>
      <td class="num">${r.gtid_behind == null ? "미측정" : r.gtid_behind}</td><td class="mono small">${esc(r.gtid_slave_pos || "-")}</td>
      <td>${r.errant && r.errant.length ? `<span class="st bad"><i aria-hidden="true">✕</i>${esc(r.errant.join(", "))}</span>` : '<span class="st good"><i aria-hidden="true">✓</i>없음</span>'}</td>
      <td class="small">${r.ssl === "Yes" ? "TLS" : "평문"}</td></tr>`
      + (r.io_error || r.sql_error_text || r.sql_error ? `<tr class="sub"><td></td><td colspan="8" class="small bad-text">${esc(r.sql_error || r.io_error || r.sql_error_text)}</td></tr>` : ""); }).join("");
  const lc = rep && rep.last_check, cons = lc && lc.consistency;
  const nT = cons && cons.tables ? Object.keys(cons.tables).length : 0;
  const bad = cons && cons.tables ? Object.entries(cons.tables).filter(([, t]) => !t.match).map(([k]) => k) : [];
  const alerts = (o && o.alerts) || [];
  const hist = (c.desired?.primary_history || []).slice(-6).reverse();
  const nameOf = (sid) => (c.services.find((s) => s.id === sid) || {}).host_name || `#${sid}`;
  const free = hosts.filter((h) => ["ready", "operational"].includes(h.state) && !(h.services || []).length);
  const can = canChange();
  return `<div class="repl" data-cluster="${c.id}">
    <div data-live="repl-${c.id}"><div class="section-head mt"><h3>복제 흐름</h3><span class="small muted">${age == null ? "관측 없음" : `관측 ${Math.round(age)}초 전`} · 하트비트 ${o ? fmtNum(o.heartbeat_interval_s) : "?"}초 간격 · GTID 도메인 ${esc(c.desired?.gtid_domain_id ?? "-")}</span></div>
    ${alerts.map((a) => `<div class="callout ${a.level === "bad" ? "bad" : ""} small"><b>${esc(a.host || "")} ${esc(a.what)}</b>${a.why ? ` — ${esc(a.why)}` : ""}${a.action ? `<br>다음 행동: ${escLines(a.action)}` : ""}</div>`).join("")}
    <div class="rgraph-wrap">${replGraph(c, rep, hosts)}</div>
    <div class="tablewrap"><table><thead><tr><th>Replica</th><th>상태</th><th>IO / SQL</th><th title="Primary 하트비트 시각 − Replica에 적용된 하트비트 시각 (시계 차이 영향 없음)">하트비트 지연</th><th title="Seconds_Behind_Master: 적용 중 이벤트 기준, 유휴 시 0">SBM</th><th title="받은 Primary GTID 대비 적용 안 된 트랜잭션 수">GTID 뒤처짐</th><th>적용 GTID</th><th>errant</th><th>연결</th></tr></thead>
      <tbody>${rows || `<tr><td colspan="9" class="muted">Replica가 없습니다.</td></tr>`}</tbody></table></div></div>
    <p class="small muted">지연 신호를 하나로 합치지 않습니다. 하트비트 지연은 ${o ? fmtNum(o.heartbeat_interval_s) : 2}초 해상도, SBM은 유휴 시 0이고 IO가 끊기면 NULL입니다. ${LAG_ALERT_S}초 이상이면 경보.</p>
    ${fenced.length ? `<div class="callout bad small">${fenced.map((s) => `<b>${esc(s.host_name)}</b> 격리됨 — Failover로 제외된 구 Primary입니다. 데이터는 보존되어 있으며 '재합류'가 GTID 이력을 비교한 뒤에만 Replica로 연결합니다.`).join("<br>")}</div>` : ""}
    <div class="cols even mt">
      <div><h3>일관성 점검</h3>${lc ? `<p class="small">${status(JOB_STATE, lc.status)} <a href="#/jobs/${lc.id}">작업 #${lc.id}</a> · ${ago(lc.finished_at)}<br>${cons ? (bad.length ? `<span class="st bad"><i aria-hidden="true">✕</i>불일치</span> ${esc(bad.join(", "))}` : `테이블 ${nT}개 CHECKSUM 일치 (같은 GTID 도달 후 비교)`) : "체크섬 결과 없음"}</p>` : '<p class="small muted">아직 점검하지 않았습니다.</p>'}
        ${can ? `<button data-rcheck="${c.id}">복제·일관성 점검</button>` : ""}</div>
      <div><h3>Primary 이력</h3>${hist.length ? `<ul class="small plain">${hist.map((h) => `<li>${esc(nameOf(h.service_id))} — ${fmtTs(h.since)} <a href="#/jobs/${h.job}">작업 #${h.job}</a></li>`).join("")}</ul>` : '<p class="small muted">처음 구축된 Primary 그대로입니다.</p>'}</div>
    </div>
    ${can ? `<hr class="sep"><h3>역할 변경</h3><div class="ractions">
      <div class="ract"><b>Switchover</b><p class="small muted">계획된 역할 교대. 구 Primary 쓰기를 멈추고 후보가 같은 GTID에 도달한 뒤 승격합니다. 데이터 손실 없음.</p>
        <div class="row"><select data-swcand aria-label="Switchover 후보">${replicas.map((s) => `<option value="${s.id}">${esc(s.host_name)}</option>`).join("")}</select><button class="primary" data-sw="${c.id}" ${replicas.length ? "" : "disabled"}>계획 만들기</button></div></div>
      <div class="ract"><b>Failover (안내형)</b><p class="small muted">Primary 장애 시에만. Controller·SSH·Replica IO를 교차 확인해 모두 장애일 때만 계획을 만듭니다. 비동기 복제라 마지막 트랜잭션을 잃을 수 있습니다.</p>
        <div class="row"><button class="danger" data-fo="${c.id}">장애 확인 후 계획</button></div><div class="replfo hidden" data-fo-out></div></div>
      <div class="ract"><b>재합류</b><p class="small muted">격리되었거나 복제가 끊긴 노드를 현재 Primary의 Replica로 되돌립니다. GTID 이력이 갈라졌으면 연결하지 않고 중단합니다.</p>
        <div class="row"><select data-rjnode aria-label="재합류 대상">${others.map((s) => `<option value="${s.id}">${esc(s.host_name)} (${s.desired?.role === "fenced" ? "격리됨" : "Replica"})</option>`).join("")}</select><button data-rj="${c.id}" ${others.length ? "" : "disabled"}>계획 만들기</button></div></div>
      ${ME.role === "admin" ? `<div class="ract"><b>Galera로 전환</b><p class="small muted">이 복제 클러스터를 같은 노드의 Galera 클러스터로 바꿉니다. Primary 데이터가 원본이 되고 나머지 노드는 SST로 채워집니다. 각 노드의 데이터 디렉터리를 먼저 보존 복사합니다. 사전 점검을 통과해야 계획이 만들어지고, 원본 호스트 이름을 입력해 승인해야 실행됩니다.</p>
        <div class="row"><label class="small">wsrep_cluster_name <input data-gname value="${esc(c.name)}" maxlength="63" aria-label="wsrep_cluster_name"></label><button class="danger" data-gconv="${c.id}" data-seed="${pid ?? ""}" ${others.length >= 2 ? "" : "disabled"}>사전 점검·계획</button></div><div class="replfo hidden" data-gconv-out></div></div>` : ""}
      <div class="ract"><b>복제 적용 일시 중지·재개</b><p class="small muted">Replica의 SQL 스레드만 멈춥니다(수신은 계속, 데이터 손실 없음). 유지보수 준비나 지연 대응 시험에 씁니다. 멈춘 동안 그 노드는 점점 오래된 데이터를 보여 주고, 접속 계층이 있으면 지연 기준에 따라 읽기에서 빠집니다.</p>
        <div class="row"><select data-apnode aria-label="대상 Replica">${replicas.map((s) => `<option value="${s.id}">${esc(s.host_name)}${s.desired?.apply_paused ? " (중지됨)" : ""}</option>`).join("")}</select>
          <button data-ap="pause" data-cl="${c.id}" ${replicas.length ? "" : "disabled"}>중지 계획</button><button data-ap="resume" data-cl="${c.id}" ${replicas.length ? "" : "disabled"}>재개 계획</button></div></div>
      <div class="ract"><b>복제 비밀번호 보호</b><p class="small muted">Primary인 척하는 서버가 요구해도 Replica가 복제 계정의 비밀번호를 그대로 보내지 않게 합니다. MariaDB를 다시 시작하지 않고, 복제도 멈추지 않습니다. 새로 추가하거나 재합류한 서버에는 저절로 적용됩니다.</p>
        <div class="row"><button data-rg="${c.id}">계획 만들기</button></div></div>
      <div class="ract"><b>Replica 추가</b><p class="small muted">Preflight를 통과했고 MariaDB가 없는 서버에 설치 → Primary 스냅샷 시딩 → GTID 복제 시작.</p>
        <div class="row">${free.length ? `<select data-addh aria-label="추가할 서버">${free.map((h) => `<option value="${h.id}">${esc(h.name)} (${esc(h.address)})</option>`).join("")}</select><button data-add="${c.id}">계획 만들기</button>` : '<span class="small muted">추가할 수 있는 서버가 없습니다 (Preflight 통과 + MariaDB 미설치 서버).</span>'}</div></div>
    </div>` : ""}
    ${(rep && rep.role_jobs || []).length ? `<details class="fold mt"><summary>역할 변경 작업 ${rep.role_jobs.length}건</summary><div class="body"><ul class="small plain">${rep.role_jobs.map((j) => `<li><a href="#/jobs/${j.id}">#${j.id}</a> ${esc(j.title)} ${status(JOB_STATE, j.status)} ${fmtTs(j.created_at)}</li>`).join("")}</ul></div></details>` : ""}
  </div>`;
}

function bindRepl(v) {
  const go = async (path, body) => { try { const j = await api(path, { method: "POST", body }); location.hash = `#/jobs/${j.id}`; } catch (e) { fail(e); } };
  $$("[data-rcheck]", v).forEach((b) => b.addEventListener("click", () => go(`/clusters/${b.dataset.rcheck}/check`, {})));
  $$("[data-sw]", v).forEach((b) => b.addEventListener("click", () => go(`/clusters/${b.dataset.sw}/switchover`, { candidate_service_id: +b.closest(".ract").querySelector("[data-swcand]").value })));
  $$("[data-rj]", v).forEach((b) => b.addEventListener("click", () => go(`/clusters/${b.dataset.rj}/rejoin`, { service_id: +b.closest(".ract").querySelector("[data-rjnode]").value })));
  $$("[data-ap]", v).forEach((b) => b.addEventListener("click", () => go(`/clusters/${b.dataset.cl}/repl-apply`, { service_id: +b.closest(".ract").querySelector("[data-apnode]").value, action: b.dataset.ap })));
  $$("[data-rg]", v).forEach((b) => b.addEventListener("click", () => go(`/clusters/${b.dataset.rg}/repl-guard`, {})));
  $$("[data-add]", v).forEach((b) => b.addEventListener("click", () => go(`/clusters/${b.dataset.add}/replicas`, { host_id: +b.closest(".ract").querySelector("[data-addh]").value, port: 3306 })));
  $$("[data-fo]", v).forEach((b) => b.addEventListener("click", async () => {
    const out = b.closest(".ract").querySelector("[data-fo-out]");
    b.disabled = true; out.classList.remove("hidden"); out.innerHTML = `<p class="small muted">Controller·SSH·Replica 상태를 교차 확인하는 중…</p>`;
    try { const j = await api(`/clusters/${b.dataset.fo}/failover`, { method: "POST", body: {} }); location.hash = `#/jobs/${j.id}`; }
    catch (e) {
      const d = e.detail && typeof e.detail === "object" ? e.detail : null;
      out.innerHTML = `<div class="callout small"><b>${esc(d ? d.message : e.message)}</b>${d && d.reasons ? `<ul>${d.reasons.map((r) => `<li>${escLines(r)}</li>`).join("")}</ul>` : ""}<p class="muted">Failover 계획을 만들지 않았습니다. Primary가 정상이면 Switchover를 사용하세요.</p></div>`;
    } finally { b.disabled = !!$("[data-changed]", v); }
  }));
}


/* ---- galera: membership, quorum, per-node signals, actions (observed values only) ---- */
const GQ = { healthy: ["good", "정상 — 전 구성원 Primary·Synced"], degraded: ["warn", "일부 구성원 빠짐 — 쿼럼 유지"],
  "no-primary": ["bad", "쿼럼 상실 — Primary Component 없음"], "no-primary-partial": ["bad", "Primary 없음 (일부 구성원 미측정)"],
  split: ["bad", "분할 의심 — Primary Component가 둘 이상"], "all-stopped": ["bad", "전 구성원 정지"], old: ["warn", "관측 오래됨 — 지금 상태가 아닐 수 있음"], unmeasured: ["info", "미측정"] };
function galState(n) {
  if (!n) return ["info", "관측 없음"];
  if (n.old) return ["warn", "관측 오래됨"];
  if (n.converting) return ["info", "전환 중"];
  if (!n.sql_ok) return n.systemd && n.systemd !== "active" ? ["bad", `정지 (${n.systemd})`] : ["info", "SQL 미측정"];
  if (!n.cluster_status) return ["info", "wsrep 상태 없음"];
  if (n.cluster_status !== "Primary") return ["bad", n.cluster_status];
  if (n.local_state_comment !== "Synced") return ["warn", n.local_state_comment || "상태 미측정"];
  return n.healthy ? ["good", "Synced"] : ["warn", `ready=${n.ready} connected=${n.connected}`];
}
const nOrDash = (x) => (x == null || x === "" ? "미측정" : esc(x));

function galeraGraph(c, g) {
  const o = g && g.observed, nodes = o ? o.nodes : {}, q = o && o.quorum, prim = new Set(q ? q.primary_members : []);
  const names = c.services.map((s) => s.host_name);
  const W = 680, H = 200, nw = 176, nh = 62, y = 104, step = W / Math.max(1, names.length);
  const pos = Object.fromEntries(names.map((n, i) => [n, step * i + step / 2]));
  let edges = "", tiles = "";
  for (let i = 0; i < names.length; i++) for (let j = i + 1; j < names.length; j++) {
    const a = names[i], b = names[j], na = nodes[a], nb = nodes[b];
    const cls = !na || !nb || !na.cluster_status || !nb.cluster_status ? "info" : prim.has(a) && prim.has(b) ? "good" : "bad";
    const x1 = pos[a], x2 = pos[b], yy = y;
    edges += j === i + 1 ? `<line class="rg-edge ${cls}" x1="${x1 + nw / 2 - 6}" y1="${yy + nh / 2}" x2="${x2 - nw / 2 + 6}" y2="${yy + nh / 2}"/>`
      : `<path class="rg-edge ${cls} gal-arc" d="M${x1} ${yy} Q ${(x1 + x2) / 2} ${yy - 92} ${x2} ${yy}"/>`;
  }
  names.forEach((n) => {
    const x = pos[n] - nw / 2, it = nodes[n], [cls, word] = galState(it);
    tiles += `<g class="rg-node ${cls}"><rect x="${x}" y="${y}" width="${nw}" height="${nh}" rx="9"/>
      <text class="rg-name" x="${x + 14}" y="${y + 24}">${esc(n)}</text><text class="rg-role" x="${x + nw - 12}" y="${y + 24}" text-anchor="end">${GLYPH[cls]} ${esc(word)}</text>
      <text class="rg-sub" x="${x + 14}" y="${y + 46}">${it && it.last_committed != null ? `seqno ${esc(it.last_committed)} · size ${esc(it.cluster_size)}` : "seqno 미측정"}</text></g>`;
  });
  const [qc, qw] = GQ[q ? q.verdict : "unmeasured"] || GQ.unmeasured;
  return `<svg class="rgraph" viewBox="0 0 ${W} ${H}" role="img" aria-label="Galera 구성원 ${names.length}대, ${esc(qw)}">
    <text class="gal-cap" x="12" y="20">${GLYPH[qc]} ${esc(qw)} · Primary Component ${q && q.component_size != null ? `${q.component_size}/${q.expected}` : "미측정"}</text>${edges}${tiles}</svg>`;
}

function galeraPanel(c, g) {
  if (!g) return `<p class="callout small">Galera 상태를 불러오지 못했습니다.</p>`;
  const o = g.observed, q = o && o.quorum, meta = g.galera || {}, can = canChange(), adm = ME.role === "admin";
  const [qc, qw] = GQ[q ? q.verdict : "unmeasured"] || GQ.unmeasured;
  const rows = c.services.map((s) => { const n = o && o.nodes ? o.nodes[s.host_name] : null;
    if (!n) return `<tr><td>${esc(s.host_name)}</td><td colspan="9" class="muted">관측 없음</td></tr>`;
    const st = n.cluster_status ? n : null;
    return `<tr><td><a href="#/hosts/${n.host_id}">${esc(n.host)}</a></td><td>${status({ x: galState(n) }, "x")}</td>
      <td class="num">${st ? nOrDash(n.cluster_size) : "미측정"}</td><td class="small">${st ? `${nOrDash(n.ready)} / ${nOrDash(n.connected)}` : "미측정"}</td>
      <td class="num">${st ? nOrDash(n.last_committed) : "미측정"}</td><td class="num">${st ? nOrDash(n.local_recv_queue) : "미측정"}</td>
      <td class="num">${st ? nOrDash(n.flow_control_paused) : "미측정"}</td><td class="num">${st ? nOrDash(n.local_cert_failures) : "미측정"}</td>
      <td class="num">${st ? nOrDash(n.local_bf_aborts) : "미측정"}</td><td class="small">${esc(n.systemd || "미측정")}${n.systemd_sub ? `/${esc(n.systemd_sub)}` : ""}</td></tr>`
      + (n.sql_error ? `<tr class="sub"><td></td><td colspan="9" class="small bad-text">${esc(n.sql_error)}</td></tr>` : ""); }).join("");
  const alerts = (o && o.alerts) || [];
  const check = (g.jobs || []).find((j) => j.type === "galera-check" && ["succeeded", "failed"].includes(j.status));
  const conflict = (g.jobs || []).find((j) => j.type === "galera-check" && j.conflict);
  const events = ((o && o.events) || []).slice(-10).reverse();
  const hist = (meta.history || []).slice(-8).reverse();
  const sig = (x) => (x || []).filter((v) => v != null).join(" · ") || "-";
  const jobLine = (j) => `<li><a href="#/jobs/${j.id}">#${j.id}</a> ${esc(j.title)} ${status(JOB_STATE, j.status)} ${fmtTs(j.created_at)}${j.transfer ? ` · 상태 전송 <b>${esc(j.transfer)}</b>` : ""}${Object.keys(j.joins || {}).length ? ` · ${Object.entries(j.joins).map(([n, k]) => `${esc(n)} ${esc(k || "?")}`).join(", ")}` : ""}${j.decision ? ` · ${esc(j.decision.mode)} → ${esc(j.decision.node || "-")}` : ""}</li>`;
  return `<div class="gal" data-gcluster="${c.id}">
    <div data-live="gal-${c.id}"><div class="section-head mt"><h3>Galera 멤버십</h3><span class="small muted">${g.observed_age_s == null ? "관측 없음" : `관측 ${Math.round(g.observed_age_s)}초 전`} · wsrep_cluster_name ${esc(meta.cluster_name || "-")} · server_id ${esc(meta.server_id ?? "-")} · wsrep GTID 도메인 ${esc(meta.wsrep_gtid_domain_id ?? "-")} · SST ${esc(meta.sst_method || "-")}</span></div>
    <p class="gal-quorum">${status({ x: [qc, qw] }, "x")} <span class="small muted">과반 기준 ${q ? q.majority : "?"}대 · Primary ${q ? esc((q.primary_members || []).join(", ") || "없음") : "미측정"}${q && q.non_primary.length ? ` · non-Primary ${esc(q.non_primary.join(", "))}` : ""}${q && (q.stopped || []).length ? ` · 정지 ${esc(q.stopped.join(", "))}` : ""}${q && q.unmeasured.length ? ` · 미측정 ${esc(q.unmeasured.join(", "))}` : ""}${q && q.state_uuid ? ` · UUID <span class="mono">${esc(q.state_uuid)}</span>` : ""}</span></p>
    ${alerts.map((a) => `<div class="callout ${a.level === "bad" ? "bad" : ""} small"><b>${esc(a.host || "")} ${esc(a.what)}</b>${a.why ? ` — ${esc(a.why)}` : ""}${a.action ? ` <span class="muted">→ ${escLines(a.action)}</span>` : ""}</div>`).join("")}
    <div class="rgraph-wrap">${galeraGraph(c, g)}</div>
    <div class="tablewrap"><table><thead><tr><th>노드</th><th>상태</th><th title="wsrep_cluster_size: 이 노드가 보는 구성 크기">size</th><th>ready / connected</th><th title="wsrep_last_committed">seqno</th><th title="wsrep_local_recv_queue: 적용 대기 write-set">수신 큐</th><th title="wsrep_flow_control_paused: 흐름 제어로 멈춘 시간 비율(마지막 FLUSH STATUS 이후 누적)">흐름 제어</th><th title="wsrep_local_cert_failures: 인증 충돌로 실패한 로컬 트랜잭션(누적)">인증 실패</th><th title="wsrep_local_bf_aborts: 다른 노드 write-set에 밀려 중단된 로컬 트랜잭션(누적)">BF 중단</th><th>systemd</th></tr></thead>
      <tbody>${rows}</tbody></table></div></div>
    <p class="small muted">상태는 각 노드에서 수집한 wsrep 값 그대로입니다. 수집이 실패한 노드는 '미측정'으로 두고 정지로 단정하지 않습니다(정지는 systemd 관측이 있을 때만). 카운터는 기동 이후 누적값입니다.</p>
    <div class="cols even mt">
      <div><h3>일관성·충돌 점검</h3>${check ? `<p class="small">${status(JOB_STATE, check.status)} <a href="#/jobs/${check.id}">작업 #${check.id}</a> · ${ago(check.finished_at)} · CHECKSUM ${esc(check.consistency || "결과 없음")}</p>` : '<p class="small muted">아직 점검하지 않았습니다.</p>'}
        ${conflict && conflict.conflict ? `<p class="small">충돌 시험 <a href="#/jobs/${conflict.id}">#${conflict.id}</a>: ${esc(conflict.conflict.first_committer)} 먼저 커밋 → ${esc(conflict.conflict.aborted)} COMMIT <b>${esc(conflict.conflict.a_commit)}</b></p>` : ""}
        ${can ? `<div class="row"><button data-gcheck="${c.id}">멤버십·일관성 점검</button><button data-gcheck="${c.id}" data-conflict="1">점검 + 동시 쓰기 충돌 시험</button></div>` : ""}</div>
      <div><h3>상태 변화 (DBOC 관측)</h3>${events.length ? `<ul class="small plain">${events.map((e) => `<li>${fmtTs(e.ts)} <b>${esc(e.host)}</b> ${esc(sig(e.from))} → ${esc(sig(e.to))}</li>`).join("")}</ul><p class="small faint">${esc(g.interval_s)}초 간격 수집 사이의 짧은 변화는 기록되지 않을 수 있습니다.</p>` : '<p class="small muted">관측된 변화 없음.</p>'}</div>
    </div>
    <details class="fold mt" ${hist.length || (g.jobs || []).length ? "open" : ""}><summary>장애·복구 이력 (작업 ${(g.jobs || []).length}건)</summary><div class="body">
      ${hist.length ? `<ul class="small plain">${hist.map((h) => `<li>${fmtTs(h.ts)} ${esc(h.kind)} — ${esc(h.text)}</li>`).join("")}</ul>` : ""}
      <ul class="small plain">${(g.jobs || []).map(jobLine).join("") || "<li class='muted'>작업 없음</li>"}</ul></div></details>
    ${adm ? `<hr class="sep"><h3>복구</h3><div class="ractions">
      <div class="ract"><b>Galera 복구 (부트스트랩)</b><p class="small muted">쿼럼을 잃었거나 전 노드가 정지했을 때만. 모든 구성원을 관측할 수 있어야 하고, 살아 있는 Primary가 있으면 거부합니다. 가장 앞선 노드(seqno) 하나만 기준으로 삼습니다.</p>
        <div class="row"><button class="danger" data-grecover="${c.id}">상태 확인 후 계획</button></div><div class="replfo hidden" data-grecover-out></div></div>
      <div class="ract"><b>강제 SST</b><p class="small muted">한 노드의 데이터 디렉터리를 보존 이동하고 donor에서 전체 복사(SST)로 다시 채웁니다. 나머지 구성원이 모두 정상일 때만.</p>
        <div class="row"><select data-gresync-node aria-label="강제 SST 대상">${c.services.map((s) => `<option value="${s.id}">${esc(s.host_name)}</option>`).join("")}</select><button class="danger" data-gresync="${c.id}">계획 만들기</button></div><div class="replfo hidden" data-gresync-out></div></div>
      ${g.converted_from === "replication" ? `<div class="ract"><b>전환 전 복제 구성으로 되돌리기</b><p class="small muted">Galera 전환 때 보존한 데이터 디렉터리·설정으로 되돌리고 GTID 복제를 다시 연결합니다. 데이터는 전환 직전 시점으로 돌아가며, 현재(Galera) 데이터 디렉터리는 지우지 않고 보관합니다.</p>
        <div class="row"><button class="danger" data-grevert="${c.id}">사전 점검·계획</button></div><div class="replfo hidden" data-grevert-out></div></div>` : ""}
      <div class="ract"><b>노드 중지·시작·장애 주입</b><p class="small muted">노드별 서버 화면에서 합니다. 정상 종료는 '정상 이탈'(쿼럼 기준 축소), 장애 주입은 비정상 이탈입니다. 시작은 Primary Component가 있을 때만 허용합니다.</p>
        <div class="row">${c.services.map((s) => `<a class="btn" href="#/hosts/${s.host_id}">${esc(s.host_name)}</a>`).join("")}</div></div>
    </div>` : ""}
  </div>`;
}

function planOrReasons(btn, outSel, path, body, label) {
  const out = btn.closest(".ract").querySelector(outSel);
  return async () => {
    btn.disabled = true; out.classList.remove("hidden"); out.innerHTML = `<p class="small muted">${esc(label)}</p>`;
    try { const j = await api(path, { method: "POST", body: body() }); location.hash = `#/jobs/${j.id}`; }
    catch (e) {
      const d = e.detail && typeof e.detail === "object" ? e.detail : null;
      out.innerHTML = `<div class="callout small"><b>${esc(d ? d.message : e.message)}</b>${d && d.reasons && d.reasons.length ? `<ul>${d.reasons.map((r) => `<li>${escLines(r)}</li>`).join("")}</ul>` : ""}<p class="muted">계획을 만들지 않았습니다. 원격 서버는 바뀌지 않았습니다.</p></div>`;
    } finally { btn.disabled = !!$("[data-changed]"); }
  };
}

function bindGalera(v) {
  $$("[data-gcheck]", v).forEach((b) => b.addEventListener("click", async () => {
    try { const j = await api(`/clusters/${b.dataset.gcheck}/galera/check`, { method: "POST", body: { conflict: !!b.dataset.conflict } }); location.hash = `#/jobs/${j.id}`; } catch (e) { fail(e); }
  }));
  $$("[data-grecover]", v).forEach((b) => b.addEventListener("click", planOrReasons(b, "[data-grecover-out]", `/clusters/${b.dataset.grecover}/galera/recover`, () => ({}), "모든 구성원의 상태와 위치(seqno)를 확인하는 중…")));
  $$("[data-gresync]", v).forEach((b) => b.addEventListener("click", planOrReasons(b, "[data-gresync-out]", `/clusters/${b.dataset.gresync}/galera/resync`,
    () => ({ service_id: +b.closest(".ract").querySelector("[data-gresync-node]").value }), "다른 구성원 상태를 확인하는 중…")));
  $$("[data-grevert]", v).forEach((b) => b.addEventListener("click", planOrReasons(b, "[data-grevert-out]", `/clusters/${b.dataset.grevert}/galera/revert`, () => ({}), "보존 복사본과 여유 공간을 확인하는 중… (원격 변경 없음)")));
  $$("[data-gconv]", v).forEach((b) => b.addEventListener("click", planOrReasons(b, "[data-gconv-out]", `/clusters/${b.dataset.gconv}/galera/convert`,
    () => ({ seed_service_id: b.dataset.seed ? +b.dataset.seed : null, galera_name: b.closest(".ract").querySelector("[data-gname]").value.trim() }),
    "전 노드 패키지·포트·디스크·데이터·복제 상태를 점검하는 중… (원격 변경 없음)")));
}

/* ======================================================================
   Backups
   ====================================================================== */
const BK_STATUS = { ok: ["good", "완료"], running: ["info", "진행 중"], failed: ["bad", "실패"] };
const BK_VERIFY = { verified: ["good", "복원 검증됨"], loaded: ["warn", "적재만 확인"], unverified: ["warn", "미검증"], failed: ["bad", "검증 실패"] };
const fmtBytes = (n) => (n == null ? "-" : n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KiB` : `${(n / 1048576).toFixed(1)} MiB`);
async function viewBackups(v) {
  const [list, clusters, policies, store] = await Promise.all([api("/backups"), api("/clusters"), api("/backup-policies"), api("/backups/storage")]);
  const managed = clusters.filter((c) => c.mode === "managed");
  const can = canChange(), adm = ME.role === "admin";
  const polOf = (cid) => policies.find((x) => x.cluster_id === cid);
  const PURPOSE = { manual: "수동", "pre-restore": "복원 전 자동", scheduled: "예약" };
  const every = (m) => (m % 1440 === 0 ? `${m / 1440}일` : m % 60 === 0 ? `${m / 60}시간` : `${m}분`);
  const policyRow = (c) => { const x = polOf(c.id);
    return `<div class="ract"><b>${esc(c.name)}</b>
      ${x ? `<p class="small">${x.enabled ? status({ g: ["good", "사용 중"] }, "g") : status({ n: ["none", "꺼짐"] }, "n")} ${every(x.interval_min)}마다 · 최근 ${x.keep}개 보관 · ${x.verify ? "새 백업 자동 복원 검증" : "자동 검증 안 함"}<br>
        마지막 실행 ${x.last_run_at ? `${ago(x.last_run_at)}${x.last_job_id ? ` (<a href="#/jobs/${x.last_job_id}">작업 #${x.last_job_id}</a>)` : " (계획 거부 — 이벤트 확인)"}` : "없음"} · 다음 실행 ${x.enabled && x.next_run_at ? fmtTs(x.next_run_at) : "-"}<br>
        이 정책의 백업 ${x.backups?.n ?? 0}개 (파일 정리됨 ${x.backups?.pruned ?? 0}개), 보관 중 ${fmtBytes(x.backups?.bytes ?? 0)}</p>` : '<p class="small muted">예약 백업이 없습니다.</p>'}
      ${adm ? `<form class="row wrap" data-polf="${c.id}"><label class="inl">간격(분) <input name="interval_min" type="number" min="10" max="10080" value="${x ? x.interval_min : 1440}"></label>
        <label class="inl">보관 개수 <input name="keep" type="number" min="1" max="100" value="${x ? x.keep : 7}"></label>
        <label class="inl"><input name="verify" type="checkbox" ${!x || x.verify ? "checked" : ""}> 자동 복원 검증</label><label class="inl"><input name="enabled" type="checkbox" ${!x || x.enabled ? "checked" : ""}> 사용</label>
        <button>${x ? "정책 저장" : "정책 만들기"}</button></form>` : ""}
      ${x && can ? `<button class="small-btn" data-polrun="${x.id}">지금 실행</button>` : ""}</div>`; };
  v.innerHTML = `${page("백업", "논리 백업(mariadb-dump)을 Controller에 보관합니다. '복원 검증'은 격리된 임시 인스턴스에 실제로 복원해 매니페스트의 테이블 체크섬과 비교한 결과입니다. 쓰기를 받고 있던 서버의 사본은 비교할 체크섬이 없어 '적재만 확인'으로 표시합니다. 둘 다 아닌 백업은 복원할 수 없습니다.")}
    ${can ? `<section class="panel"><div class="section-head"><h2>새 백업</h2></div>
      ${managed.length ? `<form id="bkf" class="row wrap">
        <label class="inl">클러스터 <select name="cluster" id="bkc">${managed.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("")}</select></label>
        <label class="inl">원천 <select name="source" id="bks"></select></label>
        <button class="primary">백업 만들기</button></form>
        <p class="small muted">자동 선택은 복제가 정상인 Replica입니다. Replica의 SQL 스레드를 잠시 멈춰 모든 DB를 한 GTID 시점에 맞춥니다 (Primary 영향 없음, 그동안 그 Replica 지연 증가).</p>`
        : empty("백업할 클러스터가 없습니다", "<p>DBOC가 관리하는 클러스터만 백업합니다.</p>")}</section>` : ""}
    ${managed.length ? `<section class="panel section"><div class="section-head"><h2>예약 백업·보관 정책</h2><span class="small muted">스케줄러가 ${store.scheduler_tick ? `${ago(store.scheduler_tick)} 마지막 확인` : "아직 확인 전"} · 30초 간격</span></div>
      <div class="ractions">${managed.map(policyRow).join("")}</div>
      <p class="small muted">예약 백업은 일반 백업 작업과 같은 경로(계획·잠금·로그·검증)로 실행됩니다. 보관 개수를 넘으면 이 정책이 만든 오래된 백업의 파일만 지웁니다 — 수동·복원 전 백업과 가장 최근에 복원 검증된 백업은 지우지 않으며 목록 기록은 남깁니다. Controller가 꺼져 있던 동안 놓친 실행은 한 번만 따라잡습니다.</p></section>` : ""}
    <section class="panel section"><div class="section-head"><h2>보관 공간</h2></div>
      <dl class="plan-meta"><dt>백업 파일</dt><dd>${fmtBytes(store.used_bytes)} (<span class="mono">${esc(store.root)}</span>)</dd><dt>파일시스템 여유</dt><dd>${(store.fs_free / 1073741824).toFixed(1)} GiB / ${(store.fs_total / 1073741824).toFixed(1)} GiB</dd>
        ${store.by_purpose.map((b) => `<dt>${esc(b.cluster || "-")} · ${esc(PURPOSE[b.purpose] || b.purpose)}</dt><dd>${b.n}개, ${fmtBytes(b.bytes)}</dd>`).join("")}</dl>
      <p class="small muted">백업은 Controller 디스크 한 곳에만 있습니다. Controller 디스크를 잃으면 백업도 잃습니다 — 외부 보관(오프사이트 복제)은 미구현입니다.</p></section>
    <section class="panel section"><div class="section-head"><h2>백업 목록</h2><span class="small muted">보관 위치: Controller var/backups (노드 밖, 0700).</span></div>
      ${list.length ? `<div class="tablewrap"><table><thead><tr><th>#</th><th>생성</th><th>클러스터 · 원천</th><th>목적</th><th>기준 GTID</th><th>DB</th><th>크기</th><th>상태</th><th>복원 검증</th><th></th></tr></thead><tbody>
      ${list.map((b) => { const m = b.manifest || {}, vd = b.verify_detail || {};
        return `<tr><td class="num muted">${b.id}</td><td class="small num nowrap">${fmtTs(b.created_at)}</td>
          <td class="nowrap">${esc(b.cluster_name || "-")} · ${esc(b.source_host)}<div class="small muted">${m.source_role === "replica" ? "Replica (시점 고정)" : m.source_role === "primary" ? "Primary (DB별 시점)" : ""}</div></td>
          <td class="small nowrap">${esc(PURPOSE[b.purpose] || b.purpose)}${b.policy_id ? ` (정책 #${b.policy_id})` : ""}</td><td class="mono small nowrap">${esc(b.gtid || "-")}</td>
          <td class="small">${esc((m.databases || []).join(", "))}</td><td class="num small nowrap">${fmtBytes(b.size)}</td><td>${b.pruned_at ? `${status({ p: ["none", "파일 정리됨"] }, "p")}<div class="small muted">${ago(b.pruned_at)}</div>` : status(BK_STATUS, b.status)}</td>
          <td>${status(BK_VERIFY, b.verify_status === "verified" && !vd.checksum_compared ? "loaded" : b.verify_status)}${b.verified_at ? `<div class="small muted">${ago(b.verified_at)}${vd.host ? ` · ${esc(vd.host)}` : ""}${vd.checksum_compared ? ` · 테이블 ${vd.checksum_compared}개` : ""}</div>` : ""}</td>
          <td class="nowrap">${can && b.status === "ok" && !b.pruned_at ? `<button class="small-btn" data-verify="${b.id}">복원 검증</button>` : ""}${adm && b.status === "ok" && !b.pruned_at && ["verified", "loaded"].includes(b.verify_status) ? ` <button class="small-btn" data-restore="${b.id}">복원…</button>` : ""}</td></tr>
          <tr class="hidden rsrow" data-rsrow="${b.id}"><td></td><td colspan="9"><div class="callout bad small"><b>복원은 선택한 DB의 테이블을 이 백업 시점 내용으로 덮어씁니다.</b> 백업 이후 쓰인 데이터는 사라지고, 복제로 모든 Replica에도 반영됩니다. 실행 전 같은 DB의 현재 상태를 자동으로 백업합니다. 다음 화면에서 영향 테이블을 확인하고 서버 이름을 입력해 승인해야 실행됩니다.</div>
            <div class="row wrap">${(m.databases || []).map((d) => `<label class="inl"><input type="checkbox" value="${esc(d)}" ${d === "dboc_meta" ? "disabled" : ""}> ${esc(d)}${d === "dboc_meta" ? " (제외: DBOC 내부)" : ""}</label>`).join("")}
            <button class="danger" data-rsgo="${b.id}">복원 계획 만들기</button></div></td></tr>`; }).join("")}
      </tbody></table></div>` : empty("백업이 없습니다", "<p>위에서 첫 백업을 만드세요.</p>")}</section>`;
  const fillSrc = () => { const c = managed.find((x) => x.id === +$("#bkc", v).value); if (!c) return;
    $("#bks", v).innerHTML = `<option value="">자동 (정상 Replica 우선)</option>` + c.services.map((s) => `<option value="${s.id}">${esc(s.host_name)}${c.desired?.primary_service_id === s.id ? " (Primary)" : ""}</option>`).join(""); };
  if ($("#bkc", v)) { fillSrc(); $("#bkc", v).addEventListener("change", fillSrc);
    $("#bkf", v).addEventListener("submit", async (ev) => { ev.preventDefault();
      try { const j = await api(`/clusters/${$("#bkc", v).value}/backups`, { method: "POST", body: { source_service_id: $("#bks", v).value ? +$("#bks", v).value : null } }); location.hash = `#/jobs/${j.id}`; } catch (e) { fail(e); } }); }
  $$("[data-polf]", v).forEach((f) => f.addEventListener("submit", async (ev) => { ev.preventDefault();
    try { await api(`/clusters/${f.dataset.polf}/backup-policy`, { method: "POST", body: { interval_min: +f.interval_min.value, keep: +f.keep.value, verify: f.verify.checked, enabled: f.enabled.checked } });
      toast("예약 백업 정책을 저장했습니다"); viewBackups(v); } catch (e) { fail(e); } }));
  $$("[data-polrun]", v).forEach((b) => b.addEventListener("click", async () => { try { const j = await api(`/backup-policies/${b.dataset.polrun}/run`, { method: "POST", body: {} }); location.hash = `#/jobs/${j.id}`; } catch (e) { fail(e); } }));
  $$("[data-verify]", v).forEach((b) => b.addEventListener("click", async () => { try { const j = await api(`/backups/${b.dataset.verify}/verify`, { method: "POST", body: {} }); location.hash = `#/jobs/${j.id}`; } catch (e) { fail(e); } }));
  $$("[data-restore]", v).forEach((b) => b.addEventListener("click", () => $(`[data-rsrow="${b.dataset.restore}"]`, v).classList.toggle("hidden")));
  $$("[data-rsgo]", v).forEach((b) => b.addEventListener("click", async () => {
    const dbs = $$(`[data-rsrow="${b.dataset.rsgo}"] input:checked`, v).map((i) => i.value);
    if (!dbs.length) return toast("복원할 DB를 선택하세요", true);
    try { const j = await api(`/backups/${b.dataset.rsgo}/restore`, { method: "POST", body: { databases: dbs } }); location.hash = `#/jobs/${j.id}`; } catch (e) { fail(e); }
  }));
}

/* ======================================================================
   Monitor
   ====================================================================== */
const BASE_METRICS = [
  ["cpu_pct", "CPU 사용률", "%", "SSH /proc"], ["load1", "Load (1분)", "", "SSH /proc"], ["mem_used_pct", "메모리 사용률", "%", "SSH /proc"], ["data_fs_used_pct", "데이터 파일시스템 사용률", "%", "SSH df"],
  ["qps", "QPS", "/s", "SQL Questions 증분"], ["threads_connected", "연결 수", "", "SQL Threads_connected"], ["threads_running", "실행 중 스레드", "", "SQL Threads_running"], ["bp_hit_pct", "버퍼풀 적중률", "%", "SQL 구간 증분"],
];
const REPL_METRICS = [["repl_hb_lag", "복제 지연 (하트비트)", "초", "Primary 하트비트 − 적용된 하트비트"], ["repl_sbm", "Seconds_Behind_Master", "초", "SHOW REPLICA STATUS"],
  ["repl_gtid_behind", "GTID 뒤처짐", "건", "받은 GTID − 적용 GTID"]];
async function viewMonitor(v, arg) {
  const [allHosts, clusters] = await Promise.all([api("/hosts"), api("/clusters")]);
  const hosts = allHosts.filter((h) => h.hostkey_fingerprint);
  const hid = +(arg || (hosts[0] && hosts[0].id));
  const isReplica = clusters.some((c) => c.topology === "replication" && c.services.some((s) => s.host_id === hid && s.id !== c.desired?.primary_service_id));
  const METRICS = isReplica ? [...REPL_METRICS, ...BASE_METRICS] : BASE_METRICS;
  const minutes = +(sessionStorage.getItem("dboc_minutes") || 60);
  v.innerHTML = `${page("모니터", "SQL은 10초, OS는 30초마다 실측합니다. 수집에 실패한 구간은 선을 끊고 0으로 채우지 않습니다.",
    `<select id="h" aria-label="서버">${hosts.map((h) => `<option value="${h.id}" ${h.id === hid ? "selected" : ""}>${esc(h.name)}</option>`).join("")}</select>
     <div class="seg" role="group" aria-label="기간">${[15, 60, 360, 1440].map((m) => `<button data-m="${m}" class="${m === minutes ? "on" : ""}" aria-pressed="${m === minutes}">${m < 60 ? m + "분" : m / 60 + "시간"}</button>`).join("")}</div>`)}
    <div class="charts" id="charts">${hosts.length ? "" : empty("모니터할 서버가 없습니다", "<p>서버를 등록하고 호스트 키를 신뢰하면 수집을 시작합니다.</p>")}</div>`;
  $("#h", v).addEventListener("change", (e) => (location.hash = `#/monitor/${e.target.value}`));
  $$("[data-m]", v).forEach((b) => b.addEventListener("click", () => { sessionStorage.setItem("dboc_minutes", b.dataset.m); clearTimers(); viewMonitor(v, hid); }));
  if (!hid) return;
  const draw = async () => {
    const box = $("#charts", v); if (!box) return;
    const data = await Promise.all(METRICS.map(([n]) => api(`/hosts/${hid}/metrics?name=${n}&minutes=${minutes}`)));
    box.innerHTML = METRICS.map(([n, t, u, src], i) => { const pts = data[i].points; const last = pts.length ? pts[pts.length - 1] : null;
      return `<div class="chartcard"><header><div><b>${esc(t)}</b><div class="src">${esc(src)}${last ? ` · ${ago(last[0])}` : ""}</div></div><div class="v">${last == null ? '<small>미측정</small>' : `${fmtNum(last[1])}<small>${u}</small>`}</div></header><div class="chart" data-i="${i}"></div></div>`; }).join("");
    $$(".chart", box).forEach((el) => lineChart(el, data[+el.dataset.i].points, METRICS[+el.dataset.i][2], minutes));
  };
  await draw();
  tick(v, () => location.hash.startsWith("#/monitor") && draw().catch(() => {}), 15000);
}

function lineChart(el, pts, unit, minutes) {
  // viewBox matches the rendered width, so text keeps its true proportions (no non-uniform stretch)
  const W = Math.max(240, Math.round(el.clientWidth || 520)), H = 130, L = 36, R = 8, T = 8, B = 18;
  if (!pts.length) { el.innerHTML = `<div class="chart-empty"><span>이 기간에 수집된 값이 없습니다 (미측정)</span></div>`; return; }
  const now = Date.now() / 1000, x0 = now - minutes * 60;
  const ys = pts.map((p) => p[1]);
  let ymax = Math.max(...ys), ymin = Math.min(0, ...ys);
  if (unit === "%") ymax = Math.max(ymax, 10) > 50 ? 100 : Math.max(10, Math.ceil(ymax / 10) * 10);
  if (ymax === ymin) ymax = ymin + 1;
  const sx = (t) => L + ((t - x0) / (now - x0)) * (W - L - R), sy = (y) => T + (1 - (y - ymin) / (ymax - ymin)) * (H - T - B);
  const gaps = pts.slice(1).map((p, i) => p[0] - pts[i][0]).sort((a, b) => a - b);
  const gapMax = (gaps[Math.floor(gaps.length / 2)] || 30) * 3;
  let d = "";
  pts.forEach((p, i) => { d += (i === 0 || p[0] - pts[i - 1][0] > gapMax ? "M" : "L") + sx(p[0]).toFixed(1) + "," + sy(p[1]).toFixed(1); });
  const ticks = [ymin, (ymin + ymax) / 2, ymax];
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="시계열, 최근 값 ${fmtNum(ys[ys.length - 1])}${unit}">
    ${ticks.map((t) => `<line class="grid-line" x1="${L}" x2="${W - R}" y1="${sy(t)}" y2="${sy(t)}" vector-effect="non-scaling-stroke"/><text class="axis" x="${L - 5}" y="${sy(t) + 3}" text-anchor="end">${fmtNum(t)}</text>`).join("")}
    <text class="axis" x="${L}" y="${H - 4}">-${minutes < 60 ? minutes + "분" : minutes / 60 + "시간"}</text><text class="axis" x="${W - R}" y="${H - 4}" text-anchor="end">지금</text>
    <path class="series" d="${d}" vector-effect="non-scaling-stroke"/>
    <line class="cross hidden" y1="${T}" y2="${H - B}" vector-effect="non-scaling-stroke"/><circle class="dot hidden" r="4"/>
    <rect x="${L}" y="0" width="${W - L - R}" height="${H}" fill="transparent"/></svg><div class="tip hidden"></div>`;
  const svg = $("svg", el), cross = $(".cross", el), dot = $(".dot", el), tip = $(".tip", el);
  svg.addEventListener("mousemove", (ev) => {
    const r = svg.getBoundingClientRect(); const t = x0 + ((ev.clientX - r.left) / r.width * W - L) / (W - L - R) * (now - x0);
    let best = pts[0]; for (const p of pts) if (Math.abs(p[0] - t) < Math.abs(best[0] - t)) best = p;
    const x = sx(best[0]), y = sy(best[1]);
    cross.setAttribute("x1", x); cross.setAttribute("x2", x); dot.setAttribute("cx", x); dot.setAttribute("cy", y);
    cross.classList.remove("hidden"); dot.classList.remove("hidden"); tip.classList.remove("hidden");
    tip.textContent = `${fmtTime(best[0])}  ${fmtNum(best[1])}${unit}`;
    const px = (x / W) * r.width; tip.style.left = Math.min(px + 8, r.width - 130) + "px"; tip.style.top = "0px";
  });
  svg.addEventListener("mouseleave", () => { cross.classList.add("hidden"); dot.classList.add("hidden"); tip.classList.add("hidden"); });
}

/* ======================================================================
   Jobs
   ====================================================================== */
async function viewJobs(v, id) {
  if (id) return viewJob(v, +id);
  const jobs = await api("/jobs");
  const filt = sessionStorage.getItem("dboc_jobfilter") || "all";
  const groups = { all: () => true, active: (j) => j.status === "awaiting-approval" || isActive(j.status), failed: (j) => ["failed", "interrupted"].includes(j.status), succeeded: (j) => j.status === "succeeded" };
  const labels = { all: "전체", active: "진행·승인 대기", failed: "실패·중단", succeeded: "성공" };
  const rows = jobs.filter(groups[filt] || groups.all);
  v.innerHTML = `${page("작업", "모든 변경, 점검, 가져오기는 단계와 로그가 남는 비동기 작업으로 실행됩니다.")}
    <div class="filters" role="group" aria-label="상태 필터">${Object.keys(groups).map((k) => `<button data-f="${k}" class="${k === filt ? "on" : ""}" aria-pressed="${k === filt}">${labels[k]} <span class="faint">${jobs.filter(groups[k]).length}</span></button>`).join("")}</div>
    <section class="panel flush"><div class="tablewrap"><table><thead><tr><th>#</th><th>작업</th><th>대상</th><th>상태</th><th>위험도</th><th>요청</th><th>시작</th><th>소요</th></tr></thead><tbody>
    ${rows.map((j) => `<tr class="click" data-href="#/jobs/${j.id}"><td class="num muted">${j.id}</td><td><a href="#/jobs/${j.id}">${esc(j.title)}</a><div class="small muted">${esc(JOB_TYPE[j.type] || j.type)}${j.error ? ` — ${esc(j.error)}` : ""}</div></td><td>${esc(j.host_name || "-")}</td><td>${status(JOB_STATE, j.status)}</td><td class="small">${esc(RISK[j.risk] || j.risk)}</td><td class="small">${esc(j.created_by)}</td><td class="small num nowrap">${fmtTs(j.started_at || j.created_at)}</td><td class="small num nowrap">${j.finished_at && j.started_at ? dur(j.finished_at - j.started_at) : isActive(j.status) ? "진행 중" : "-"}</td></tr>`).join("") || `<tr><td colspan="8">${empty("해당하는 작업이 없습니다")}</td></tr>`}</tbody></table></div></section>`;
  bindRows(v);
  $$("[data-f]", v).forEach((b) => b.addEventListener("click", () => { sessionStorage.setItem("dboc_jobfilter", b.dataset.f); clearTimers(); viewJobs(v); }));
  tick(v, () => location.hash === "#/jobs" && api("/jobs").then((n) => { if (JSON.stringify(n.map((j) => j.status)) !== JSON.stringify(jobs.map((j) => j.status))) { clearTimers(); viewJobs(v); } }).catch(() => {}), 5000);
}

function progressBar(steps) {
  const n = steps.length || 1, w = 100 / n;
  return `<svg class="progress" viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true"><rect class="track" width="100" height="6" rx="3"/>${steps.map((s, i) => {
    const c = s.status === "succeeded" ? "done" : ["failed", "interrupted"].includes(s.status) ? "fail" : s.status === "running" ? "run" : null;
    return c ? `<rect class="${c}" x="${(i * w).toFixed(2)}" width="${(w - 0.4).toFixed(2)}" height="6"/>` : ""; }).join("")}</svg>`;
}

async function viewJob(v, id) {
  let lastLog = 0;
  const STEP_GLYPH = { pending: "", running: "◐", succeeded: "✓", failed: "✕", "not-run": "–", cancelled: "–", interrupted: "!" };
  const STEP_WORD = { pending: "대기", running: "실행 중", succeeded: "완료", failed: "실패", "not-run": "실행 안 함", cancelled: "취소", interrupted: "중단" };
  const render = async () => {
    const j = await api(`/jobs/${id}`);
    const p = j.plan || {};
    const active = isActive(j.status);
    const done = j.steps.filter((s) => s.status === "succeeded").length;
    v.innerHTML = `
      <div class="pagehead"><div><div class="title"><span class="muted num">#${j.id}</span><h1>${esc(j.title)}</h1>${status(JOB_STATE, j.status, true)}</div>
        <p>${esc(JOB_TYPE[j.type] || j.type)}, 위험도 ${esc(RISK[j.risk] || j.risk)}. ${esc(j.created_by)}가 ${fmtTs(j.created_at)}에 요청${j.approved_by ? `, ${esc(j.approved_by)} 승인` : ""}${j.finished_at && j.started_at ? `, ${dur(j.finished_at - j.started_at)} 소요` : ""}.</p></div>
        <div class="row"><a class="btn ghost" href="#/jobs">작업 목록</a>${j.host_id ? `<a class="btn" href="#/hosts/${j.host_id}">서버 보기</a>` : ""}</div></div>
      ${j.status === "awaiting-approval" ? approvalBox(j) : ""}
      ${j.error ? `<div class="callout bad"><b>실패 또는 중단 원인</b><br>${esc(j.error)}${j.result.stopped_at ? `<br>정지 지점: ${esc(j.result.stopped_at.seq)}단계 «${esc(j.result.stopped_at.title)}»<br>완료된 단계: ${esc((j.result.completed_steps || []).join(" → ") || "없음")}` : ""}${j.result.attention ? `<br><b>지금 상태</b> ${esc(j.result.attention.why)}<br><b>다음 행동</b> ${escLines(j.result.attention.action)}` : ""}</div>` : ""}
      <div class="cols even">
        <section class="panel"><div class="section-head"><h2>단계</h2><span class="muted small num">${done}/${j.steps.length} 완료</span></div>${progressBar(j.steps)}
          <ol class="steps mt">${j.steps.map((s) => `<li class="${esc(s.status)}"><span class="ico" aria-hidden="true">${STEP_GLYPH[s.status] ?? ""}</span><div>${esc(s.title)}${s.outcome ? `<div class="outcome">${esc(s.outcome)}</div>` : ""}${s.detail ? `<pre class="box">${esc(s.detail)}</pre>` : ""}</div><span class="dur">${STEP_WORD[s.status] || esc(s.status)}${s.finished_at && s.started_at ? ` · ${(s.finished_at - s.started_at).toFixed(1)}초` : ""}</span></li>`).join("")}</ol>
          <div class="actions">${active && mayDecide(j) ? `<button id="cancel">중단 요청 (현재 단계 후)</button>` : ""}${["failed", "interrupted", "cancelled"].includes(j.status) && j.type !== "import-observe" && mayDecide(j) ? `<button class="primary" id="retry">다시 계획하기</button><span class="small muted">지금 상태를 다시 확인해 새 계획을 만듭니다.</span>` : ""}</div></section>
        <section class="panel plan"><h2>계획</h2><div class="mt">${planView(p)}</div></section>
      </div>
      ${Object.keys(j.result || {}).length ? `<details class="fold section"><summary>결과 데이터</summary><div class="body"><pre class="box">${esc(JSON.stringify(j.result, null, 2))}</pre></div></details>` : ""}
      <div class="section"><div class="section-head"><h2>실행 로그</h2><span class="muted small">${active ? "실시간으로 이어집니다" : "비밀 값과 비밀번호 해시는 가려서 기록합니다"}</span></div><div class="log" id="log" tabindex="0" aria-label="실행 로그"></div></div>`;
    lastLog = 0;
    await pullLogs();
    bind(j);
    return j;
  };
  const pullLogs = async () => {
    const box = $("#log", v); if (!box) return;
    const rows = await api(`/jobs/${id}/logs?after=${lastLog}`);
    const stick = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
    rows.forEach((r) => { lastLog = r.id; const d = document.createElement("div"); d.className = r.level;
      d.innerHTML = `<span class="ts">${fmtTime(r.ts)}</span> ${esc(r.message)}`; box.appendChild(d); });
    if (stick && rows.length) box.scrollTop = box.scrollHeight;
  };
  const bind = (j) => {
    const ap = $("#approve", v);
    if (ap) ap.addEventListener("click", async () => { try { await api(`/jobs/${id}/approve`, { method: "POST", body: { confirm: $("#confirm", v)?.value || null } }); toast("승인했습니다. 실행을 시작합니다."); state = await render(); } catch (e) { fail(e); } });
    const rj = $("#reject", v); if (rj) rj.addEventListener("click", async () => { try { await api(`/jobs/${id}/cancel`, { method: "POST" }); toast("작업을 거부했습니다"); state = await render(); } catch (e) { fail(e); } });
    const c = $("#cancel", v); if (c) c.addEventListener("click", async () => { if (!confirm("현재 단계가 끝나면 작업을 멈춥니다.")) return; try { await api(`/jobs/${id}/cancel`, { method: "POST" }); toast("중단을 요청했습니다"); } catch (e) { fail(e); } });
    const r = $("#retry", v); if (r) r.addEventListener("click", async () => { try { const n = await api(`/jobs/${id}/retry`, { method: "POST" }); location.hash = `#/jobs/${n.id}`; } catch (e) { fail(e); } });
  };
  let state = await render();
  tick(v, async () => {
    if (!location.hash.startsWith(`#/jobs/${id}`)) return;
    if (document.activeElement && document.activeElement.id === "confirm") return; // don't wipe the approval input while typing
    const j = await api(`/jobs/${id}`).catch(() => null); if (!j) return;
    const changed = j.status !== state.status || JSON.stringify(j.steps.map((s) => s.status)) !== JSON.stringify(state.steps.map((s) => s.status));
    if (changed) state = await render(); else await pullLogs();
  }, 1500);
}

const mayDecide = (j) => (j.admin_only ? ME.role === "admin" : canChange());   /* the server asks for the same */
function approvalBox(j) {
  const needName = ["medium", "high"].includes(j.risk);
  if (!mayDecide(j)) return `<div class="approval"><h2>승인 대기</h2><p>${j.admin_only ? "관리자" : "관리자 또는 운영자"}의 승인을 기다리고 있습니다.</p></div>`;
  return `<div class="approval"><h2>승인이 필요합니다</h2><p>대상 <b>${esc(j.host_name)}</b>, 위험도 ${esc(RISK[j.risk] || j.risk)}. 계획에서 실제 변경, 데이터 영향, 중단 가능성을 확인한 뒤 실행하세요.</p>
    ${needName ? `<label for="confirm">확인하려면 대상 서버 이름 <b>${esc(j.host_name)}</b>을(를) 입력하세요</label><input id="confirm" autocomplete="off" spellcheck="false">` : ""}
    <div class="actions"><button class="primary" id="approve">승인하고 실행</button><button id="reject">거부</button></div></div>`;
}

const PLAN_TEXT = [["method", "방법"], ["impact", "영향"], ["storage", "보관"], ["gtid_check", "GTID 확인"], ["after", "이후"], ["free_mib", "검증 노드 여유(MiB)"]];
const PLAN_OBJ = [["evidence", "장애 근거 (교차 확인)"], ["candidate", "승격 후보"], ["source", "백업 원천"], ["backup", "백업"], ["node", "대상 노드"], ["primary", "현재 Primary"], ["tables", "영향 테이블 (현재 행 수 → 백업 행 수)"],
  ["checks", "사전 점검 (원격 변경 없음)"], ["backends", "백엔드 (DBOC 모델 기준 — 실제 역할은 ProxySQL 모니터가 관측해 정함)"], ["hostgroups", "hostgroup"], ["policy", "라우팅 정책"], ["policy_diff", "정책 변경 (이전 → 이후)"], ["state", "현재 상태"]];
function kv(o) {
  if (o == null || typeof o !== "object") return `<span class="mono small">${esc(o ?? "-")}</span>`;
  if (Array.isArray(o) && o.length && o.every((x) => x && typeof x === "object" && !Array.isArray(x))) {
    const cols = [...new Set(o.flatMap((x) => Object.keys(x)))];
    return `<div class="tablewrap"><table><thead><tr>${cols.map((c) => `<th class="mono small">${esc(c)}</th>`).join("")}</tr></thead><tbody>${o.map((x) => `<tr>${cols.map((c) => `<td class="small">${esc(typeof x[c] === "object" && x[c] !== null ? JSON.stringify(x[c]) : x[c] ?? "-")}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  }
  if (Array.isArray(o)) return `<span class="small">${esc(o.map((x) => (typeof x === "object" ? JSON.stringify(x) : x)).join(", "))}</span>`;
  return `<dl class="plan-meta kv">${Object.entries(o).map(([k, x]) => `<dt class="mono small">${esc(k)}</dt><dd class="small">${x && typeof x === "object" && !Array.isArray(x) ? kv(x) : `<span class="mono">${esc(Array.isArray(x) ? x.join(", ") : x ?? "-")}</span>`}</dd>`).join("")}</dl>`;
}
function planView(p) {
  if (!p || !Object.keys(p).length) return '<p class="muted">계획 정보가 없습니다.</p>';
  return `<p class="plan-sum">${esc(p.summary || "")}</p>
    <dl class="plan-meta">${p.data_impact ? `<dt>데이터 영향</dt><dd>${esc(p.data_impact)}</dd>` : ""}${p.downtime ? `<dt>중단 가능성</dt><dd>${esc(p.downtime)}</dd>` : ""}
      ${p.identity ? Object.entries(p.identity).map(([k, x]) => `<dt class="mono small">${esc(k)}</dt><dd class="mono small">${esc(typeof x === "object" ? JSON.stringify(x) : x)}</dd>`).join("") : ""}</dl>
    ${(p.warnings || []).map((w) => `<div class="callout small">${esc(w)}</div>`).join("")}
    ${p.warning ? `<div class="callout bad small">${esc(p.warning)}</div>` : ""}
    ${p.data_loss ? `<div class="callout bad small"><b>데이터 손실 가능성</b><br>${esc(p.data_loss.warning || "")}<br>마지막 관측 Primary GTID <span class="mono">${esc(p.data_loss.last_observed_primary_pos || "-")}</span>${p.data_loss.last_observed_at ? ` (${fmtTs(p.data_loss.last_observed_at)})` : ""}, 후보가 받은 GTID <span class="mono">${esc(p.candidate?.received || "-")}</span> — 알려진 누락 ${esc(p.data_loss.known_missing_transactions ?? "?")}건. ${esc(p.data_loss.note || "")}</div>` : ""}
    ${(p.notes || []).map((w) => `<div class="callout info small">${escLines(w)}</div>`).join("")}
    ${p.access_layer ? `<div class="callout bad small"><b>접속 계층 영향</b><br>${esc(p.access_layer)}</div>` : ""}
    ${p.safety ? `<div class="callout good small">${esc(p.safety)}</div>` : ""}
    <dl class="plan-meta">${PLAN_TEXT.filter(([k]) => p[k] != null && typeof p[k] !== "object").map(([k, l]) => `<dt>${l}</dt><dd>${esc(p[k])}</dd>`).join("")}</dl>
    ${PLAN_OBJ.filter(([k]) => p[k] && typeof p[k] === "object").map(([k, l]) => `<h3 class="mt">${l}</h3>${kv(p[k])}`).join("")}
    ${(p.changes || []).length ? `<h3 class="mt">원격 변경 ${p.changes.length}건</h3><div class="tablewrap"><table><tbody>${p.changes.map((c) => `<tr><td class="sub">${esc(c.kind)}</td><td>${c.path ? `<span class="mono">${esc(c.path)}</span><br>` : ""}${c.detail ? `<span class="small">${esc(c.detail)}</span>` : ""}${c.content ? `<pre class="box">${esc(c.content)}</pre>` : ""}</td></tr>`).join("")}</tbody></table></div>` : '<p class="small muted">원격 변경 없음 (읽기 전용)</p>'}
    ${(p.reads || []).length ? `<p class="small muted mt">읽는 항목: ${esc(p.reads.join(", "))}</p>` : ""}`;
}

/* ======================================================================
   SQL console
   ====================================================================== */
async function viewSQL(v) {
  const clusters = await api("/clusters");
  // Writes only on the write source: replicas would accept them (admin account bypasses read_only) and create errant GTIDs.
  const svcs = clusters.flatMap((c) => c.services.map((s) => {
    const repl = c.topology === "replication", prim = repl && c.desired?.primary_service_id === s.id;
    const role = repl ? (prim ? "Primary" : (s.desired?.role === "fenced" ? "격리됨" : "Replica")) : c.topology === "galera" ? "Galera 구성원 — 쓰기는 Primary Component의 Synced 노드만" : "";
    const why = s.mode !== "managed" ? "관찰 전용 서비스에는 쓰기 모드를 쓸 수 없습니다"
      : repl && !prim ? `${role} 노드에는 쓰기를 실행하지 않습니다 — 쓰기는 Primary에서만 (Replica 직접 쓰기는 errant GTID를 만들어 승격·재지정을 깨뜨립니다)` : "";
    return { ...s, cluster: c.name, role, why };
  }));
  v.innerHTML = `${page("SQL 콘솔", "한 번에 한 문장을 실행합니다. 읽기 모드는 READ ONLY 트랜잭션에서 SELECT, SHOW, DESCRIBE, EXPLAIN만 허용합니다. 모든 실행은 감사 로그에 남습니다. 문장의 모양과 대상만 남고 값은 가립니다.")}
    <section class="panel"><div class="sqlbar">
      <select id="svc" aria-label="대상 서비스">${svcs.map((s) => `<option value="${s.id}" data-why="${esc(s.why)}">${esc(s.cluster)} / ${esc(s.host_name)}:${s.port} (${s.role ? `${s.role}, ` : ""}${s.mode === "managed" ? "관리" : "관찰 전용"})</option>`).join("")}</select>
      <div class="seg" role="group" aria-label="실행 모드"><button id="mode-r" class="on" aria-pressed="true">읽기</button><button id="mode-w" aria-pressed="false" ${canChange() ? "" : "disabled"}>쓰기</button></div>
      <input type="checkbox" id="write" class="hidden" aria-hidden="true" tabindex="-1">
      <span class="small muted" id="modehint">읽기 전용 — 데이터를 바꾸지 않습니다.</span></div>
      <textarea id="sql" class="editor" rows="7" spellcheck="false" aria-label="SQL">SELECT VERSION(), @@hostname, @@server_id, @@gtid_binlog_pos, NOW(6)</textarea>
      <div class="actions"><button class="primary" id="run" ${svcs.length ? "" : "disabled"}>실행</button><span class="small faint">Ctrl+Enter로도 실행합니다.</span></div>
      ${svcs.length ? "" : '<p class="muted">등록된 DB 서비스가 없습니다.</p>'}</section>
    <div id="res" class="section"></div>`;
  const setMode = (w) => {
    const why = $("#svc", v).selectedOptions[0]?.dataset.why;
    if (w && why) { toast(why, true); w = false; }
    $("#mode-w", v).disabled = !canChange() || !!why; $("#mode-w", v).title = why || "";
    $("#write", v).checked = w;
    $("#mode-r", v).classList.toggle("on", !w); $("#mode-w", v).classList.toggle("on", w); $("#mode-w", v).classList.toggle("danger-on", w);
    $("#mode-r", v).setAttribute("aria-pressed", !w); $("#mode-w", v).setAttribute("aria-pressed", w);
    $("#sql", v).classList.toggle("write", w);
    $("#modehint", v).textContent = w ? "쓰기 모드 — 실행하면 데이터나 스키마가 바뀔 수 있습니다. 60초, 결과 100,000행이나 64MiB를 넘으면 문장을 취소합니다." : why ? `읽기 전용 — ${why}` : "읽기 전용 — 데이터를 바꾸지 않습니다.";
  };
  setMode(false);
  $("#mode-r", v).addEventListener("click", () => setMode(false));
  $("#mode-w", v).addEventListener("click", () => setMode(true));
  $("#svc", v).addEventListener("change", () => setMode(false));
  const run = async () => {
    if ($("#run", v).disabled) return;      /* Ctrl+Enter while one is on its way */
    const write = $("#write", v).checked, sql = $("#sql", v).value, service_id = +$("#svc", v).value, name = $("#svc", v).selectedOptions[0].textContent, head = sql.trim();
    if (write && !confirm(`${name}\n\n${head.slice(0, 80)}${head.length > 80 ? "…" : ""}\n\n쓰기 모드로 실행합니다. 데이터나 스키마가 바뀔 수 있습니다. 계속할까요?`)) return;
    $("#run", v).disabled = true; $("#res", v).innerHTML = '<p class="muted">실행 중…</p>';
    const gone = (what) => { if (write && !v.isConnected) toast(`${name}의 쓰기: ${what}`, true); };      /* the console was left meanwhile */
    const send = (more) => api("/sql", { method: "POST", body: { service_id, sql, write, ...more } });
    /* the Controller asks before it runs a write that it may not be able to stop; without a yes nothing has been run */
    const ask = (e) => { if (!write || !e.detail?.no_cancel || !v.isConnected || !confirm(`${name}\n\n아직 실행하지 않았습니다.\n\n${e.message}.\n\n그런 문장이면 여기서 그만두고, 노드에서 직접 실행하거나 이 계정에 CONNECTION ADMIN 권한을 준 뒤 다시 실행하세요.\n\n취소하지 못할 수 있어도 실행할까요?`)) throw e; return send({ no_cancel_ok: true }); };
    try { const r = await send().catch(ask);
      gone("끝났습니다");
      $("#res", v).innerHTML = `<section class="panel flush"><div class="resmeta"><span>${esc(r.host)}</span><span>실행 계정 <span class="mono">${esc(r.executed_as)}</span></span><span class="num">${r.duration_ms}ms</span><span>${r.columns.length ? `${r.rows.length}행${r.truncated ? " (뒤에 더 있음)" : ""}` : `영향 받은 행 ${r.rowcount}`}</span></div>
        ${r.columns.length ? `<div class="resgrid"><table><thead><tr>${r.columns.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>${r.rows.map((row) => `<tr>${row.map((x) => x === null ? '<td class="null">NULL</td>' : `<td>${esc(x)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>` : ""}</section>`;
    } catch (e) {
      /* only the Controller's own refusals say that nothing was applied: an error of the server, a lost connection, a timeout or a 5xx does not */
      const sent = write && e.detail?.sent, cancelled = sent && e.detail?.cancelled, refused = !sent && [400, 401, 403, 404, 409, 422, 429].includes(e.status);
      gone(cancelled ? "한도를 넘어 취소했습니다. 일부가 남아 있을 수 있습니다" : sent ? `오류로 끝났습니다. ${e.message.split(":")[0]}` : refused ? `실행하지 않았습니다. ${e.message}` : "결과를 모릅니다. 적용됐을 수 있습니다");
      $("#res", v).innerHTML = cancelled ? `<div class="callout bad"><b>한도를 넘어 취소했습니다</b><p>${esc(e.message)}. InnoDB 테이블에서 INSERT, UPDATE, DELETE가 바꾼 행은 되돌려졌습니다.</p><p>Aria와 MyISAM 테이블은 취소 전까지 바꾼 행이 남고, CALL은 취소 전에 끝난 문장의 변경이 남습니다. CREATE OR REPLACE TABLE은 원래 테이블이 없어졌을 수 있습니다. 그런 경우에는 ${esc(name)}의 데이터와 Replica의 복제 상태를 확인한 뒤 다시 실행하세요. 오래 걸리는 문장은 노드에서 직접 실행하고, 많은 행을 조회하려면 읽기 모드를 쓰세요.</p></div>`
        : sent ? `<div class="callout bad"><b>오류로 끝났습니다</b><p>대상이 여럿인 문장(예: DROP TABLE a, b), CALL, 트랜잭션이 없는 테이블의 문장은 오류가 나기 전까지 바꾼 것이 남아 있을 수 있습니다. ${esc(name)}에서 확인한 뒤 다시 실행하세요.</p><pre>${esc(e.message)}</pre></div>`
        : e.detail?.unverified ? `<div class="callout bad"><b>확인되지 않은 서버라 보내지 않았습니다</b><p>${esc(e.message).replace(" 할 일: ", "</p><p><b>할 일</b> ")}.</p><p><a href="#/hosts/${+e.detail.unverified}">이 서버의 화면에서 'DB 접속 인증서' 보기</a></p></div>`
        : !write ? `<div class="callout bad"><b>결과를 받지 못했습니다</b><pre>${esc(e.message)}</pre></div>`
        : e.detail?.no_cancel ? `<div class="callout"><b>실행하지 않았습니다</b><p>${esc(name)}에서 취소하지 못할 수 있는 문장이라 보내지 않았습니다. 데이터는 그대로입니다.</p></div>`
        : refused ? `<div class="callout bad"><b>실행하지 않았습니다</b><pre>${esc(e.message)}</pre></div>`
        : `<div class="callout bad"><b>결과를 모릅니다. 적용됐을 수 있습니다</b><p>문장이 서버에서 아직 실행 중일 수도 있습니다. 먼저 노드에서 <span class="mono">SHOW PROCESSLIST</span>로 끝났는지 보고, ${esc(name)}에서 데이터를 확인한 뒤 다시 실행하세요. 감사 로그(관리자)에 이 문장이 오류 없이 남아 있으면 적용된 것입니다. 기록이 없거나 '모름'이면 데이터로만 알 수 있습니다.</p><pre>${esc(e.message)}</pre></div>`; }
    finally { $("#run", v).disabled = false; }
  };
  $("#run", v).addEventListener("click", run);
  $("#sql", v).addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); run(); } });
}

/* ---- Password change (masked inputs; never window.prompt, which shows text in clear) ---- */
async function viewPassword(v) {
  v.innerHTML = `${page("비밀번호 변경", `${esc(ME.username)} 계정. 변경하면 이 계정의 모든 세션이 끝나 다시 로그인해야 합니다.`)}
    <form class="panel narrow" id="pwf"><label>현재 비밀번호</label><input name="cur" type="password" required autocomplete="current-password">
      <label>새 비밀번호 (10자 이상)</label><input name="nw" type="password" required minlength="10" autocomplete="new-password">
      <label>새 비밀번호 확인</label><input name="nw2" type="password" required minlength="10" autocomplete="new-password">
      <div class="actions"><button class="primary">비밀번호 변경</button></div></form>`;
  $("#pwf", v).addEventListener("submit", async (ev) => {
    ev.preventDefault(); const f = new FormData(ev.target);
    if (f.get("nw") !== f.get("nw2")) return toast("새 비밀번호가 일치하지 않습니다", true);
    try { await api("/me/password", { method: "POST", body: { current_password: f.get("cur"), new_password: f.get("nw") } });
      ev.target.reset(); toast("변경됨 — 다시 로그인하세요"); showLogin(); } catch (e) { fail(e); }
  });
}

/* ---- Audit ---- */
async function viewAudit(v) {
  if (ME.role !== "admin") { v.innerHTML = `${page("감사 로그", "")}<div class="callout">관리자만 볼 수 있습니다.</div>`; return; }
  const rows = await api("/audit");
  v.innerHTML = `${page("감사 로그", "추가만 가능하며 수정과 삭제는 DB 트리거로 막혀 있습니다. SQL 콘솔의 문장은 모양과 대상만 남고 값은 가립니다. 로그인 실패는 계정이 있는 이름만 남깁니다. 옛 버전의 기록에는 값이 남아 있을 수 있습니다(설치 문서 4절).", `<input id="q" type="search" placeholder="사용자, 동작, 대상, 내용 검색" aria-label="감사 로그 검색">`)}
    <section class="panel flush"><div class="tablewrap"><table><thead><tr><th>시각</th><th>사용자</th><th>동작</th><th>대상</th><th>내용</th></tr></thead><tbody id="arows"></tbody></table></div></section>`;
  const draw = (q) => {
    const f = rows.filter((r) => !q || [r.actor, r.action, r.target, r.detail].join(" ").toLowerCase().includes(q));
    $("#arows", v).innerHTML = f.map((r) => `<tr><td class="small num">${fmtTs(r.ts)}</td><td>${esc(r.actor)}</td><td class="mono small">${esc(r.action)}</td><td>${esc(r.target || "")}</td><td class="small mono">${esc(r.detail || "")}</td></tr>`).join("") || `<tr><td colspan="5">${empty("일치하는 기록이 없습니다")}</td></tr>`;
  };
  draw("");
  $("#q", v).addEventListener("input", (e) => draw(e.target.value.trim().toLowerCase()));
}

/* ---- Product page: who we are in one band, then Security & Trust (the public verification record, same file as /trust and
   docs/SECURITY_AND_TRUST.md), then the Explore → Operate flow and the three capabilities, each linking to the real screens. ---- */
async function viewAbout(v) {
  const FLOW = [["Explore", "탐색", "#/explore"], ["Learn", "학습", "#/academy"], ["Compare", "비교", "#/compare"], ["Design", "설계", "#/design"],
    ["Deploy", "구축", "#/deploy"], ["Verify", "검증", "#/topology"], ["Operate", "운영", "#/overview"]];
  const PILLARS = [
    ["DB 아키텍처 학습·설계", "시뮬레이션", "실제 서버를 바꾸지 않습니다", [["#/explore", "아키텍처 탐색 (11개 구성)"], ["#/compare", "공통 기준 비교"], ["#/design", "요구사항 기반 설계 검토"], ["#/academy", "학습 과제·용어"]]],
    ["DB 중앙통제·오케스트레이션", "실제 서버", "계획 → 승인 → 작업 실행 → 검증", [["#/inventory", "서버 등록·Preflight"], ["#/deploy", "Standalone 구축"], ["#/topology", "복제·Galera 클러스터"], ["#/proxy", "ProxySQL 접속 계층"]]],
    ["장애 대응·복구·운영 검증", "실제 서버", "실측 결과가 작업 기록으로 남습니다", [["#/topology", "Switchover·Failover·재합류·Galera 복구"], ["#/proxy", "라우팅 점검·트래픽 시험"], ["#/backup", "백업·복원 검증·예약 정책"], ["#/events", "운영 이벤트 타임라인"]]],
  ];
  const step = ([en, ko, h], i) => `<li><a href="${h}"><span class="mf-n num">${i + 1}</span><b>${en}</b><span>${ko}</span></a></li>`;
  v.innerHTML = `${page("제품 소개", "")}
    <section class="about-band">
      <span class="m-ava lg" aria-hidden="true"><img src="${MAESTRO_CAT}" alt="" width="176" height="176" decoding="async"></span>
      <div class="about-band-t"><h2>HackNyang DBOC Maestro <small>마에스트로</small></h2>
        <p>MariaDB 구성을 배우고 설계한 뒤, 같은 화면에서 실제 서버에 구축하고 운영하는 자체 호스팅 Controller입니다.</p></div>
      <a class="about-band-link" href="/trust" target="_blank" rel="noopener">로그인 전 공개 요약 열기</a>
    </section>
    <div id="trustbox" class="section"><div class="panel"><p class="muted">보안 검증 기록을 불러오는 중입니다…</p></div></div>
    <section class="panel section about-flow" aria-labelledby="flow-h"><div class="section-head"><h2 id="flow-h">학습에서 운영까지</h2><span class="small muted">단계를 누르면 해당 화면으로 이동합니다</span></div>
      <div class="mf-groups">
        <div class="mf-group sim"><p class="mf-cap"><b>학습·설계</b> 시뮬레이션 · 실제 서버를 바꾸지 않음</p><ol class="maestro-flow">${FLOW.slice(0, 4).map(step).join("")}</ol></div>
        <div class="mf-group real"><p class="mf-cap"><b>구축·운영</b> 실제 서버 · 승인 후 실행</p><ol class="maestro-flow" start="5">${FLOW.slice(4).map((f, i) => step(f, i + 4)).join("")}</ol></div>
      </div></section>
    <div class="maestro-pillars section">${PILLARS.map(([t, kind, note, links], i) => `<section class="panel pillar ${kind === "시뮬레이션" ? "sim" : "real"}">
      <div class="pillar-head"><span class="pillar-n num" aria-hidden="true">${["①", "②", "③"][i]}</span><h2>${esc(t)}</h2></div>
      <p class="pillar-kind"><span class="pillar-tag">${esc(kind)}</span> ${esc(note)}</p>
      <ul class="plain maestro-links">${links.map(([h, l]) => `<li><a href="${h}">${esc(l)}</a></li>`).join("")}</ul></section>`).join("")}</div>
    <p class="small muted section">구축을 지원하는 구성은 <a href="#/explore">아키텍처 탐색</a>의 지원 등급에, 아직 구현하지 않은 기능은 저장소의 로드맵(docs/ROADMAP.md)에 정리했습니다.</p>`;
  const box = $("#trustbox", v);
  try {
    const T = await import("/static/trust.js");
    const d = await T.loadTrust();
    if (!v.isConnected) return;
    box.innerHTML = T.renderTrust(d, esc);
    T.bindTrust(box);
  } catch (e) {
    if (!v.isConnected) return;
    box.innerHTML = `<div class="callout bad"><b>보안 검증 기록을 표시하지 못했습니다.</b> ${esc(e.message || String(e))}</div>`;
  }
}

boot().catch(fail);
