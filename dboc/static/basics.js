/* HackNyang DBOC — "DB 기초": the course for people who have never seen a database. Loaded on first use, like explorer.js.
   It only shows files: the lessons (basics/units), what every SQL statement gave when scripts/basics_sql.py ran it (basics/results) and the practice files.
   It never calls the API, reads nothing of the registered servers and runs no SQL. The separate assessment labels synthetic exercises. */

import { dashboard, current, status, connect } from "./basics/course.js";

const BASE = "/static/basics/";
let X = null, INDEX = null;
const e = (v) => X.esc(v);
/* the text of a lesson: everything is escaped first, then **bold** and `code` */
const fmt = (s) => e(s).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
const paras = (a) => (a || []).map((p) => `<p>${fmt(p)}</p>`).join("");

// Bound decoded, immutable lesson files to three recent unit pairs. Share
// in-flight work during rapid navigation, but never cache a failed request.
const recent = new Map();
function load(path) {
  const hit=recent.get(path);
  if(hit) recent.delete(path);
  const pending=hit || readStatic(path).catch(error=>{
    if(recent.get(path)===pending) recent.delete(path);
    throw error;
  });
  recent.set(path,pending);
  if(recent.size>6) recent.delete(recent.keys().next().value);
  return pending;
}
async function readStatic(path) {
  const r = await fetch(BASE + path, { credentials: "omit" });
  if (!r.ok) throw new Error(`학습 자료를 받지 못했습니다. 새로고침하세요. (${path}, HTTP ${r.status})`);
  return r.json();
}
/* the stylesheet of these pages comes with them, not with the console */
let STYLE = null;
function style() {
  STYLE = STYLE || new Promise((ok, no) => {
    const l = Object.assign(document.createElement("link"), { rel: "stylesheet", href: "/static/basics.css", onload: ok });
    l.onerror = () => { STYLE = null; l.remove(); no(new Error("학습 화면의 모양을 받지 못했습니다. 새로고침하세요. (basics.css)")); };
    document.head.append(l);
  });
  return STYLE;
}

export async function viewBasics(v, arg, helpers) {
  X = helpers;
  const [index] = await Promise.all([INDEX || load("index.json"), style()]);
  if (!v.isConnected) return;
  INDEX = index;
  const [id, at] = (arg || "").split(":");
  if (!id) return viewContents(v);
  if (id === "lab") return viewLab(v);
  if (id === "final") {
    const [academy, company, lesson] = await Promise.all([load("results/T06.json"), load("results/T05.json"), import("./basics/lesson.js")]);
    if (!v.isConnected) return;
    v.innerHTML = `${X.page("종합 프로젝트", "교육기관 수강표를 정리하고 회사 주문 보고서와 사고 대응안을 발표하세요.", '<a class="btn ghost" href="#/basics">목차</a>')}<section class="panel m-course"></section>`;
    mount(v, id, lesson, null, { ...academy, examples: { ...academy.examples, ...company.examples } });
    return;
  }
  const part = INDEX.parts.find((p) => p.units.some((u) => u.id === id)), unit = part && part.units.find((u) => u.id === id);
  if (!unit || !unit.ready) {
    v.innerHTML = `${X.page("DB 기초", "")}<div class="empty"><b>${unit ? `${e(part.no)} ${e(unit.no)} ${e(unit.title)}: 준비 중입니다` : "없는 단원입니다"}</b><p><a href="#/basics">목차로</a></p></div>`;
    return;
  }
  const [doc, lesson, res] = await Promise.all([load(`units/${id}.json`), import("./basics/lesson.js"),
    unit.modelOnly ? null : load(`results/${id}.json`)]);
  if (!!doc.db !== !!res) throw Error("단원과 실측 파일 구성이 맞지 않습니다.");
  if (!v.isConnected) return;
  viewUnit(v, part, unit, doc, res, at);
  mount(v, id, lesson, doc, res);
}

function mount(v, id, lesson, doc, res) {
  const root = v.querySelector(".m-course");
  root.insertAdjacentHTML("beforebegin", '<div class="m-tools m-entry"><button type="button" data-scene>한 장면 실습 · '+(id==="S10" || id==="final"?"주문 완료 뒤 조회가 비었다":"예상과 근거 비교")+'</button><span role="alert"></span></div>');
  const open=v.querySelector("[data-scene]");
  open.onclick=async()=>{
    const mode=current();
    open.disabled=true;
    open.nextElementSibling.textContent="";
    try {
      const [scene,data]=await Promise.all([import("./basics/scenes.js"),load("order.json")]);
      if(v.isConnected && current()===mode) scene.openScene(v,id,data,mode.teaching);
    } catch { open.nextElementSibling.textContent="장면을 열지 못했습니다. 자료와 버전을 확인하세요."; }
    finally { open.disabled=false; }
  };
  const draw = ({ figure, st, key }) => {
    if (figure) return figure.boxes ? netSVG(figure) : gridHTML(figure);
    const output = st.waited ? "<p>잠금 대기 → A 확정 후 변경 완료</p>" : didHTML(st) + outHTML(st);
    const sql = ["S07-04","S07-05"].includes(key) ? res.examples[key].map(x=>x.sql).join("\n") : st.sql;
    return `<pre tabindex="0">${e(sql)}</pre>${output}`;
  };
  const back = v.querySelector("[data-practice]");
  if (back) back.onclick = () => {
    root.querySelector("h2").focus();
    root.scrollIntoView({block:"start"});
  };
  const attach = () => {
    const changed = lesson.learn(root, id, doc, res, draw, e, fmt);
    connect(v, () => {
      v.querySelectorAll(".b-ans").forEach(a=>a.open=false);
      attach();
    }, id, changed);
  };
  attach();
}

/* ---------- contents ---------- */
const ready = () => INDEX.parts.flatMap((p) => p.units).filter((u) => u.ready);
const named = (u) => `${u.id[0] === "T" ? "이론" : "SQL"} ${u.no} ${u.title}`;
function viewContents(v) {
  const item = (u) => {
    const body = `<span class="b-no">${e(u.no)}</span><span class="b-t"><b>${e(u.title)}</b><span>${e(u.line)}</span></span><span class="small muted">${status(current().records[u.id])}</span>`;
    return u.ready ? `<li><a href="#/basics/${u.id}">${body}<span class="b-go" aria-hidden="true">→</span></a></li>` : `<li class="wait"><div>${body}<span class="tag">준비 중</span></div></li>`;
  };
  const first = ready()[0], o = INDEX.ops;
  v.innerHTML = `${X.page("DB 기초", "\"데이터베이스가 뭔가\"에서 시작해 \"이 DB가 죽으면 어떻게 하나\"까지 갑니다. 리눅스, 클라우드, 보안을 배우는 사람을 위한 과정입니다.", `<a class="btn ghost" href="#/basics/lab">실습 준비</a>`)}
    <div data-dashboard>${dashboard(ready(),e)}</div>
    <div class="cols even b-parts">${INDEX.parts.map((p) => `<section class="panel flush"><div class="section-head x-pad"><h2><span class="b-part">${e(p.no)}</span> ${e(p.title)}</h2></div>
      <p class="muted small b-line">${e(p.line)}</p><ol class="b-units">${p.units.map(item).join("")}</ol></section>`).join("")}</div>
    <section class="panel b-ops"><div class="section-head"><h2><span class="b-part">${e(o.no)}</span> ${e(o.title)}</h2></div><p class="muted small">${e(o.line)}</p>
      <ol class="b-path">${o.steps.map((s) => `<li><a href="${e(s.href)}"><b>${e(s.title)}</b><span>${e(s.line)}</span><span class="b-from"><b>앞에서 배운 것</b> ${e(s.from)}</span><span class="b-to">→ ${e(s.to)}</span></a></li>`).join("")}</ol></section>
    ${nextBox({ href: `#/basics/${first.id}`, title: named(first), line: "처음이면 여기서 시작합니다." })}`;
  connect(v, () => viewContents(v));
}
const nextBox = (n) => `<nav class="b-next" aria-label="다음 할 일"><span>다음 할 일</span><a class="btn primary" href="${e(n.href)}">${e(n.title)} →</a>${n.also ? `<a class="btn" href="${e(n.also.href)}">${e(n.also.title)} →</a>` : ""}<span class="muted">${e(n.line)}</span></nav>`;

