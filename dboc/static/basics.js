/* HackNyang DBOC — "DB 기초": the course for people who have never seen a database. Loaded on first use, like explorer.js.
   It only shows files: the lessons (basics/units), what every SQL statement gave when scripts/basics_sql.py ran it (basics/results) and the practice files.
   It never calls the API, reads nothing of the registered servers and runs no SQL. Every number on these pages comes from the result files. */

const BASE = "/static/basics/";
let X = null, INDEX = null;
const e = (v) => X.esc(v);
/* the text of a lesson: everything is escaped first, then **bold** and `code` */
const fmt = (s) => e(s).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
const paras = (a) => (a || []).map((p) => `<p>${fmt(p)}</p>`).join("");

async function load(path) {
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
  INDEX = index;
  const [id, at] = (arg || "").split(":");
  if (!id) return viewContents(v);
  if (id === "lab") return viewLab(v);
  const part = INDEX.parts.find((p) => p.units.some((u) => u.id === id)), unit = part && part.units.find((u) => u.id === id);
  if (!unit || !unit.ready) {
    v.innerHTML = `${X.page("DB 기초", "")}<div class="empty"><b>${unit ? `${e(part.no)} ${e(unit.no)} ${e(unit.title)}: 준비 중입니다` : "없는 단원입니다"}</b><p><a href="#/basics">목차로</a></p></div>`;
    return;
  }
  const [doc, res] = await Promise.all([load(`units/${id}.json`), load(`results/${id}.json`)]);
  viewUnit(v, part, unit, doc, res, at);
}

/* ---------- contents ---------- */
function viewContents(v) {
  const item = (u) => {
    const body = `<span class="b-no">${e(u.no)}</span><span class="b-t"><b>${e(u.title)}</b><span>${e(u.line)}</span></span>`;
    return u.ready ? `<li><a href="#/basics/${u.id}">${body}<span class="b-go" aria-hidden="true">→</span></a></li>` : `<li class="wait"><div>${body}<span class="tag">준비 중</span></div></li>`;
  };
  const first = INDEX.parts.flatMap((p) => p.units.map((u) => [p, u])).find(([, u]) => u.ready), o = INDEX.ops;
  v.innerHTML = `${X.page("DB 기초", "\"데이터베이스가 뭔가\"에서 시작해 \"이 DB가 죽으면 어떻게 하나\"까지 갑니다. 리눅스, 클라우드, 보안을 배우는 사람을 위한 과정입니다.", `<a class="btn ghost" href="#/basics/lab">실습 준비</a>`)}
    <div class="cols even b-parts">${INDEX.parts.map((p) => `<section class="panel flush"><div class="section-head x-pad"><h2><span class="b-part">${e(p.no)}</span> ${e(p.title)}</h2></div>
      <p class="muted small b-line">${e(p.line)}</p><ol class="b-units">${p.units.map(item).join("")}</ol></section>`).join("")}</div>
    <section class="panel b-ops"><div class="section-head"><h2><span class="b-part">${e(o.no)}</span> ${e(o.title)}</h2></div><p class="muted small">${e(o.line)}</p>
      <ol class="b-path">${o.steps.map((s) => `<li><a href="${e(s.href)}"><b>${e(s.title)}</b><span>${e(s.line)}</span><span class="b-to">→ ${e(s.to)}</span></a></li>`).join("")}</ol></section>
    ${nextBox({ href: `#/basics/${first[1].id}`, title: `${first[0].id === "T" ? "이론" : "SQL"} ${first[1].no} ${first[1].title}`, line: "지금 볼 수 있는 첫 단원입니다." })}`;
}
const nextBox = (n) => `<nav class="b-next" aria-label="다음 할 일"><span>다음 할 일</span><a class="btn primary" href="${e(n.href)}">${e(n.title)} →</a><span class="muted">${e(n.line)}</span></nav>`;