/* ---------- practice files ---------- */
function viewLab(v) {
  const L = INDEX.lab, first = ready()[0];
  const code = (c) => `<div class="b-code"><button type="button" class="small-btn b-copy">복사</button><pre tabindex="0">${e(c)}</pre></div>`;
  v.innerHTML = `${X.page("실습 준비", "SQL은 이 화면이 아니라 직접 띄운 연습용 MariaDB에서 칩니다.", `<a class="btn ghost" href="#/basics">목차</a>`)}
    <div class="callout bad"><b>일하는 서버(운영 DB)에서 하지 마세요.</b> 지워도 되는 연습용 MariaDB를 따로 띄워서 하세요. 이 과정의 SQL에는 자료를 고치고 지우는 문장이 있습니다.</div>
    <section class="panel"><h2>연습용 MariaDB 띄우기</h2><ol class="b-steps">${L.steps.map((s) => `<li><b>${e(s.title)}</b><p>${fmt(s.text)}</p>${code(s.code)}</li>`).join("")}</ol>
      <p class="muted small">${fmt(L.ran)} ${fmt(L.names)} 받는 파일은 MariaDB ${e(INDEX.server)}에서 돌려 확인했습니다.</p></section>
    <section class="panel flush"><div class="section-head x-pad"><h2>받는 파일</h2></div><div class="tablewrap"><table class="x-tbl b-files"><thead><tr><th>파일</th><th>하는 일</th><th>멈추는 때와 주의</th></tr></thead><tbody>
      ${L.files.map((f) => `<tr><td class="nowrap"><a class="btn small-btn" href="${BASE}sql/${e(f.name)}" download="${e(f.name)}">받기</a> <code>${e(f.name)}</code></td>
        <td>${f.erases ? `<span class="st bad"><i aria-hidden="true">!</i>지웁니다</span> ` : ""}${fmt(f.does)}</td><td>${fmt(f.stops)}</td></tr>`).join("")}</tbody></table></div></section>
    <section class="panel"><h2>처음부터 다시 하기</h2><p>${fmt(L.again.text)}</p>${code(L.again.code)}<p class="muted small">교육기관 자료는 <code>academy-reset.sql</code>과 <code>academy.sql</code>로 똑같이 합니다.</p></section>
    <section class="panel"><h2>끝난 뒤 치우기</h2><p>${fmt(L.undo.text)}</p>${code(L.undo.code)}</section>
    <div class="b-more">${refsHTML(L)}</div>${nextBox({ href: `#/basics/${first.id}`, title: named(first), line: "자료가 준비되었으면 단원으로 갑니다." })}`;
  bindCopy(v);
}

/* ---------- one unit ---------- */
let RES = null, DOC = null;
function viewUnit(v, part, unit, doc, res, at) {
  RES = res; DOC = doc;
  const kind = part.id === "T" ? "이론" : "SQL", all = ready(), before = all[all.indexOf(unit) - 1];
  v.innerHTML = `${X.page(`<span class="b-part">${kind} ${e(unit.no)}</span> ${e(unit.title)}`, `<b>마치면</b> ${fmt(doc.goal)}`, `${before ? `<a class="btn ghost" href="#/basics/${before.id}" title="${e(named(before))}">← 이전 단원</a>` : ""}<a class="btn ghost" href="#/basics">목차</a><a class="btn ghost" href="#/basics/lab">실습 준비</a>`)}
    ${res ? `<p class="b-ran" role="note"><b>미리 돌린 결과</b><span>이 화면의 SQL 결과와 오류는 ${e(res.made)}에 ${e(res.server)} 기본 설정에서 돌려 저장한 것입니다. 지금 실행한 것이 아니고, 등록된 서버와도 관계없습니다.</span><span><b>따라 칠 때</b> ${Object.keys(res.use).length > 1 ? "예제 위에 적힌 데이터베이스를 먼저 고릅니다." : `<code>USE ${e(Object.keys(res.use)[0])};</code> 뒤에 칩니다.`} 예제는 저마다 <b>처음 자료에서</b> 돌렸습니다. 앞에서 자료나 표를 바꿨으면 먼저 <a href="#/basics/lab">처음부터 다시 하기</a>로 돌립니다.</span><span class="b-hint">화면보다 넓은 표와 그림은 옆으로 밀어서 봅니다.</span></p>` : ""}
    <section class="panel m-course"></section>
    <div class="b-unit">${doc.blocks.map((b, i) => `<div class="b-block${b.half ? " half" : ""}" data-block="${i}"${b.page ? ` data-page="${e(b.page)}"` : ""}>${BLOCK[b.type](b)}</div>${doc.pages && !i ? `<div class="b-pages">${seg("이 단원의 두 부분", doc.pages, 0)}</div>` : ""}`).join("")}</div>${doc.pages ? `<nav class="b-next" aria-label="다음 할 일" data-part><span>다음 할 일</span><button type="button" class="btn primary">${e(doc.pages[1].label)} →</button><span class="muted">이 단원의 나머지 반입니다.</span></nav>` : ""}
    <div class="m-tools m-return"><button type="button" data-practice>↑ 이 단원 실습과 평가로</button>
    ${unit.id==="S10" ? '<a class="btn primary" href="#/basics/final">종합 프로젝트 →</a>' : ""}</div>${nextBox(doc.next)}`;
  doc.blocks.forEach((b, i) => { const el = v.querySelector(`[data-block="${i}"]`); if (LIVE[b.type]) LIVE[b.type](el, b, at); });
  if (doc.pages) {       // a long unit in two parts: one is shown at a time. An address that names a step opens the part the step is in
    const holds = (b) => b.page && [b.steps, b.kinds].some((l) => l?.some((x) => x.id === at));
    const show = (id) => {
      v.querySelectorAll("[data-page]").forEach((el) => { el.hidden = el.dataset.page !== id; });
      v.querySelectorAll(".b-pages button").forEach((b, k) => { const on = doc.pages[k].id === id; b.classList.toggle("on", on); b.setAttribute("aria-pressed", on); });
      const last = id === doc.pages[1].id; v.querySelector("[data-part]").hidden = last; v.querySelector(".b-next:not([data-part])").hidden = !last;
    };
    v.querySelector("[data-part] button").addEventListener("click", () => { show(doc.pages[1].id); const b = v.querySelector(".b-pages .on"); b.focus(); b.scrollIntoView({ block: "start" }); });
    v.querySelector(".b-pages").addEventListener("click", (ev) => { const b = ev.target.closest("button"); if (b) show(doc.pages[+b.dataset.i].id); });
    show(doc.pages.find((p) => p.id === at)?.id || doc.blocks.find(holds)?.page || doc.pages[0].id);
  }
  bindCopy(v);
}

/* ---------- SQL and what it gave ---------- */
const cell = (x) => (x === null ? `<span class="b-null">NULL</span>` : x === "" ? '<span class="b-null">빈 문자열</span>' : x.includes("\n") ? `<pre class="b-cell">${e(x)}</pre>` : e(x));
const label = (c) => INDEX.labels[c];
function rowsHTML(st, o = {}) {
  const vary = new Set(st.vary || []);
  const limit=100;
  if (!st.rows.length) return `<p class="b-out"><b>결과 0줄</b> <span class="muted">남은 줄이 없습니다.</span></p>`;
  return `<div class="tablewrap b-res${st.rows.length > 12 ? " tall" : ""}" tabindex="0" role="group" aria-label="결과 표"><table class="x-tbl"><thead><tr>${st.columns.map((c) => `<th scope="col">${e(c)}${vary.has(c) ? `<span class="b-lab">달라질 수 있음</span>` : o.labels && label(c) ? `<span class="b-lab">${e(label(c))}</span>` : ""}</th>`).join("")}</tr></thead>
    <tbody>${st.rows.slice(0,limit).map((r) => `<tr${r.includes(null) ? ` class="hasnull"` : ""}>${r.map((x) => `<td>${cell(x)}</td>`).join("")}</tr>`).join("")}</tbody></table></div><p class="b-n">결과 ${st.rows.length}줄${st.rows.length>limit?" · 앞 100줄만 표시 · 나머지 생략":""}${st.loose ? ". <b>순서는 달라질 수 있음</b>" : ""}</p>`;
}
/* how long it took, each time it was run again: never one number alone */
const timeHTML = (st) => { if (!st.ms) return ""; const mid = [...st.ms].sort((a, b) => a - b)[st.ms.length >> 1];
  return `<p class="b-time"><b>${st.ms.length}번 잰 시간: 가운데 값 ${e(mid)} ms</b> <span class="muted">(${st.ms.map(e).join(", ")}) 달라질 수 있음</span></p>`; };