/* ---------- practice files ---------- */
function viewLab(v) {
  const L = INDEX.lab, all = INDEX.parts.flatMap((p) => p.units);
  const code = (c) => `<div class="b-code"><button type="button" class="small-btn b-copy">복사</button><pre tabindex="0">${e(c)}</pre></div>`;
  v.innerHTML = `${X.page("실습 준비", "SQL은 이 화면이 아니라 직접 띄운 연습용 MariaDB에서 칩니다.", `<a class="btn ghost" href="#/basics">목차</a>`)}
    <div class="callout bad"><b>일하는 서버(운영 DB)에서 하지 마세요.</b> 지워도 되는 연습용 MariaDB를 따로 띄워서 하세요. 이 과정의 SQL에는 자료를 고치고 지우는 문장이 있습니다.</div>
    <section class="panel"><h2>연습용 MariaDB 띄우기</h2><ol class="b-steps">${L.steps.map((s) => `<li><b>${e(s.title)}</b><p>${fmt(s.text)}</p>${code(s.code)}</li>`).join("")}</ol>
      <p class="muted small">도커 명령은 도커 공식 문서를 읽고 적었고, 이 과정을 만든 컴퓨터에서는 돌려 보지 않았습니다(NOT RUN). 받는 파일은 MariaDB ${e(INDEX.server)}에서 돌려 확인했습니다.</p></section>
    <section class="panel flush"><div class="section-head x-pad"><h2>받는 파일</h2></div><div class="tablewrap"><table class="x-tbl b-files"><thead><tr><th>파일</th><th>하는 일</th><th>멈추는 때와 주의</th></tr></thead><tbody>
      ${L.files.map((f) => `<tr><td class="nowrap"><a class="btn small-btn" href="${BASE}sql/${e(f.name)}" download="${e(f.name)}">받기</a> <code>${e(f.name)}</code></td>
        <td>${f.erases ? `<span class="st bad"><i aria-hidden="true">!</i>지웁니다</span> ` : ""}${fmt(f.does)}</td><td>${fmt(f.stops)}</td></tr>`).join("")}</tbody></table></div></section>
    <section class="panel"><h2>끝난 뒤 치우기</h2><p>${fmt(L.undo.text)}</p>${code(L.undo.code)}</section>
    <div class="b-block">${refsHTML(L.refs)}</div>${nextBox({ href: `#/basics/${all.find((u) => u.ready).id}`, title: `${all.find((u) => u.ready).title}`, line: "자료가 준비되었으면 단원으로 갑니다." })}`;
  bindCopy(v);
}

/* ---------- one unit ---------- */
let RES = null;
function viewUnit(v, part, unit, doc, res, at) {
  RES = res;
  const kind = part.id === "T" ? "이론" : "SQL";
  v.innerHTML = `${X.page(`<span class="b-part">${kind} ${e(unit.no)}</span> ${e(unit.title)}`, `<b>마치면</b> ${fmt(doc.goal)}`, `<a class="btn ghost" href="#/basics">목차</a><a class="btn ghost" href="#/basics/lab">실습 준비</a>`)}
    <p class="b-ran" role="note"><b>미리 돌린 결과</b><span>이 화면의 SQL 결과와 오류는 ${e(res.made)}에 ${e(res.server)} 기본 설정에서 돌려 저장한 것입니다. 지금 실행한 것이 아니고, 등록된 서버와도 관계없습니다.</span><span class="b-hint">화면보다 넓은 표와 그림은 옆으로 밀어서 봅니다.</span></p>
    <div class="b-unit">${doc.blocks.map((b, i) => `<div class="b-block${b.half ? " half" : ""}" data-block="${i}">${BLOCK[b.type](b)}</div>`).join("")}</div>${nextBox(doc.next)}`;
  doc.blocks.forEach((b, i) => { const el = v.querySelector(`[data-block="${i}"]`); if (LIVE[b.type]) LIVE[b.type](el, b, at); });
  bindCopy(v);
}