/* EXPLAIN has ten columns. The three to read first stand in one line, the whole answer under it */
function planHTML(st) {
  const of = (c) => st.rows[0][st.columns.indexOf(c)];
  return `<div class="b-plan">${["type", "key", "rows"].map((c) => `<div><span>${c}</span><b>${cell(of(c))}</b>${st.vary?.includes(c) ? `<span class="b-lab">달라질 수 있음</span>` : ""}</div>`).join("")}</div><details class="b-prep"><summary>EXPLAIN의 답 전체 보기</summary>${rowsHTML(st)}</details>`;
}
function outHTML(st, o) {
  if (st.error) return `<div class="b-err"><span class="st bad"><i aria-hidden="true">✕</i>오류 ${st.error.code}</span><code>${e(st.error.message)}</code></div>`;
  if (st.rows && /^EXPLAIN\b/.test(st.sql) && st.rows.length === 1) return planHTML(st);
  if (st.rows) return rowsHTML(st, o) + timeHTML(st);
  return "";
}
const codeHTML = (sql, inner, did = "") => `<div class="b-code${did ? " did" : ""}"><button type="button" class="small-btn b-copy">복사</button><pre tabindex="0">${inner ? innerMark(sql) : e(sql)}</pre>${did}</div>`;
/* a statement that gives no table says so in its own box: many of them stand under each other */
const didHTML = (st) => (st.rows || st.error ? "" : `<p class="b-did"><i aria-hidden="true">✓</i> ${"changed" in st ? `${st.changed}줄이 바뀌었습니다` : "실행되었습니다"}</p>`);
/* where the statement in brackets begins and ends */
export function innerOf(sql) {
  const from = sql.indexOf("(SELECT"); let deep = 0, to = from;
  if (from < 0) return null;
  do { if (sql[to] === "(") deep++; if (sql[to] === ")") deep--; to++; } while (deep && to < sql.length);
  return [from, to];
}
const innerMark = (sql) => { const at = innerOf(sql); return at ? `${e(sql.slice(0, at[0]))}<mark>${e(sql.slice(...at)).replaceAll("\n", "</mark>\n<mark>")}</mark>${e(sql.slice(at[1]))}`.replace(/<mark>( +)/g, "$1<mark>") : e(sql); };
/* what each part of a statement does, one line each. Only the parts that stand in this statement are said */
const flat = (s) => s.replace(/\s+/g, " ").trim();
function readsHTML(list, sql) {
  const own = (list || []).filter(([code]) => flat(sql).includes(flat(code)));
  return own.length ? `<dl class="b-reads" aria-label="구절마다 하는 일">${own.map(([code, says]) => `<div><dt>${e(code)}</dt><dd>${fmt(says)}</dd></div>`).join("")}</dl>` : "";
}
/* one example: each statement with its own result right under it; `fold` hides the steps that only prepare */
/* a unit that uses both databases says above each example which one it is */
const dbHTML = (id) => (Object.keys(RES.use).length > 1 ? `<p class="b-by"><code>USE ${e(Object.keys(RES.use).find((db) => RES.use[db].includes(id)))};</code> 뒤에</p>` : "");
/* `pick`: only these statements of the example, the rest stands somewhere else on the page */
function exHTML(id, fold = [], inner = false, pick = null) {
  const steps = RES.examples[id], all = DOC.reads?.[id] || [], said = new Set();       // a part that comes again is not said again
  const prep = (list) => (list.length ? `<details class="b-prep"><summary>먼저 ${list.some((x) => x.includes("TEMPORARY")) ? "임시 표를" : list.some((x) => x.includes("CREATE TABLE")) ? "표를" : list.some((x) => x.includes("CREATE USER")) ? "계정을" : "인덱스를"} 만드는 문장 보기</summary>${list.join("")}</details>` : "");
  const shown = steps.map((st, i) => {
    const code = st.sql ?? st.sh, reads = all.filter((x) => !said.has(x) && flat(code).includes(flat(x[0]))), says = readsHTML(reads, code); reads.forEach((x) => said.add(x));
    // who signs in is said once, when it changes; a shell command is not typed inside MariaDB
    const by = st.sh ? "셸에서 (MariaDB 밖)" : st.user && steps[i - 1]?.user !== st.user ? `${st.user}로 접속해서` : steps[i - 1]?.sh || (!st.user && steps[i - 1]?.user) ? "MariaDB 안에서, 관리자로" : "";
    const box = codeHTML(code, inner, didHTML(st)), body = `${by ? `<p class="b-by">${e(by)}</p>` : ""}${says ? `<div class="b-said">${box}${says}</div>` : box}${outHTML(st)}`;
    return [fold.includes(i), body];
  }).filter((_, i) => !pick || pick.includes(i));
  return `<div class="b-ex" data-ex="${e(id)}">${dbHTML(id)}${prep(shown.filter((x) => x[0]).map((x) => x[1]))}${shown.filter((x) => !x[0]).map((x) => x[1]).join("")}</div>`;
}
/* one listener for every copy button, those drawn later too */
function bindCopy(v) {
  v.addEventListener("click", async (ev) => {
    const b = ev.target.closest(".b-copy"); if (!b) return;
    const text = b.parentElement.querySelector("pre").textContent;
    try { await navigator.clipboard.writeText(text); X.toast("복사했습니다"); }
    catch { getSelection().selectAllChildren(b.parentElement.querySelector("pre")); X.toast("복사하지 못해 글을 골라 두었습니다. Ctrl+C를 누르세요", true); }
  });
}

/* ---------- blocks ---------- */
const panel = (title, body, cls = "") => `<section class="panel ${cls}">${title ? `<h2>${fmt(title)}</h2>` : ""}${body}</section>`;
const fold = (title, body, open) => `<details class="fold"${open ? " open" : ""}><summary>${fmt(title)}</summary><div class="body">${body}</div></details>`;
const side = (s) => `<div class="b-side"><h3>${e(s.title)}</h3>${s.chain ? chainHTML(s.chain) + sqlFold(s.chain.tables.map((t) => t.ex)) : ""}${s.ex ? exHTML(s.ex, s.fold, false, s.pick) : ""}${s.says ? `<p>${fmt(s.says)}</p>` : ""}${paras(s.text)}</div>`;
const seg = (name, items, on) => `<div class="seg b-seg" role="group" aria-label="${e(name)}">${items.map((t, i) => `<button type="button" data-i="${i}" aria-pressed="${i === on}" class="${i === on ? "on" : ""}">${e(t.label)}</button>`).join("")}</div>`;
const answer = (body) => `<details class="b-ans"><summary>정답 보기</summary><div>${body}</div></details>`;

const BLOCK = {
  text: (b) => panel(b.title, `<div class="b-prose">${paras(b.body)}</div>${b.ex ? rowsHTML(RES.examples[b.ex][0], { labels: true }) : ""}`),
  tabs: (b) => panel(b.title, `${b.lead ? `<p>${fmt(b.lead)}</p>` : ""}<div data-live></div>${paras(b.after)}`),
  norm: (b) => panel(b.title, `<div class="b-rules"><h3>${e(b.rules.title)}</h3><ul>${b.rules.items.map(([r, w]) => `<li><b>${e(r)}</b><span class="muted">${e(w)}</span></li>`).join("")}</ul><p>${fmt(b.rules.note)}</p></div><div data-live></div>`),
  join: (b) => panel(b.title, `<p>${fmt(b.lead)}</p><div data-live></div>`),
  sift: (b) => panel(b.title, `<p>${fmt(b.lead)}</p><div data-live></div>`),
  order: (b) => panel(b.title, `<p>${fmt(b.lead)}</p><div data-live></div>${sqlFold([...new Set(b.stages.map((s) => s.ex))])}`),
  inner: (b) => panel(b.title, `<p>${fmt(b.lead)}</p><div data-live></div>`),
  fate: (b) => panel(b.title, `<p>${fmt(b.lead)}</p><div data-live></div>${paras(b.after)}`),
  tree: (b) => panel(b.title, `<p>${fmt(b.lead)}</p><div data-live></div>${paras(b.after)}`),
  duo: (b) => panel(b.title, `<p>${fmt(b.lead)}</p><div data-live></div>`),
  rejoin: (b) => panel(b.title, `${paras(b.body)}<div class="beside">${exHTML(b.ex)}</div>`),
  /* pieces of text, each with its own SQL if it has one, next to each other */
  cards: (b) => panel(b.title, `${b.lead ? `<p>${fmt(b.lead)}</p>` : ""}<div class="b-three${b.two ? " two" : ""}">${b.items.map((c) => `<div class="b-side">${c.title ? `<h3>${fmt(c.title)}</h3>` : ""}${c.text ? paras(c.text) : ""}${c.ex ? exHTML(c.ex, c.fold) : ""}${c.says ? `<p>${fmt(c.says)}</p>` : ""}${c.ex2 ? exHTML(c.ex2) : ""}${c.says2 ? `<p>${fmt(c.says2)}</p>` : ""}</div>`).join("")}</div>${paras(b.after)}`),
  grid: (b) => panel(b.title, `${b.lead ? `<p>${fmt(b.lead)}</p>` : ""}${gridHTML(b.grid)}${paras(b.after)}`),
  flow: (b) => panel(b.title, `${b.lead ? `<p>${fmt(b.lead)}</p>` : ""}<ol class="b-flow">${b.items.map((x) => `<li${x.dbms ? ` class="in"` : ""}><b>${e(x.name)}</b><span>${fmt(x.says)}</span></li>`).join("")}</ol>${paras(b.after)}`),
  eras: (b) => panel(b.title, `${b.lead ? `<p>${fmt(b.lead)}</p>` : ""}<ol class="b-eras">${b.items.map((x) => `<li><h3>${e(x.title)} <span class="muted small">${e(x.when)}</span></h3>${netSVG(x)}<p>${fmt(x.how)}</p><p><b>${e(x.but[0])}</b> ${fmt(x.but[1])}</p></li>`).join("")}</ol>`),
  /* one server, the databases in it, the tables in each */
  boxes: (b) => panel(b.title, `<div class="b-nest"><h3>${e(b.server)}</h3><div class="b-two">${b.dbs.map((d) => `<div class="b-nest"><h3>DB <code>${e(d.name)}</code></h3><p>${d.tables.map((t) => `<span class="tag">${e(t)}</span>`).join(" ")}</p></div>`).join("")}</div></div>${paras(b.after)}`),
  parts: (b) => panel(b.title, `<p>${fmt(b.lead)}</p><div data-live></div>${sqlFold(b.tables.map((t) => t.ex))}`),
  nest: (b) => panel(b.title, `<p>${fmt(b.lead)}</p><div class="b-two"><div>${b.layers.reduceRight((inner, x) => `<div class="b-nest"><h3>${e(x.name)} <span class="muted small">${e(x.en)}</span> <span class="tag">${e(x.rule)}</span></h3><p>${fmt(x.says)}</p><p>${x.sets.map((k) => `<code>${e(k)}</code>`).join(" ")}</p>${inner}</div>`, "")}</div><dl class="b-out-keys">${b.others.map((x) => `<div><dt>${e(x.name)} <span class="muted small">${e(x.en)}</span></dt><dd>${fmt(x.says)}</dd></div>`).join("")}</dl></div>`),
  erd: (b) => panel(b.title, `<p>${fmt(b.lead)}</p><div class="b-erdrow">${erdHTML(b.tables, { foot: true })}<div class="b-foot">${b.signs.map(([lo, hi, says]) => `<div>${footSVG(lo, hi)}<span>${e(says)}</span></div>`).join("")}</div></div>${paras(b.after)}${sqlFold(b.tables.map((t) => t.ex))}`),
  links: (b) => panel(b.title, `<p>${fmt(b.lead)}</p><div data-live></div>${paras(b.after)}${sqlFold(b.tables.map((t) => t.ex))}`),
  confuse: (b) => panel(b.title, `<div class="b-prose">${paras(b.body)}</div>${b.grid ? gridHTML(b.grid) : ""}`, "b-warn"),
  mistake: (b) => panel(b.title, `<div class="b-prose">${paras(b.body)}</div><div class="b-three${b.cells.length === 2 ? " two" : ""}">${b.cells.map((c) => `<div class="b-side">${exHTML(c.ex, c.fold)}<p>${fmt(c.says)}</p></div>`).join("")}</div>${paras(b.after)}`, "b-warn"),
  quiz: (b) => panel("확인 문제", `<ol class="b-qs">${b.items.map((q) => `<li>${q.interview ? `<span class="tag">면접에서 이렇게 물으면</span> ` : ""}<b>${fmt(q.q)}</b>${answer(paras(q.a))}</li>`).join("")}</ol>`),
  try: (b) => panel("해 보기", `<ol class="b-qs two">${b.items.map((q) => `<li><b>${fmt(q.q)}</b>${answer(`<p>${fmt(q.a)}</p>${exHTML(q.ex)}`)}</li>`).join("")}</ol>`),
  more: (b) => `<div class="b-more"><h2>${b.items.length ? "보충과 근거" : "근거"}</h2><div class="b-folds">${b.items.map((m) => fold(m.title, `<div class="b-prose">${paras(m.body)}</div>${m.grid ? gridHTML(m.grid) : ""}${m.ex ? exHTML(m.ex, m.fold) : ""}${`<div class="b-prose">${paras(m.after)}</div>`}${m.ex2 ? exHTML(m.ex2, m.fold2) : ""}`)).join("")}${refsHTML(b)}</div></div>`,
};
/* a table of words: on a phone each line becomes a small card, so nothing has to be pushed sideways */
const gridHTML = (g) => `<div class="tablewrap b-res" tabindex="0" role="group" aria-label="설명 표"><table class="x-tbl b-words"><thead><tr>${g.columns.map((c) => `<th scope="col">${e(c)}</th>`).join("")}</tr></thead><tbody>${g.rows.map((r) => `<tr>${r.map((x, i) => `<td data-h="${e(g.columns[i])}"><div>${fmt(x)}</div></td>`).join("")}</tr>`).join("")}</tbody></table></div>${g.note ? `<p class="b-n">${e(g.note)}</p>` : ""}`;
const sqlFold = (ids) => `<details class="b-prep"><summary>${ids.length > 1 ? "이 표들을" : "이 표를"} 뽑은 SQL</summary><div class="b-sqls">${ids.map((id) => { const { sql } = RES.examples[id][0]; return `<div>${dbHTML(id)}${codeHTML(sql)}${readsHTML(DOC.reads?.[id], sql)}</div>`; }).join("")}</div></details>`;
/* where each statement comes from: only pages that were opened and read. The papers stand in one last line, "처음 나온 곳" */
function refsHTML({ refs, first = [] }) {
  const link = (r) => `<a href="${e(r.url)}" target="_blank" rel="noopener noreferrer">${e(r.t)}</a>`;
  return fold(`근거 ${refs.length + first.length}개`, `<div class="tablewrap"><table class="x-tbl b-refs"><thead><tr><th>자료</th><th>확인한 것</th><th>확인한 날</th></tr></thead><tbody>${refs.map((id) => { const r = INDEX.refs[id];
    return `<tr><td>${link(r)}<div class="small muted">${e(r.prod)}</div></td><td>${e(r.checked)}</td><td class="nowrap">${e(r.date)}</td></tr>`; }).join("")}</tbody></table></div>
    ${first.length ? `<p class="small"><b>처음 나온 곳</b> ${first.map((id) => `${link(INDEX.refs[id])} (${e(INDEX.refs[id].prod)})`).join(", ")}</p>` : ""}<p class="muted small">실제로 열어 읽은 자료만 적었습니다. 링크는 새 탭에서 열립니다.</p>`);
}

/* the blocks whose buttons change what is drawn. Only the part under the buttons is drawn again, so the focus stays on the button */
function live(el, name, items, on, draw) {
  const root = el.querySelector("[data-live]");
  root.innerHTML = `${seg(name, items, on)}<div class="b-live"></div>`;
  const out = root.querySelector(".b-live"), show = (i) => {
    root.querySelectorAll(".b-seg button").forEach((b, k) => { b.classList.toggle("on", k === i); b.setAttribute("aria-pressed", k === i); });
    out.innerHTML = draw(items[i], i);
  };
  root.querySelector(".b-seg").addEventListener("click", (ev) => { const b = ev.target.closest("button"); if (b) show(+b.dataset.i); });
  show(on);
}
const startAt = (items, at) => Math.max(0, items.findIndex((s) => s.id && s.id === at));
const LIVE = {
  parts: (el, b, at) => live(el, b.title, b.kinds, startAt(b.kinds, at), (k) => partsHTML(b, k)),
  links: (el, b) => live(el, b.title, RES.examples[b.tables[0].ex][0].rows.map((r) => ({ label: `${r[0]} ${r[1]}`, id: r[0] })), 0, (s) => chainHTML(b, s.id)),
  tabs: (el, b) => live(el, b.title, b.tabs, 0, (t) => `<p>${fmt(t.lead)}</p>${t.grid ? gridHTML(t.grid) : t.cols ? `<div class="b-cols">${exHTML(t.cols.ex)}</div>${paras(t.cols.text)}<details class="b-prep"><summary>${e(t.cols.then)}</summary>${exHTML(t.cols.ex2, t.cols.fold)}</details>` : `<div class="b-two">${side(t.left)}${side(t.right)}</div>`}`),
  norm: (el, b, at) => live(el, b.title, b.stages, startAt(b.stages, at), (s, i) => normHTML(s, b.stages[i - 1])),
  sift: (el, b, at) => live(el, b.title, b.steps, startAt(b.steps, at), (s) => siftHTML(b, s)),
  order: (el, b, at) => live(el, b.title, b.stages, startAt(b.stages, at), (s, i) => orderHTML(b, s, i)),
  inner: (el, b, at) => live(el, b.title, b.kinds, startAt(b.kinds, at), innerHTML),
  fate: (el, b, at) => live(el, b.title, b.steps, startAt(b.steps, at), (s) => fateHTML(b, s)),
  tree: (el, b, at) => live(el, b.title, b.kinds, startAt(b.kinds, at), (k) => treeHTML(b, k)),
  duo: (el, b, at = "") => {
    const [id, n] = at.split("-"); let scene, on;
    live(el, b.title, b.scenes, startAt(b.scenes, id), (s) => { on = scene ? 1 : Math.min(/^\d+$/.test(n) ? +n || 1 : 1, RES.examples[s.ex].length); scene = s; return duoHTML(s, on); });
    el.addEventListener("click", (ev) => {
      const x = ev.target.closest("[data-go]"); if (!x) return;
      on += +x.dataset.go; el.querySelector(".b-live").innerHTML = duoHTML(scene, on);
      const same = el.querySelector(`[data-go="${x.dataset.go}"]`); (same.disabled ? el.querySelector("[data-go]:not(:disabled)") : same).focus();      // the focus stays on the button that was pressed
    });
  },
  join: (el, b, at) => {
    live(el, b.title, b.kinds, startAt(b.kinds, at), k => joinHTML(b,k));
    el.addEventListener("input", ev => {
      if (!ev.target.matches("[data-pair]")) return;
      const field = ev.target, trace = field.closest(".m-trace");
      trace.querySelector("output").innerHTML = pairTrace(b, b.kinds.find(k=>k.ex===field.dataset.pair), +field.value-1);
    });
  },
};