/* ---------- SQL and what it gave ---------- */
const cell = (x) => (x === null ? `<span class="b-null">NULL</span>` : e(x));
const label = (c) => INDEX.labels[c];
function rowsHTML(st, o = {}) {
  const vary = new Set(st.vary || []);
  if (!st.rows.length) return `<p class="b-out"><b>결과 0줄</b> <span class="muted">남은 줄이 없습니다.</span></p>`;
  return `<div class="tablewrap b-res${st.rows.length > 12 ? " tall" : ""}" tabindex="0" role="group" aria-label="결과 표"><table class="x-tbl"><thead><tr>${st.columns.map((c) => `<th scope="col">${e(c)}${vary.has(c) ? `<span class="b-lab">달라질 수 있음</span>` : o.labels && label(c) ? `<span class="b-lab">${e(label(c))}</span>` : ""}</th>`).join("")}</tr></thead>
    <tbody>${st.rows.map((r) => `<tr${r.includes(null) ? ` class="hasnull"` : ""}>${r.map((x) => `<td>${cell(x)}</td>`).join("")}</tr>`).join("")}</tbody></table></div><p class="b-n">결과 ${st.rows.length}줄</p>`;
}
function outHTML(st, o) {
  if (st.error) return `<div class="b-err"><span class="st bad"><i aria-hidden="true">✕</i>오류 ${st.error.code}</span><code>${e(st.error.message)}</code></div>`;
  if (st.rows) return rowsHTML(st, o);
  return `<p class="b-out"><span class="st good"><i aria-hidden="true">✓</i>${"changed" in st ? `${st.changed}줄이 바뀌었습니다` : "실행되었습니다"}</span></p>`;
}
/* one example: each statement with its own result right under it; `fold` hides the steps that only prepare */
function exHTML(id, fold = []) {
  const steps = RES.examples[id];
  return `<div class="b-ex" data-ex="${e(id)}">${steps.map((st, i) => {
    const body = `<div class="b-code"><button type="button" class="small-btn b-copy">복사</button><pre tabindex="0">${e(st.sql)}</pre></div>${outHTML(st)}`;
    return fold.includes(i) ? `<details class="b-prep"><summary>먼저 임시 표를 만드는 문장 보기</summary>${body}</details>` : body;
  }).join("")}</div>`;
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
const side = (s) => `<div class="b-side"><h3>${e(s.title)}</h3>${s.ex ? exHTML(s.ex) : ""}${s.says ? `<p>${fmt(s.says)}</p>` : ""}${paras(s.text)}</div>`;
const seg = (name, items, on) => `<div class="seg b-seg" role="group" aria-label="${e(name)}">${items.map((t, i) => `<button type="button" data-i="${i}" aria-pressed="${i === on}" class="${i === on ? "on" : ""}">${e(t.label)}</button>`).join("")}</div>`;
const answer = (body) => `<details class="b-ans"><summary>정답 보기</summary><div>${body}</div></details>`;

const BLOCK = {
  text: (b) => panel(b.title, `<div class="b-prose">${paras(b.body)}</div>${b.ex ? rowsHTML(RES.examples[b.ex][0], { labels: true }) : ""}`),
  tabs: (b) => panel(b.title, `${b.lead ? `<p>${fmt(b.lead)}</p>` : ""}<div data-live></div>`),
  norm: (b) => panel(b.title, `<div class="b-rules"><h3>${e(b.rules.title)}</h3><ul>${b.rules.items.map(([r, w]) => `<li><b>${e(r)}</b><span class="muted">${e(w)}</span></li>`).join("")}</ul><p>${fmt(b.rules.note)}</p></div><div data-live></div>`),
  join: (b) => panel(b.title, `<p>${fmt(b.lead)}</p><div data-live></div>`),
  rejoin: (b) => panel(b.title, `${paras(b.body)}<div class="b-two wide"><div class="b-side">${exHTML(b.ex)}</div><div class="b-side"><h3>${e(b.proof.title)}</h3><p>${fmt(b.proof.body)}</p>${exHTML(b.proof.ex, b.proof.fold)}</div></div>`),
  confuse: (b) => panel(b.title, `<div class="b-prose">${paras(b.body)}</div>`, "b-warn"),
  mistake: (b) => panel(b.title, `<div class="b-prose">${paras(b.body)}</div><div class="b-three">${b.cells.map((c) => `<div class="b-side">${exHTML(c.ex)}<p>${fmt(c.says)}</p></div>`).join("")}</div>${paras(b.after)}`, "b-warn"),
  quiz: (b) => panel("확인 문제", `<ol class="b-qs">${b.items.map((q) => `<li>${q.interview ? `<span class="tag">면접에서 이렇게 물으면</span> ` : ""}<b>${fmt(q.q)}</b>${answer(paras(q.a))}</li>`).join("")}</ol>`),
  try: (b) => panel("해 보기", `<ol class="b-qs two">${b.items.map((q) => `<li><b>${fmt(q.q)}</b>${answer(`<p>${fmt(q.a)}</p>${exHTML(q.ex)}`)}</li>`).join("")}</ol>`),
  more: (b) => `<div class="b-more"><h2>보충</h2><div class="b-folds">${b.items.map((m) => fold(m.title, `<div class="b-prose">${paras(m.body)}</div>${m.grid ? gridHTML(m.grid) : ""}${m.ex ? exHTML(m.ex, m.fold) : ""}${`<div class="b-prose">${paras(m.after)}</div>`}${m.ex2 ? exHTML(m.ex2) : ""}`)).join("")}</div></div>`,
  refs: (b) => refsHTML(b.ids),
};
const gridHTML = (g) => `<div class="tablewrap b-res" tabindex="0" role="group" aria-label="설명 표"><table class="x-tbl"><thead><tr>${g.columns.map((c) => `<th scope="col">${e(c)}</th>`).join("")}</tr></thead><tbody>${g.rows.map((r) => `<tr>${r.map((x) => `<td>${cell(x)}</td>`).join("")}</tr>`).join("")}</tbody></table></div><p class="b-n">${e(g.note)}</p>`;
/* where each statement comes from: only pages that were opened and read, the form of the evidence tables of the Explorer */
function refsHTML(ids) {
  return fold(`근거 ${ids.length}개`, `<div class="tablewrap"><table class="x-tbl b-refs"><thead><tr><th>자료</th><th>확인한 것</th><th>확인한 날</th></tr></thead><tbody>${ids.map((id) => { const r = INDEX.refs[id];
    return `<tr><td><a href="${e(r.url)}" target="_blank" rel="noopener noreferrer">${e(r.t)}</a><div class="small muted">${e(r.prod)}</div></td><td>${e(r.checked)}</td><td class="nowrap">${e(r.date)}</td></tr>`; }).join("")}</tbody></table></div>
    <p class="muted small">실제로 열어 읽은 자료만 적었습니다. 링크는 새 탭에서 열립니다.</p>`);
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
  tabs: (el, b) => live(el, b.title, b.tabs, 0, (t) => `<p>${fmt(t.lead)}</p><div class="b-two">${side(t.left)}${side(t.right)}</div>`),
  norm: (el, b, at) => live(el, b.title, b.stages, startAt(b.stages, at), (s) => normHTML(s)),
  join: (el, b, at) => live(el, b.title, b.kinds, startAt(b.kinds, at), (k) => joinHTML(b, k)),
};

/* ---------- normal forms: the tables of one step ---------- */
const DEP = { full: ["키 전체로 정해짐", "✓"], part: ["키의 일부로 정해짐", "!"], via: ["키가 아닌 것을 거쳐 정해짐", "!"] };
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
function normHTML(s) {
  let again = 0, packed = 0;
  const cards = s.tables.map((t) => {
    const st = RES.examples[t.ex][0], rep = repeats(st.columns, st.rows, t.deps);
    again += rep.size;
    st.rows.forEach((r) => r.forEach((x) => { if (many(x)) packed++; }));
    const tag = (c) => `${t.key.includes(c) ? `<span class="b-key">PK</span>` : ""}${(t.fk || []).includes(c) ? `<span class="b-key fk">FK</span>` : ""}`;
    return `<div class="b-card"><h3><code>${e(t.name)}</code>${t.note ? ` <span class="muted small">${e(t.note)}</span>` : ""} <span class="muted small">${st.rows.length}줄</span></h3>
      ${t.deps.length ? `<div class="tablewrap" tabindex="0" role="group" aria-label="무엇이 무엇을 정하나">${depSVG(st.columns, t)}</div>` : `<p class="muted small b-nodep">${many(st.rows[0][3] ?? "") ? "한 칸에 값이 여럿이라 무엇이 무엇을 정하는지 따질 수 없습니다." : "키만 있는 표입니다. 누가 무엇을 듣는지만 적습니다."}</p>`}
      <div class="tablewrap b-res" tabindex="0" role="group" aria-label="${e(t.name)} 표"><table class="x-tbl"><thead><tr>${st.columns.map((c) => `<th scope="col">${tag(c)}${e(c)}<span class="b-lab">${e(label(c) || "")}</span></th>`).join("")}</tr></thead>
        <tbody>${st.rows.map((r, i) => `<tr>${r.map((x, j) => { const k = rep.has(`${i}:${j}`) ? "again" : many(x) ? "packed" : ""; return `<td${k ? ` class="${k}"` : ""}>${cell(x)}${k ? `<span class="b-mark">${k === "again" ? "되풀이" : "여러 값"}</span>` : ""}</td>`; }).join("")}</tr>`).join("")}</tbody></table></div>
      <details class="b-prep"><summary>이 표를 뽑은 SQL</summary>${`<div class="b-code"><button type="button" class="small-btn b-copy">복사</button><pre tabindex="0">${e(st.sql)}</pre></div>`}</details></div>`;
  }).join("");
  const list = (a, none) => (a.length ? `<ul>${a.map((x) => `<li>${fmt(x)}</li>`).join("")}</ul>` : `<p class="muted">${none}</p>`);
  return `<p>${fmt(s.lead)}</p>
    <div class="b-sum"><div><b>표</b> ${s.tables.length}개</div><div><b>되풀이해 적은 칸</b> ${packed ? "아직 셀 수 없음" : `${again}칸`}</div>${packed ? `<div><b>값이 여럿인 칸</b> ${packed}칸</div>` : ""}</div>
    <div class="b-cards n${s.tables.length}">${cards}</div>
    <div class="b-two b-done"><div><h3><span class="st good"><i aria-hidden="true">✓</i>풀린 문제</span></h3>${list(s.solved, "아직 없습니다.")}</div><div><h3><span class="st warn"><i aria-hidden="true">!</i>남은 문제</span></h3>${list(s.left, "없습니다.")}</div></div>`;
}
/* which column decides which: boxes for the columns, one line under them for each rule. The kind is written on the line, not only drawn */
function depSVG(columns, t) {
  const W = 98, GAP = 8, H = 30, x = (c) => columns.indexOf(c) * (W + GAP) + 1, w = columns.length * (W + GAP) - GAP + 2, h = H + t.deps.length * 34 + 8;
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
function joinHTML(b, k) {
  const A = RES.examples[b.left.ex][0], B = RES.examples[b.right.ex][0], res = RES.examples[k.ex][0], p = pairs(res, b.left.key, b.right.key);
  const inL = new Set([...p.both, ...p.onlyL].map((x) => x[0])), inR = new Set([...p.both, ...p.onlyR].map((x) => x[1]));
  const goneL = A.rows.filter((r) => !inL.has(r[0])).length, goneR = B.rows.filter((r) => !inR.has(r[0])).length;
  const gone = [goneL ? `${b.left.what} ${goneL}줄` : "", goneR ? `${b.right.what} ${goneR}줄` : ""].filter(Boolean).join(", ") || "없음", filled = p.onlyL.length + p.onlyR.length;
  return `<p>${fmt(k.says)}</p>
    <div class="b-sum"><div><b>이어진 짝</b> ${p.both.length}</div><div><b>NULL로 채운 줄</b> ${filled}</div><div><b>빠진 줄</b> ${gone}</div><div class="eq"><b>결과</b> ${p.both.length} + ${filled} = ${res.rows.length}줄</div></div>
    <div class="b-join"><div class="tablewrap" tabindex="0" role="group" aria-label="두 표의 이어지는 줄">${joinSVG(b, A, B, p, inL, inR, WIDE)}${joinSVG(b, A, B, p, inL, inR, NARROW)}</div><div>${exHTML(k.ex)}</div></div>`;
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