/* ---------- normal forms: the tables of one step ---------- */
const DEP = { full: ["키 전체로 정해짐 (완전 함수 종속)", "✓"], part: ["키의 일부로 정해짐 (부분 함수 종속)", "!"], via: ["키가 아닌 것을 거쳐 정해짐 (이행 함수 종속)", "!"] };
/* a cell repeats a fact when the value that decides it has been seen in a line above */
export function repeats(columns, rows, deps) {
  const out = new Set();
  for (const d of deps) {
    const from = columns.indexOf(d.from), seen = new Set();
    rows.forEach((r, i) => { if (seen.has(r[from])) d.to.forEach((c) => out.add(`${i}:${columns.indexOf(c)}`)); seen.add(r[from]); });
  }
  return out;
}
const many = (x) => typeof x === "string" && x.includes(", ");
const repeated = (s) => s.tables.reduce((n, t) => { const st = RES.examples[t.ex][0]; return n + repeats(st.columns, st.rows, t.deps).size; }, 0);
function normHTML(s, before) {
  let again = 0, packed = 0; const gone = before && repeated(before) - repeated(s);
  const cards = s.tables.map((t) => {
    const st = RES.examples[t.ex][0], rep = repeats(st.columns, st.rows, t.deps);
    again += rep.size;
    st.rows.forEach((r) => r.forEach((x) => { if (many(x)) packed++; }));
    const tag = (c) => `${t.key.includes(c) ? `<span class="b-key">PK</span>` : ""}${t.fk?.[c] ? `<span class="b-key fk">FK</span>` : ""}`;
    return `<div class="b-card"><h3><code>${e(t.name)}</code>${t.note ? ` <span class="muted small">${e(t.note)}</span>` : ""} <span class="muted small">${st.rows.length}줄</span></h3>
      ${t.deps.length ? `<div class="tablewrap" tabindex="0" role="group" aria-label="무엇이 무엇을 정하나">${depSVG(st.columns, t)}</div>` : `<p class="muted small b-nodep">${many(st.rows[0][3] ?? "") ? "한 칸에 값이 여럿이라 무엇이 무엇을 정하는지 따질 수 없습니다." : "키만 있는 표입니다. 누가 무엇을 듣는지만 적습니다."}</p>`}
      <div class="tablewrap b-res" tabindex="0" role="group" aria-label="${e(t.name)} 표"><table class="x-tbl"><thead><tr>${st.columns.map((c) => `<th scope="col">${tag(c)}${e(c)}${t.deps.length ? "" : `<span class="b-lab">${e(label(c) || "")}</span>`}</th>`).join("")}</tr></thead>
        <tbody>${st.rows.map((r, i) => `<tr>${r.map((x, j) => { const k = rep.has(`${i}:${j}`) ? "again" : many(x) ? "packed" : ""; return `<td${k ? ` class="${k}"` : ""}>${cell(x)}${k ? `<span class="b-mark">${k === "again" ? "되풀이" : "여러 값"}</span>` : ""}</td>`; }).join("")}</tr>`).join("")}</tbody></table></div></div>`;
  }).join("");
  const list = (a, none) => (a.length ? `<ul>${a.map((x) => `<li>${fmt(x)}</li>`).join("")}</ul>` : `<p class="muted">${none}</p>`);
  return `<p>${fmt(s.lead)}</p>
    <div class="b-erdrow">${erdHTML(s.tables, { before: before?.tables })}
      <div class="b-sum tall"><div><b>표</b> ${s.tables.length}개</div><div><b>표 사이의 관계</b> ${relations(s.tables).length}개</div><div><b>되풀이해 적은 칸</b> ${packed ? "아직 셀 수 없음" : `${again}칸${gone > 0 ? ` (${gone}칸 없어짐)` : ""}`}</div>${packed ? `<div><b>값이 여럿인 칸</b> ${packed}칸</div>` : ""}</div></div>
    <div class="b-cards n${s.tables.length}">${cards}</div>${sqlFold(s.tables.map((t) => t.ex))}
    <div class="b-two b-done"><div><h3><span class="st good"><i aria-hidden="true">✓</i>풀린 문제</span></h3>${list(s.solved, "아직 없습니다.")}</div><div><h3><span class="st warn"><i aria-hidden="true">!</i>남은 문제</span></h3>${list(s.left, "없습니다.")}</div></div>`;
}
/* ---------- tables and the lines between them (ERD): a line goes from a foreign key to the primary key it points at ---------- */
/* N: many lines may hold the same foreign key. A foreign key that is the whole primary key can stand only once, so that would be 1 */
export const relations = (tables) => tables.flatMap((t, i) => Object.entries(t.fk || {}).map(([col, to]) => ({ i, j: tables.findIndex((x) => x.name === to), col, many: !(t.key.length === 1 && t.key[0] === col) })));
const ERD = { wide: { cls: "wide", w: 156, gap: 70 }, narrow: { cls: "narrow", w: 176, gap: 18 } };
function erdHTML(tables, o = {}) {
  const rel = relations(tables), was = new Set((o.before || []).map((t) => t.name)), says = rel.map((r) => `${tables[r.i].name}의 ${r.col}이 ${tables[r.j].name}을 가리킴. ${tables[r.j].name} 한 줄에 ${tables[r.i].name} ${r.many ? "여러 줄(1:N)" : "한 줄(1:1)"}`).join(". ");
  const fresh = (r) => o.before && !(was.has(tables[r.i].name) && was.has(tables[r.j].name));
  const draw = (z) => {
    const RH = 18, HEAD = 23, down = z.cls === "narrow", cols = tables.map((t) => { const all = RES.examples[t.ex][0].columns; return all.length > 4 ? t.key : all; }), rest = tables.map((t, i) => RES.examples[t.ex][0].columns.length - cols[i].length);
    const high = cols.map((c, i) => HEAD + (c.length + (rest[i] ? 1 : 0)) * RH + 5), at = tables.map((_, i) => (down ? [1, 1 + high.slice(0, i).reduce((a, h) => a + h + z.gap, 0)] : [1 + i * (z.w + z.gap), 1]));
    const rowY = (i, c) => at[i][1] + HEAD + cols[i].indexOf(c) * RH + RH / 2, W = down ? z.w + 62 : tables.length * (z.w + z.gap) - z.gap + 2, H = down ? at.at(-1)[1] + high.at(-1) + 1 : Math.max(...high) + 2;
    const box = (t, i) => `<g class="b-tbl${o.before && !was.has(t.name) ? " new" : ""}"><rect x="${at[i][0]}" y="${at[i][1]}" width="${z.w}" height="${high[i]}" rx="4"/><path d="M${at[i][0]},${at[i][1] + HEAD - 2}h${z.w}"/><text class="t" x="${at[i][0] + 8}" y="${at[i][1] + 15}">${e(t.name)}</text>
      ${cols[i].map((c) => `<text class="${t.key.includes(c) ? "k" : ""}" x="${at[i][0] + 8}" y="${rowY(i, c) + 4}">${e(c)}</text><text class="tag" text-anchor="end" x="${at[i][0] + z.w - 7}" y="${rowY(i, c) + 4}">${[t.key.includes(c) && "PK", t.fk?.[c] && "FK"].filter(Boolean).join(" ")}</text>`).join("")}${rest[i] ? `<text class="tag" x="${at[i][0] + 8}" y="${at[i][1] + HEAD + cols[i].length * RH + 13}">+ 열 ${rest[i]}개</text>` : ""}</g>`;
    const line = (r) => {
      const to = tables[r.j].key[0], y1 = rowY(r.i, r.col), y2 = rowY(r.j, to), right = down || r.j > r.i, d1 = right ? 1 : -1, d2 = down ? 1 : -d1;
      const x1 = at[r.i][0] + (right ? z.w : 0), x2 = at[r.j][0] + (down || !right ? z.w : 0), mid = down ? x1 + 44 : (x1 + x2) / 2;
      return `<g class="b-rel${fresh(r) ? " new" : ""}"><path d="M${x1},${y1}H${mid}V${y2}H${x2}"/>${o.foot ? foot(x1, y1, d1, 0, r.many ? 9 : 1) + foot(x2, y2, d2, 1, 1) : ""}<text x="${x1 + d1 * (o.foot ? 27 : 11)}" y="${y1 - 5}" text-anchor="middle">${r.many ? "N" : "1"}</text><text x="${x2 + d2 * (o.foot ? 25 : 11)}" y="${y2 - 5}" text-anchor="middle">1</text></g>`;
    };
    return `<svg class="b-erd ${z.cls}" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="${e(`표 ${tables.length}개. ${says || "관계 없음"}`)}">${rel.map(line).join("")}${tables.map(box).join("")}</svg>`;
  };
  return `<figure class="b-erdfig"><div class="tablewrap" tabindex="0" role="group" aria-label="표의 관계 그림(ERD)">${draw(ERD.wide)}${draw(ERD.narrow)}</div><figcaption>${rel.length ? `선은 외래 키(FK)에서 기본 키(PK)로 갑니다. 1 쪽의 한 줄에 N 쪽의 여러 줄이 이어집니다.${o.before && rel.some(fresh) ? " <b>굵은 것</b>이 이번 단계에 생긴 표와 관계입니다." : ""}` : "표가 하나라 관계가 없습니다."}</figcaption></figure>`;
}
/* the end of a line in crow's foot form. Next to the table: how many at most (1 or many), one step away: how few (0 or 1). d: the way out of the table */
const foot = (x, y, d, lo, hi) => `<path class="f" d="${hi > 1 ? `M${x},${y - 6}L${x + d * 11},${y}L${x},${y + 6}` : `M${x + d * 7},${y - 6}v12`}"/>${lo ? `<path class="f" d="M${x + d * 14},${y - 6}v12"/>` : `<circle class="f" cx="${x + d * 16}" cy="${y}" r="4.5"/>`}`;
const footSVG = (lo, hi) => `<svg class="b-erd sign" viewBox="0 0 74 22" width="74" height="22" aria-hidden="true"><g class="b-rel"><path d="M1,11H60"/>${foot(60, 11, -1, lo, hi)}</g><g class="b-tbl"><rect x="60" y="1" width="13" height="20" rx="3"/></g></svg>`;

/* the lines of two or three tables next to each other, joined where a number is the same: looked up in the results, not written down.
   tables: { name, ex, show: the columns written in the box }, on: the pair of columns that joins each table to the next. id: the line of the first table to follow; without it every joined line is marked */
function chainHTML(b, id) {
  const T = b.tables.map((t) => { const st = RES.examples[t.ex][0]; return { ...t, rows: st.rows, col: (c) => st.columns.indexOf(c) }; });
  const links = b.on.map(([x, y], k) => T[k].rows.flatMap((p, i) => T[k + 1].rows.flatMap((q, j) => (p[T[k].col(x)] === q[T[k + 1].col(y)] ? [[i, j]] : []))));
  const lit = [new Set(T[0].rows.flatMap((r, i) => (id === undefined ? links[0].some(([a]) => a === i) : r[0] === id) ? [i] : []))];
  links.forEach((l, k) => lit.push(new Set(l.filter(([a]) => lit[k].has(a)).map(([, c]) => c))));
  const draw = (cls, w, gap) => {
    const RH = 26, TOP = 38, x = T.map((_, k) => 1 + k * (w + gap)), y = (i) => TOP + i * RH + RH / 2, W = x.at(-1) + w + 1, H = TOP + Math.max(...T.map((t) => t.rows.length)) * RH + 2;
    const line = (k, [a, c]) => `<path class="b-link${lit[k].has(a) ? " on" : ""}" d="M${x[k] + w},${y(a)}C${x[k] + w + gap / 2},${y(a)} ${x[k + 1] - gap / 2},${y(c)} ${x[k + 1]},${y(c)}"/>`;
    const row = (t, k, r, i) => `<g class="b-row ${lit[k].has(i) ? "on" : ""}"><rect x="${x[k]}" y="${y(i) - RH / 2 + 2}" width="${w}" height="${RH - 4}" rx="4"/><text x="${x[k] + 8}" y="${y(i) + 4.5}">${e(t.show.map((c) => r[t.col(c)]).join(" · "))}</text></g>`;
    return `<svg class="b-links ${cls}" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="${e(T.map((t, k) => `${t.name} ${lit[k].size}줄`).join(", ") + "이 이어짐")}">${T.map((t, k) => `<text class="t" x="${x[k]}" y="14">${e(t.name)}</text><text class="h" x="${x[k]}" y="29">${e(t.show.map(label).join(" · "))}</text>`).join("")}${links.flatMap((l, k) => l.map((p) => line(k, p))).join("")}${T.flatMap((t, k) => t.rows.map((r, i) => row(t, k, r, i))).join("")}</svg>`;
  };
  const wide = T.length === 3 ? [134, 48] : [176, 90], small = T.length === 3 ? [94, 22] : [128, 50];
  return `<div class="b-sum">${T.map((t, k) => `<div><b>${e(t.what)}</b> ${lit[k].size}줄</div>`).join("")}</div><div class="tablewrap" tabindex="0" role="group" aria-label="이어진 줄">${draw("wide", ...wide)}${draw("narrow", ...small)}</div>`;
}

/* two tables with one part of them marked: lines, columns, the empty places, or all of it. count: number the columns or the lines, and say how many there are */
function partsHTML(b, k) {
  const table = (t, i) => {
    const st = RES.examples[t.ex][0], m = k.mark[i] || {}, on = (r, c, x) => m.all || m.rows?.includes(r) || m.cols?.includes(st.columns[c]) || (m.empty && x === null), no = (n) => `<span class="b-count">${n + 1}</span>`;
    const many = m.count === "cols" ? `열 ${st.columns.length}개` : m.count === "rows" ? `줄 ${st.rows.length}개` : "";
    return `<div class="b-side"><h3><code>${e(t.name)}</code>${many ? ` <span class="tag">${many}</span>` : ""}</h3><div class="tablewrap b-res" tabindex="0" role="group" aria-label="${e(t.name)} 표"><table class="x-tbl b-parts-t"><thead><tr>${st.columns.map((c, x) => `<th scope="col"${m.all || m.count === "cols" || m.cols?.includes(c) ? ` class="on"` : ""}>${m.count === "cols" ? no(x) : ""}${e(c)}<span class="b-lab">${e(label(c) || "")}</span></th>`).join("")}</tr></thead><tbody>${st.rows.map((r, y) => `<tr>${r.map((x, c) => `<td${on(y, c, x) || (m.count === "rows" && !c) ? ` class="on"` : ""}>${m.count === "rows" && !c ? no(y) : ""}${cell(x)}</td>`).join("")}</tr>`).join("")}</tbody></table></div></div>`;
  };
  return `<p>${fmt(k.says)}</p><div class="b-two">${b.tables.map(table).join("")}</div>`;
}

/* the whole table, and in it the cells one statement keeps: the columns it names and the lines whose key is in its result */
function siftHTML(b, s) {
  const all = RES.examples[b.table.ex][0], res = RES.examples[s.ex][0], key = all.columns.indexOf(b.table.key), at = res.rows.map((r) => r[res.columns.indexOf(b.table.key)]);
  const col = (c) => res.columns.includes(c), kept = res.columns.length * res.rows.length, whole = all.columns.length * all.rows.length;
  return `<p>${fmt(s.says)}</p><div class="b-sum"><div><b>열</b> ${res.columns.length}개</div><div><b>줄</b> ${res.rows.length}개</div><div class="eq"><b>받는 칸</b> ${kept}칸 / 전체 ${whole}칸</div></div>
    <div class="b-sift"><div><h3><code>${e(b.table.name)}</code> <span class="muted small">줄을 그은 칸은 받지 않습니다</span></h3><div class="tablewrap b-res" tabindex="0" role="group" aria-label="${e(b.table.name)} 표에서 남는 칸"><table class="x-tbl"><thead><tr>${all.columns.map((c) => `<th scope="col"${col(c) ? "" : ` class="off"`}>${e(c)}</th>`).join("")}</tr></thead>
      <tbody>${all.rows.map((r) => { const n = at.indexOf(r[key]); return `<tr>${r.map((x, i) => `<td class="${n >= 0 && col(all.columns[i]) ? "keep" : "off"}">${s.numbered && i === key && n >= 0 ? `<span class="b-count">${n + 1}</span>` : ""}${cell(x)}</td>`).join("")}</tr>`; }).join("")}</tbody></table></div>${s.numbered ? `<p class="b-n">검은 숫자는 결과에 나오는 순서입니다.</p>` : ""}</div><div>${exHTML(s.ex)}</div></div>`;
}

/* one statement, taken apart in the order it is worked out: which line is at work, and which lines of the table are left. Each step is a statement that was run */
function orderHTML(b, s, i) {
  const now = RES.examples[s.ex][0], was = i ? RES.examples[b.stages[i - 1].ex][0] : null, lines = RES.examples[b.whole][0].sql.split("\n");
  let step = 0; const nums = lines.map((l) => { const k = b.stages.findIndex((x) => x.word && l.startsWith(x.word)); if (k >= 0) step = k; return [k >= 0, step]; });
  const kind = (x, st) => (x.group ? `묶음 ${st.rows.length}개` : `${st.rows.length}줄`), same = was && was.columns.join() === now.columns.join(), keys = new Set(now.rows.map((r) => r[0])), rows = same && was.rows.length > now.rows.length ? was.rows : now.rows;
  return `<p>${fmt(s.says)}</p><div class="b-two b-orderrow"><div><ol class="b-lines" aria-label="쓰는 순서와 처리되는 순서">${lines.map((l, k) => { const [first, n] = nums[k]; return `<li class="${n === i ? "now" : n < i ? "done" : "wait"}"><span>${first ? `<b class="b-count">${n + 1}</b>` : ""}</span><code>${e(l)}</code>${n === i && first ? `<span class="b-here">◀ 지금</span>` : ""}</li>`; }).join("")}</ol>${paras(b.after)}</div>
    <div><div class="b-sum"><div class="eq"><b>남은 것</b> ${was && was.rows.length !== now.rows.length ? `${kind(b.stages[i - 1], was)} → ` : ""}${kind(s, now)}</div></div><div class="tablewrap b-res" tabindex="0" role="group" aria-label="이 단계에 남은 줄"><table class="x-tbl"><thead><tr>${now.columns.map((c) => `<th scope="col">${e(c)}</th>`).join("")}</tr></thead>
      <tbody>${rows.map((r) => `<tr>${r.map((x, k) => `<td${keys.has(r[0]) ? "" : ` class="off"`}>${cell(x)}${!k && !keys.has(r[0]) ? `<span class="b-mark">빠짐</span>` : ""}</td>`).join("")}</tr>`).join("")}</tbody></table></div></div></div>`;
}

/* a statement in a statement: what the inner one gives, and what the outer one makes of it */
function innerHTML(k) {
  const st = RES.examples[k.inner][0], given = k.asks ? "" : st.rows.map((r) => r[0]).join(", ");
  return `<p>${fmt(k.says)}</p><div class="b-inner"><div class="b-in"><h3>① 안쪽 <span class="muted small">${e(k.when)}</span></h3>${exHTML(k.inner, [], !!k.asks)}</div>
    <div class="b-give"><span aria-hidden="true"></span><b>${e(k.gives)}</b>${given ? `<code>${e(given)}</code>` : ""}</div>
    <div><h3>② 바깥쪽 <span class="muted small">칠한 곳이 안쪽 질의입니다</span></h3>${exHTML(k.outer, [], true)}</div></div>`;
}

/* two sessions on the same line, one statement after the other. A statement that waits gets its answer in the step that ends the waiting */
function duoHTML(s, on) {
  const steps = RES.examples[s.ex], now = s.steps[on - 1], waits = steps.findIndex((x) => x.waited) + 1, over = s.until || waits, seen = now.sees;
  return `<p>${fmt(s.says)}</p><div class="b-go"><button type="button" class="small-btn" data-go="-1"${on === 1 ? " disabled" : ""}>← 앞 단계</button><b aria-live="polite">${on} / ${steps.length}</b><button type="button" class="small-btn" data-go="1"${on === steps.length ? " disabled" : ""}>다음 단계 →</button><span>${fmt(now.says)}</span></div>
    <div class="b-sum"><div><b>격리 수준</b> ${e(s.level)}</div><div><b>확정된 급여</b> ${e(seen.saved)}</div><div><b>A가 본 값</b> ${e(seen.A || "아직 안 봄")}</div><div><b>B가 본 값</b> ${e(seen.B || "아직 안 봄")}</div><div class="eq"><b>잠금</b> ${e(seen.lock || "없음")}</div></div>
    <ol class="b-duo">${steps.slice(0, on).map((st, i) => { const n = i + 1, wait = n === waits && on < over;
      return `<li class="${st.who === "B" ? "two" : "one"}${n === on ? " now" : ""}"><div><h3><span class="b-count">${n}</span>세션 ${st.who}${n === waits && !wait && over > waits ? ` <span class="muted small">${over}번 단계에서 끝남</span>` : ""}</h3>
        ${codeHTML(st.sql, false, wait ? `<p class="b-did wait"><i aria-hidden="true">…</i> 기다리는 중</p>` : didHTML(st))}${readsHTML(DOC.reads?.[s.ex], st.sql)}${wait || !st.rows ? (st.error && !wait ? outHTML(st) : "") : `<p class="b-one"><span class="muted">결과</span> ${e(st.columns[0])} <b>${e(st.rows[0][0])}</b></p>`}</div></li>`; }).join("")}</ol>`;
}

/* one deletion, and what it leaves on the Primary, on the Replica and in the backup made before it */
function fateHTML(b, s) {
  return `<p>${fmt(s.says)}</p><div class="b-fate">${b.places.map((p, i) => `${i ? `<div class="b-arrow${s.arrows[i - 1] ? " on" : ""}" aria-hidden="true">${s.arrows[i - 1] === "back" ? "←" : s.arrows[i - 1] ? "→" : ""}</div>` : ""}
    <div class="b-page${s.now.includes(i) ? " on" : ""}"><h4>${e(p.name)}</h4><p class="b-count-left">${s.left[i] === null ? "아직 없음" : `orders ${s.left[i]}줄`}</p><p class="muted">${e(p.says)}</p></div>`).join("")}</div>`;
}

/* the two trees of a small table, and the pages one search reads. Pages of four lines, so that they fit on the screen */
export function treeOf(st, key, by, size, k) {
  const [a, b] = [key, by].map((c) => st.columns.indexOf(c)), cut = (list) => Array.from({ length: Math.ceil(list.length / size) }, (_, i) => list.slice(i * size, (i + 1) * size));
  const main = cut(st.rows), side = cut([...st.rows].sort((x, y) => (x[b] ?? -1) - (y[b] ?? -1) || x[a] - y[a]).map((r) => [r[b], r[a]]));
  const read = [], hit = new Set(k.how === "pk" ? [k.value] : st.rows.filter((r) => r[b] === k.value).map((r) => r[a]));
  if (k.how === "second") { read.push("side"); side.forEach((p, i) => p.some((r) => r[0] === k.value) && read.push(`side${i}`)); }
  if (k.how !== "scan") read.push("main");
  main.forEach((p, i) => (k.how === "scan" || p.some((r) => hit.has(r[a]))) && read.push(`main${i}`));
  return { main, side, read, hit };
}
function treeHTML(b, k) {
  const st = RES.examples[b.ex][0], { main, side, read, hit } = treeOf(st, b.key, b.by, b.size, k), n = (id) => read.indexOf(id) + 1;
  const page = (id, name, lines) => `<div class="b-page${n(id) ? " on" : ""}"><h4>${n(id) ? `<span class="b-count">${n(id)}</span>` : ""}${name}</h4>${lines}</div>`;
  const tree = (id, title, says, pages, first, line) => `<div class="b-tree${read.some((x) => x.startsWith(id)) ? "" : " idle"}"><h3>${title}</h3><p class="muted small">${says}</p>${page(id, "뿌리", `<p>${pages.map((p) => cell(p[0][first])).join(" · ")}</p>`)}
    <div class="b-leaves">${pages.map((p, i) => page(`${id}${i}`, `잎 ${i + 1}`, `<ul>${p.map(line).join("")}</ul>`)).join("")}</div></div>`;
  const at = st.columns.indexOf(b.key);
  return `<p>${fmt(k.says)}</p><div class="b-sum"><div><b>찾는 것</b> <code>${e(k.how === "pk" ? b.key : b.by)} = ${e(k.value)}</code></div><div class="eq"><b>읽은 페이지</b> ${read.length}개</div><div><b>찾은 줄</b> ${hit.size}줄</div></div><div class="b-two">
    ${tree("side", `보조 인덱스 <code>${e(b.by)}</code>`, `${e(b.by)} 순서입니다. 잎에는 그 값과 기본 키만 있습니다.`, side, 0, (r) => `<li${k.how === "second" && hit.has(r[1]) ? ` class="hit"` : ""}>${cell(r[0])} → ${e(r[1])}</li>`)}
    ${tree("main", `기본 키 인덱스 <code>${e(b.key)}</code> (표 자체)`, `${e(b.key)} 순서입니다. 잎에 줄 전체가 있습니다.`, main, at, (r) => `<li${hit.has(r[at]) ? ` class="hit"` : ""}>${r.map(cell).join(" ")}</li>`)}</div>`;
}

/* a small drawing of how one kind of database holds its data: boxes [x, y, width, text] and lines between them [from, to] */
function netSVG(x) {
  const H = 25, line = ([a, c]) => { const [p, q] = [x.boxes[a], x.boxes[c]], flatLine = p[1] === q[1];
    return flatLine ? `<path d="M${p[0] + p[2]},${p[1] + H / 2}H${q[0]}"/>` : `<path d="M${p[0] + p[2] / 2},${p[1] + H}L${q[0] + q[2] / 2},${q[1]}"/>`; };
  return `<svg class="b-net" viewBox="0 0 300 104" role="img" aria-label="${e(x.draws)}">${x.lines.map(line).join("")}${x.boxes.map(([bx, by, w, t]) => `<g><rect x="${bx}" y="${by}" width="${w}" height="${H}" rx="4"/><text x="${bx + w / 2}" y="${by + 17}" text-anchor="middle">${e(t)}</text></g>`).join("")}</svg>`;
}

/* which column decides which: boxes for the columns, one line under them for each rule. The kind is written on the line, not only drawn */
function depSVG(columns, t) {
  const W = 98, GAP = 8, H = 30, x = (c) => columns.indexOf(c) * (W + GAP) + 1, said = Math.max(...t.deps.map((d) => x(d.from) + W / 2 + 26 + DEP[d.kind][0].length * 11)), w = Math.max(columns.length * (W + GAP) - GAP + 2, said), h = H + t.deps.length * 34 + 8;
  const box = (c) => `<g class="b-col${t.key.includes(c) ? " key" : ""}"><rect x="${x(c)}" y="1" width="${W}" height="${H - 4}" rx="4"/><text x="${x(c) + W / 2}" y="18" text-anchor="middle">${t.key.includes(c) ? "● " : ""}${e(label(c) || c)}</text></g>`;
  const line = (d, i) => {
    const y = H + 20 + i * 34, a = x(d.from) + W / 2 + (i % 2 ? 10 : 0), to = d.to.map((c) => x(c) + W / 2 - (i % 2 ? 10 : 0)), end = Math.max(...to);
    return `<g class="b-dep ${d.kind}"><path d="M${a},${H - 3}V${y}H${end}${to.map((q) => `M${q},${y}V${H + 4}`).join("")}"/>${to.map((q) => `<path class="tip" d="M${q - 4},${H + 5}L${q},${H - 2}L${q + 4},${H + 5}Z"/>`).join("")}<text x="${a + 6}" y="${y + 13}">${DEP[d.kind][1]} ${DEP[d.kind][0]}</text></g>`;
  };
  const say = t.deps.map((d) => `${label(d.from)}가 ${d.to.map(label).join(", ")}을 정함(${DEP[d.kind][0]})`).join(". ");
  return `<svg class="b-deps" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" role="img" aria-label="${e(say)}">${t.deps.map(line).join("")}${columns.map(box).join("")}</svg>`;
}

/* ---------- JOIN: the lines are drawn from the result itself, so the picture cannot say something else ---------- */
export function pairs(res, left, right) {
  const L = res.columns.indexOf(left), R = res.columns.indexOf(right), out = { both: [], onlyL: [], onlyR: [] };
  for (const r of res.rows) (r[L] !== null && r[R] !== null ? out.both : r[R] === null ? out.onlyL : out.onlyR).push([r[L], r[R]]);
  return out;
}
function pairTrace(b,k,i) {
  const rows = RES.examples[k.ex][0].rows, [emp, name, dept, title] = rows[i];
  const left = RES.examples[b.left.ex][0].rows.find(r=>r[0]===emp);
  const join = !emp ? "직원이 없어 왼쪽을 NULL로 채움" : !dept ? "부서가 없어 오른쪽을 NULL로 채움" :
    k.id==="cross" ? "번호 비교 없이 조합" : `부서번호 ${e(left[2])} = ${e(dept)}`;
  return `<b>${i+1} / ${rows.length}줄</b> · ${join}<br>${[emp,name,dept,title].map(cell).join(" · ")}`;
}
function joinHTML(b, k) {
  const A = RES.examples[b.left.ex][0], B = RES.examples[b.right.ex][0], res = RES.examples[k.ex][0], p = pairs(res, b.left.key, b.right.key);
  const inL = new Set([...p.both, ...p.onlyL].map((x) => x[0])), inR = new Set([...p.both, ...p.onlyR].map((x) => x[1]));
  const goneL = A.rows.filter((r) => !inL.has(r[0])).length, goneR = B.rows.filter((r) => !inR.has(r[0])).length;
  const gone = [goneL ? `${b.left.what} ${goneL}줄` : "", goneR ? `${b.right.what} ${goneR}줄` : ""].filter(Boolean).join(", ") || "없음", filled = p.onlyL.length + p.onlyR.length;
  return `<p>${fmt(k.says)}</p>
    <div class="b-sum"><div><b>이어진 짝</b> ${p.both.length}</div><div><b>NULL로 채운 줄</b> ${filled}</div><div><b>빠진 줄</b> ${gone}</div><div class="eq"><b>결과</b> ${p.both.length} + ${filled} = ${res.rows.length}줄</div></div>
    <label class="m-trace">결과를 한 줄씩 따라가기
      <input type="range" min="1" max="${res.rows.length}" value="1" data-pair="${e(k.ex)}" aria-label="JOIN 결과 줄 번호">
      <output>${pairTrace(b,k,0)}</output></label>
    <div class="b-join"><div class="tablewrap" tabindex="0" role="group" aria-label="두 표의 이어지는 줄">${joinSVG(b, A, B, p, inL, inR, WIDE)}${joinSVG(b, A, B, p, inL, inR, NARROW)}</div><div>${exHTML(k.ex)}</div>${readsHTML(b.reads, res.sql)}</div>`;
}
/* the same drawing in two sizes; the stylesheet shows one of them. xl, xr: where each column starts */
const WIDE = { cls: "wide", LW: 236, RX: 420, RW: 178, xl: [10, 66, 166], xr: [10, 78], chip: 54, head: (n) => n };
const NARROW = { cls: "narrow", LW: 118, RX: 232, RW: 92, xl: [6, 26, 76], xr: [6, 30], chip: 46, head: (n) => ({ emp_id: "번호", emp_name: "이름", dept_id: "부서", dept_name: "이름" })[n] || n };
function joinSVG(b, A, B, p, inL, inR, z) {
  const { LW, RX, RW, xl, xr } = z, RH = 25, TOP = 48, BEND = (RX - LW) * .38, W = RX + RW + 2, H = TOP + Math.max(A.rows.length, B.rows.length) * RH + 6;
  const yL = Object.fromEntries(A.rows.map((r, i) => [r[0], TOP + i * RH + RH / 2])), off = ((A.rows.length - B.rows.length) * RH) / 2, yR = Object.fromEntries(B.rows.map((r, i) => [r[0], TOP + off + i * RH + RH / 2]));
  const cols = (x0, xs, names, y) => names.map((n, i) => `<text class="h" x="${x0 + xs[i]}" y="${y}">${e(z.head(n))}</text>`).join("");
  const row = (r, x0, w, xs, y, on, fill) => `<g class="b-row ${!on ? "gone" : fill ? "fill" : ""}"><rect x="${x0}" y="${y - RH / 2 + 1.5}" width="${w}" height="${RH - 3}" rx="4"/>${r.map((v, i) => `<text x="${x0 + xs[i]}" y="${y + 4.5}"${v === null ? ` class="n"` : ""}>${v === null ? "NULL" : e(v)}</text>`).join("")}</g>`;
  const chip = (x, y, text, cls) => `<g class="b-chip ${cls}"><rect x="${x}" y="${y - 9}" width="${z.chip}" height="18" rx="9"/><text x="${x + z.chip / 2}" y="${y + 4}" text-anchor="middle">${text}</text></g>`;
  const fillL = new Set(p.onlyL.map((x) => x[0])), fillR = new Set(p.onlyR.map((x) => x[1]));
  return `<svg class="b-jsvg ${z.cls}${p.both.length > 20 ? " dense" : ""}" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="${e(`${b.left.what} ${A.rows.length}줄과 ${b.right.what} ${B.rows.length}줄 사이의 짝 ${p.both.length}개`)}">
    <text class="t" x="1" y="14">${e(b.left.name)}</text>${cols(1, xl, A.columns, 36)}<text class="t" x="${RX}" y="${14 + off}">${e(b.right.name)}</text>${cols(RX, xr, B.columns, 36 + off)}
    ${p.both.map(([l, r]) => `<path class="b-link" d="M${LW + 1},${yL[l]}C${LW + BEND},${yL[l]} ${RX - BEND},${yR[r]} ${RX},${yR[r]}"/>`).join("")}
    ${A.rows.map((r) => row(r, 1, LW, xl, yL[r[0]], inL.has(r[0]), fillL.has(r[0]))).join("")}${B.rows.map((r) => row(r, RX, RW, xr, yR[r[0]], inR.has(r[0]), fillR.has(r[0]))).join("")}
    ${A.rows.map((r) => (!inL.has(r[0]) ? chip(LW + 6, yL[r[0]], "빠짐", "gone") : fillL.has(r[0]) ? chip(LW + 6, yL[r[0]], "+ NULL", "fill") : "")).join("")}
    ${B.rows.map((r) => (!inR.has(r[0]) ? chip(RX - z.chip - 6, yR[r[0]], "빠짐", "gone") : fillR.has(r[0]) ? chip(RX - z.chip - 6, yR[r[0]], "NULL +", "fill") : "")).join("")}</svg>`;
}
