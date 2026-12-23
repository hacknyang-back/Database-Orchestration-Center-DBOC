/* HackNyang DBOC — Architecture Explorer & Academy (learning / design screens).
   A self-contained teaching simulator: it never calls a write API and never reads values from the real nodes into a
   diagram. The only API calls are GETs on the design screen ("what do I have to build this with?"), and they are shown
   in a separately labelled "실제 서버" panel. Loaded lazily by app.js with dynamic import(). */
import { REFS, KIND, VM, ARCH, SUPPORT, FAMILIES, LAYERS, REQS, CRITERIA, MYTHS, MISSIONS } from "./arch-data.js";

const BY = Object.fromEntries(ARCH.map((a) => [a.id, a]));
const lid = (l) => l.id || `${l.f}-${l.t}`;
let X; // helpers handed over by app.js: esc, api, page, status, HOST_STATE
const e = (v) => X.esc(v);

/* ---------- data integrity (fails loudly in the browser console so UI checks catch it) ---------- */
(function validate() {
  const errs = [];
  for (const a of ARCH) {
    const ids = new Set(a.nodes.map((n) => n.id)), links = new Set(a.links.map(lid));
    if (links.size !== a.links.length) errs.push(`${a.id}: duplicate link id`);
    for (const l of a.links) if (!ids.has(l.f) || !ids.has(l.t)) errs.push(`${a.id}: link ${lid(l)} → unknown node`);
    for (const g of a.groups || []) for (const m of g.members) if (!ids.has(m)) errs.push(`${a.id}: group ${g.id} → ${m}`);
    if (!SUPPORT[a.support.level]) errs.push(`${a.id}: support level`);
    for (const c of CRITERIA) if (!a.cmp[c[0]]) errs.push(`${a.id}: cmp.${c[0]}`);
    for (const r of REQS) if (!a.fit[r[0]]) errs.push(`${a.id}: fit.${r[0]}`);
    for (const sc of a.scenarios) for (const [i, s] of sc.steps.entries()) {
      for (const k of Object.keys(s.n || {})) if (!ids.has(k)) errs.push(`${a.id}/${sc.id}#${i}: node ${k}`);
      for (const k of Object.keys(s.l || {})) if (!links.has(k)) errs.push(`${a.id}/${sc.id}#${i}: link ${k}`);
      for (const p of s.pk || []) if (!ids.has(p[0]) || !ids.has(p[1])) errs.push(`${a.id}/${sc.id}#${i}: packet ${p[0]}→${p[1]}`);
      for (const k of Object.keys(s.g || {})) if (!(a.groups || []).some((g) => g.id === k)) errs.push(`${a.id}/${sc.id}#${i}: group ${k}`);
      for (const k of Object.keys(s.lb || {})) if (!links.has(k)) errs.push(`${a.id}/${sc.id}#${i}: label ${k}`);
    }
    for (const sc of a.scenarios) if (sc.pol && !(a.policies || []).some((p) => p.id === sc.pol)) errs.push(`${a.id}/${sc.id}: policy ${sc.pol}`);
    for (const p of a.policies || []) {
      for (const k of Object.keys(p.init.n || {})) if (!ids.has(k)) errs.push(`${a.id}/policy ${p.id}: node ${k}`);
      for (const k of [...Object.keys(p.init.l || {}), ...Object.keys(p.init.lb || {})]) if (!links.has(k)) errs.push(`${a.id}/policy ${p.id}: link ${k}`);
    }
    for (const ev of a.evidence || []) {
      if (!KIND[ev[0]]) errs.push(`${a.id}: evidence kind ${ev[0]}`);
      for (const r of ev[2] || []) if (!REFS[r]) errs.push(`${a.id}: ref ${r}`);
    }
    if (!(a.evidence || []).length) errs.push(`${a.id}: no evidence`);
  }
  for (const m of [...MYTHS, ...MISSIONS]) if (!BY[m.arch] || !BY[m.arch].scenarios.some((s) => s.id === m.sc)) errs.push(`link ${m.arch}:${m.sc}`);
  if (errs.length) console.error("arch-data integrity:", errs);
})();

/* ---------- state ---------- */
const ST = { up: ["good", "정상"], down: ["bad", "중단"], lag: ["warn", "지연"], degraded: ["warn", "저하"], fenced: ["bad", "격리"], nonprimary: ["bad", "non-Primary"], joining: ["info", "합류 중"] };
const APPST = { ok: "good", wait: "warn", err: "bad" };
const GL = { good: "✓", warn: "!", bad: "✕", info: "•", none: "" };

/* pol: the routing policy the learner picked (architectures with `policies`); its init is applied before any step */
const policyOf = (a, pid) => (a.policies || []).find((p) => p.id === pid) || (a.policies || [])[0] || null;
function initState(a, pid) {
  const S = {
    nodes: Object.fromEntries(a.nodes.map((n) => [n.id, { st: "up", role: n.role || "", d: n.d || "" }])),
    links: Object.fromEntries(a.links.map((l) => [lid(l), l.init || (l.dim ? "dim" : "on")])),
    lbl: {},
    app: ["ok", "정상"],
    groups: Object.fromEntries((a.groups || []).map((g) => [g.id, g.label])),
  };
  const p = policyOf(a, pid);
  if (p) applyStep(S, p.init);
  return S;
}
function applyStep(S, s) {
  for (const [k, v] of Object.entries(s.n || {})) Object.assign(S.nodes[k], v);
  Object.assign(S.links, s.l || {});
  Object.assign(S.lbl, s.lb || {});
  if (s.app) S.app = s.app;
  Object.assign(S.groups, s.g || {});
}
function stateAt(a, sc, i, pid) {
  const S = initState(a, sc.pol || pid);
  for (let k = 0; k <= i; k++) applyStep(S, sc.steps[k]);
  return S;
}

/* ---------- geometry ---------- */
const tw = (s, px) => [...String(s)].reduce((w, c) => w + (c.charCodeAt(0) > 0x2e80 ? px : c === " " ? px * 0.32 : px * 0.6), 0);
const clip = (s, px, max) => { s = String(s); if (tw(s, px) <= max) return s; while (s.length > 1 && tw(s + "…", px) > max) s = s.slice(0, -1); return s + "…"; };
const clamp = (x, lo, hi) => Math.max(lo, Math.min(hi, x));

/* thumbnail label: what the node IS in this architecture (role first, the host name only where roles repeat) */
function miniLabel(n, s) {
  if (n.mini) return n.mini;
  if (n.k === "app") return "애플리케이션";
  if (n.k === "vip") return "VIP";
  if (n.k === "proxy") return /haproxy/i.test(n.name) ? "HAProxy" : /proxysql/i.test(n.name) ? "ProxySQL" : n.name;
  if (n.k === "backup") return n.name;
  const r = String(s.role || "").split(" · ")[0].replace(/\s*\((.+)\)$/, " · $1");
  return !r || /^Synced/.test(r) ? n.name : r;
}
/* can this DB node take writes right now? (Primary/Active/Master, or a Synced Galera member) — drawn with a filled tint */
const writable = (n, s) => n.k === "db" && !["down", "fenced", "nonprimary"].includes(s.st) && /Primary|Active|Synced|Standalone|writer/.test(s.role || "") && !/non-Primary|Replica|Standby|Passive|격리/.test(s.role || "");
const MPX = 30;
function nodeGeo(n, s, mini) {
  if (mini) {
    const t = miniLabel(n, s);
    return { x: n.x, y: n.y, w: Math.max(tw(t, MPX) + 40, n.k === "vip" ? 90 : 130), h: n.k === "vip" ? 46 : 60, t };
  }
  if (n.k === "vip") return { x: n.x, y: n.y, w: tw(n.name, 12.5) + 30, h: 30 };
  if (n.k === "app") return { x: n.x, y: n.y, w: 250, h: 50 };
  const badge = ST[s.st] ? ST[s.st][1] : "";
  const w = clamp(Math.max(tw(n.name, 15) + tw(badge, 12) + 44, tw(s.role, 13) + 26, tw(s.d, 12.5) + 26), 164, 232);
  return { x: n.x, y: n.y, w, h: 70 };
}
function border(g, tx, ty) {
  const dx = tx - g.x, dy = ty - g.y;
  if (!dx && !dy) return { x: g.x, y: g.y };
  const s = Math.min(dx ? g.w / 2 / Math.abs(dx) : Infinity, dy ? g.h / 2 / Math.abs(dy) : Infinity);
  return { x: g.x + dx * s, y: g.y + dy * s };
}
function seg(G, f, t, off = 0) {
  const a = G[f], b = G[t];
  let p = border(a, b.x, b.y), q = border(b, a.x, a.y);
  if (off) { const dx = q.x - p.x, dy = q.y - p.y, L = Math.hypot(dx, dy) || 1, ox = (-dy / L) * off, oy = (dx / L) * off; p = { x: p.x + ox, y: p.y + oy }; q = { x: q.x + ox, y: q.y + oy }; }
  return [p, q];
}

/* ---------- renderer: whole diagram as an SVG string (CSP-safe: attributes + classes only) ---------- */
let UID = 0;
function stage(a, S, o = {}) {
  const uid = `x${++UID}`, G = {};
  const mini = !!o.mini;
  for (const n of a.nodes) G[n.id] = nodeGeo(n, S.nodes[n.id], mini);
  const vis = o.layers ? (l) => l.layers.some((x) => o.layers.has(x)) : () => true;
  const pairs = new Set(a.links.filter((l) => l.k !== "group").map((l) => `${l.f}>${l.t}`));
  let bottom = 0;
  for (const g of Object.values(G)) bottom = Math.max(bottom, g.y + g.h / 2);
  // groups (Galera boundary, sites, reader hostgroup): one box instead of a mesh of arrows
  const groups = (a.groups || []).map((g) => {
    const m = g.members.map((id) => G[id]);
    const x0 = Math.min(...m.map((q) => q.x - q.w / 2)) - 18, x1 = Math.max(...m.map((q) => q.x + q.w / 2)) + 18;
    const y0 = Math.min(...m.map((q) => q.y - q.h / 2)) - 30, y1 = Math.max(...m.map((q) => q.y + q.h / 2)) + 16;
    bottom = Math.max(bottom, y1);
    const lbl = S.groups[g.id] || g.label, bad = /non-Primary|정지/.test(lbl);
    if (mini) { const gy0 = y0 + 14, gy1 = y1 + 26; bottom = Math.max(bottom, gy1); return `<g class="x-group"><rect x="${x0}" y="${gy0}" width="${x1 - x0}" height="${gy1 - gy0}" rx="16"/><text class="x-mgroup" x="${x0 + 14}" y="${gy1 - 10}">${e(clip(String(lbl).split(" · ")[0], 22, x1 - x0 - 24))}</text></g>`; }
    return `<g class="x-group${bad ? " bad" : ""}"><rect x="${x0}" y="${y0}" width="${x1 - x0}" height="${y1 - y0}" rx="14"/><text x="${x0 + 12}" y="${y0 + 19}">${bad ? "✕ " : ""}${e(lbl)}</text></g>`;
  }).join("");
  const H = Math.ceil(bottom + 14);
  const marks = ["client", "repl", "vip", "proxy", "backup", "hb", "lag", "broken"].map((c) =>
    `<marker id="${uid}-${c}" class="x-arr ${c}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="9" markerHeight="9" markerUnits="userSpaceOnUse" orient="auto"><path d="M0,0 L10,5 L0,10 z"/></marker>`).join("");
  const links = a.links.map((l) => {
    const st = S.links[lid(l)] || "on", grp = l.k === "group";
    const off = !grp && pairs.has(`${l.t}>${l.f}`) ? 7 : 0;
    const [p, q] = seg(G, l.f, l.t, off);
    const mk = grp || st === "off" ? "" : ` marker-end="url(#${uid}-${st === "lag" || st === "broken" ? st : l.k})"`;
    const mx = (p.x + q.x) / 2, my = (p.y + q.y) / 2;
    const dx = q.x - p.x, dy = q.y - p.y, L = Math.hypot(dx, dy) || 1;
    let nx = (-dy / L) * 10, ny = (dx / L) * 10;
    if (ny > 0 || (Math.abs(ny) < 0.5 && nx < 0)) { nx = -nx; ny = -ny; } // label above / right of the line
    const lt = (S.lbl || {})[lid(l)] ?? l.label;
    const label = lt && st !== "off" && !grp && !mini ? `<text class="x-elabel" x="${(mx + nx * (off ? 1.6 : 1)).toFixed(1)}" y="${(my + ny * (off ? 1.6 : 1) + 4).toFixed(1)}" text-anchor="middle">${e(lt)}</text>` : "";
    const brk = st === "broken" ? `<text class="x-brk" x="${mx}" y="${my + 5}" text-anchor="middle">✕</text>` : "";
    return `<g class="x-link k-${l.k} ls-${st}${vis(l) ? "" : " lf"}"><line x1="${p.x.toFixed(1)}" y1="${p.y.toFixed(1)}" x2="${q.x.toFixed(1)}" y2="${q.y.toFixed(1)}"${mk}/>${label}${brk}</g>`;
  }).join("");
  const nodes = a.nodes.map((n) => {
    const s = S.nodes[n.id], g = G[n.id], x0 = g.x - g.w / 2, y0 = g.y - g.h / 2;
    const wcls = writable(n, s) ? " w" : "";
    if (mini) return `<g class="x-node k-${n.k}${wcls}"><rect x="${x0}" y="${y0}" width="${g.w}" height="${g.h}" rx="${n.k === "vip" ? 23 : n.k === "backup" ? 6 : 12}"/><text class="x-mlabel" x="${g.x}" y="${g.y + MPX * 0.36}" text-anchor="middle">${e(g.t)}</text></g>`;
    const tog = o.toggle && o.toggle.includes(n.id);
    const attrs = `data-node="${n.id}" tabindex="0" role="button" aria-label="${e(`${n.name} ${s.role} ${ST[s.st] ? ST[s.st][1] : ""}${tog ? " — 눌러서 장애/복구 전환" : " — 설명 보기"}`)}"`;
    const sel = o.sel === n.id ? " sel" : "";
    const title = `<title>${e(`${n.name} · ${s.role}${s.d ? " · " + s.d : ""}`)}</title>`;
    if (n.k === "vip") return `<g class="x-node k-vip${sel}" ${attrs}>${title}<rect x="${x0}" y="${y0}" width="${g.w}" height="${g.h}" rx="15"/><text class="x-name sm" x="${g.x}" y="${g.y + 4.5}" text-anchor="middle">${e(n.name)}</text></g>`;
    if (n.k === "app") {
      const [as, at] = S.app, c = APPST[as];
      return `<g class="x-node k-app s-${c}${sel}" ${attrs}>${title}<rect x="${x0}" y="${y0}" width="${g.w}" height="${g.h}" rx="10"/><text class="x-name" x="${x0 + 14}" y="${y0 + 20}">${e(n.name)}</text><text class="x-app ${c}" x="${x0 + 14}" y="${y0 + 39}">${GL[c]} ${e(clip(at, 11.5, g.w - 40))}</text></g>`;
    }
    const [c, word] = ST[s.st] || ["none", ""];
    const role = s.st === "down" && /^Synced/.test(s.role) ? "클러스터에서 빠짐" : s.role;
    return `<g class="x-node k-${n.k} s-${s.st}${wcls}${tog ? " tog" : ""}${sel}" ${attrs}>${title}<rect x="${x0}" y="${y0}" width="${g.w}" height="${g.h}" rx="${n.k === "backup" ? 4 : 10}"/>
      <text class="x-name" x="${x0 + 12}" y="${y0 + 21}">${e(n.name)}</text><text class="x-st ${c}" x="${x0 + g.w - 10}" y="${y0 + 21}" text-anchor="end">${GL[c]} ${e(word)}</text>
      <text class="x-role" x="${x0 + 12}" y="${y0 + 40}">${e(clip(role, 13, g.w - 22))}</text><text class="x-data" x="${x0 + 12}" y="${y0 + 58}">${e(clip(s.d, 12.5, g.w - 22))}</text></g>`;
  }).join("");
  const desc = `${a.name} 구성도: ${a.nodes.map((n) => `${n.name}(${S.nodes[n.id].role}, ${ST[S.nodes[n.id].st] ? ST[S.nodes[n.id].st][1] : S.app[1]})`).join(", ")}`;
  let vb = `0 0 800 ${H}`;
  if (mini) { // crop to the drawing so the thumbnail is as large as the card allows
    const xs = Object.values(G), gx = (a.groups || []).map((g) => g.members.map((id) => G[id]));
    const x0 = Math.min(...xs.map((q) => q.x - q.w / 2), ...gx.flat().map((q) => q.x - q.w / 2 - 18)) - 12;
    const x1 = Math.max(...xs.map((q) => q.x + q.w / 2), ...gx.flat().map((q) => q.x + q.w / 2 + 18)) + 12;
    const y0 = Math.min(...xs.map((q) => q.y - q.h / 2), ...gx.flat().map((q) => q.y - q.h / 2 - 16)) - 10;
    vb = `${x0.toFixed(0)} ${y0.toFixed(0)} ${(x1 - x0).toFixed(0)} ${(H - y0).toFixed(0)}`;
  }
  return { G, H, svg: `<svg class="x-stage${mini ? " x-mini" : ""}" viewBox="${vb}" role="img" aria-label="${e(desc)}"><defs>${marks}</defs>${groups}<g>${links}</g><g>${nodes}</g><g class="x-pk"></g></svg>` };
}

/* ---------- packets: requestAnimationFrame along straight node-to-node segments, one wave after another ---------- */
const reduced = () => window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
const NS = "http://www.w3.org/2000/svg";
function svgEl(tag, attrs, text) { const el = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v); if (text != null) el.textContent = text; return el; }
function packetKind(a, f, t, flag) {
  if (flag) return "err";
  const l = a.links.find((x) => (x.f === f && x.t === t) || (x.f === t && x.t === f));
  return l && (l.k === "repl" || l.k === "group") ? "repl" : l && l.k === "backup" ? "backup" : "req";
}
/* Returns a cancel function. done() fires after the last wave (or at once with reduced motion). */
function animate(svg, a, G, pk, speed, done) {
  const layer = svg.querySelector(".x-pk");
  if (!pk || !pk.length) { done && done(); return () => {}; }
  if (reduced()) { // no motion: draw each message once, at the middle of its path, with its direction
    for (const [f, t, label, , flag] of pk) {
      const [p, q] = seg(G, f, t), mx = (p.x + q.x) / 2, my = (p.y + q.y) / 2;
      const g = svgEl("g", { class: `x-packet ${packetKind(a, f, t, flag)} still` });
      g.append(svgEl("circle", { cx: mx, cy: my, r: 5 }), svgEl("text", { x: mx + 9, y: my - 7 }, `${q.x >= p.x ? "→" : "←"} ${label}`));
      layer.append(g);
    }
    done && done(); return () => {};
  }
  const waves = [...new Set(pk.map((p) => p[3] || 0))].sort((x, y) => x - y);
  let stop = false, raf = 0;
  const runWave = (wi) => {
    if (stop || !svg.isConnected) return;
    if (wi >= waves.length) { done && done(); return; }
    const items = pk.filter((p) => (p[3] || 0) === waves[wi]).map(([f, t, label, , flag]) => {
      const [p, q] = seg(G, f, t);
      const g = svgEl("g", { class: `x-packet ${packetKind(a, f, t, flag)}` });
      g.append(svgEl("circle", { cx: 0, cy: 0, r: 5.5 }), svgEl("text", { x: 9, y: -8 }, label));
      layer.append(g);
      return { g, p, q, stopAt: flag === "x" ? 0.62 : 1 };
    });
    const t0 = performance.now(), dur = 950 / speed;
    const frame = (now) => {
      if (stop || !svg.isConnected) return;
      const k = Math.min(1, (now - t0) / dur), ease = k < 0.5 ? 2 * k * k : 1 - (-2 * k + 2) ** 2 / 2;
      for (const it of items) {
        const m = Math.min(ease, it.stopAt);
        it.g.setAttribute("transform", `translate(${(it.p.x + (it.q.x - it.p.x) * m).toFixed(1)},${(it.p.y + (it.q.y - it.p.y) * m).toFixed(1)})`);
        if (it.stopAt < 1 && ease >= it.stopAt && !it.g.classList.contains("dead")) { it.g.classList.add("dead"); it.g.querySelector("text").textContent += " ✕"; }
      }
      if (k < 1) raf = requestAnimationFrame(frame);
      else setTimeout(() => { items.forEach((it) => !it.g.classList.contains("dead") && it.g.remove()); runWave(wi + 1); }, 160 / speed);
    };
    raf = requestAnimationFrame(frame);
  };
  runWave(0);
  return () => { stop = true; cancelAnimationFrame(raf); };
}

/* ---------- line legend: the diagram's vocabulary, drawn with the same classes as the stage ---------- */
const LEGEND = [["client", "on", "요청 (앱·프록시)"], ["repl", "on", "복제·동기화"], ["vip", "on", "VIP 바인딩"], ["backup", "on", "백업·복원"], ["hb", "on", "하트비트(VRRP)"],
  ["client", "dim", "대기 경로 (backup 등)"], ["client", "lag", "지연"], ["client", "broken", "끊김·장애"], ["client", "off", "사용 안 함"]];
function legendHTML(a) {
  const kinds = new Set(a.links.map((l) => l.k));
  const show = LEGEND.filter(([k, st]) => st !== "on" || kinds.has(k) || (k === "client" && kinds.has("proxy")));
  return `<ul class="x-lgd" aria-label="선 모양 설명">${show.map(([k, st, t]) => `<li><svg viewBox="0 0 36 10" aria-hidden="true"><g class="x-link k-${k} ls-${st}"><line x1="2" y1="5" x2="34" y2="5"/></g></svg>${e(t)}</li>`).join("")}
    <li><span class="x-lgd-pk" aria-hidden="true"></span>움직이는 점 = 이번 단계의 요청·응답·복제 메시지</li></ul>`;
}

/* ---------- shared fragments ---------- */
const badge = (a, big) => { const s = SUPPORT[a.support.level]; return `<span class="st ${s.cls}${big ? " big" : ""} x-sup x-sup-${a.support.level}"><i aria-hidden="true">${s.glyph}</i>${e(s.label)}</span>`; };
const SIMNOTE = `<div class="x-simbar" role="note"><b>학습용 시뮬레이션</b><span>실제 서버와 연결되지 않습니다 · 노드 이름과 값은 예시입니다 · 실제 상태는 <a href="#/topology">클러스터</a>·<a href="#/monitor">모니터</a>(실측)에서 봅니다 · 애니메이션의 단계 순서와 데이터 전달 경로는 공식 동작과 전수 대조하기 전입니다(후속 감수 예정)</span></div>`;
const fam = (id) => (FAMILIES.find((f) => f[0] === id) || [id, id])[1];
const pill = (lv) => ({ good: "good", warn: "warn", bad: "bad", info: "info" }[lv] || "info");
const FITW = { y: ["good", "✓", "충족"], p: ["warn", "◐", "조건부"], n: ["none", "✕", "아님"] };

export function flowStrip(cur) {
  const F = [["explore", "탐색", "#/explore", "구성 둘러보기"], ["learn", "학습", "#/academy", "원리·과제·용어"], ["compare", "비교", "#/compare", "공통 기준 비교"],
    ["design", "설계", "#/design", "요구사항·역할 검토"], ["deploy", "구축", "#/deploy", "지원 구성만"], ["verify", "검증", "#/topology", "실측 상태"], ["operate", "운영", "#/overview", "관측·작업·백업"]];
  return `<ol class="x-flow" aria-label="Explore → Learn → Compare → Design → Deploy → Verify → Operate">${F.map(([k, l, h, d]) => `<li class="${k === cur ? "on" : ""}${["deploy", "verify", "operate"].includes(k) ? " real" : ""}"><a href="${h}"><b>${l}</b><span>${d}</span></a></li>`).join("")}</ol>`;
}

/* ======================================================================
   Catalog
   ====================================================================== */
export async function viewExplore(v, arg, helpers) {
  X = helpers;
  if (arg) return viewDetail(v, arg);
  const groups = FAMILIES.map(([fid, fl]) => {
    const list = ARCH.filter((a) => a.fam === fid);
    return `<section class="x-fam"><h2>${e(fl)}</h2><div class="x-cards">${list.map((a) => `
      <a class="x-card" href="#/explore/${a.id}" data-arch="${a.id}">
        <div class="x-thumb" aria-hidden="true">${stage(a, initState(a), { mini: true }).svg}</div>
        <div class="x-card-b"><div class="x-card-h"><b>${e(a.name)}</b>${badge(a)}</div>
        <p>${e(a.tagline)}</p>
        <dl><dt>해결</dt><dd>${e(a.solves)}</dd><dt>새 제약</dt><dd>${e(a.costs)}</dd></dl>
        ${evidenceChips(a)}</div></a>`).join("")}</div></section>`;
  }).join("");
  const n = (lv) => ARCH.filter((a) => a.support.level === lv).length;
  v.innerHTML = `${X.page("아키텍처 탐색", "MariaDB 고가용성·복제·접속 계층 구성을 그림과 단계별 시뮬레이션으로 살펴봅니다. 어느 구성도 정답이 아닙니다 — 각 구성이 해결하는 것과 새로 생기는 제약을 함께 봅니다.")}
    ${flowStrip("explore")}
    <section class="panel x-legend"><h3>DBOC 지원 구분</h3><ul class="plain">
      ${Object.entries(SUPPORT).map(([k, s]) => `<li><span class="st ${s.cls} x-sup x-sup-${k}"><i aria-hidden="true">${s.glyph}</i>${e(s.label)}</span> <b class="num">${n(k)}</b>개 — ${e(s.note)}</li>`).join("")}
    </ul><p class="muted small">학습·설계 전용 구성도 구조·동작·장애를 끝까지 살펴볼 수 있지만, 구축 버튼은 없습니다. 시뮬레이션은 브라우저 안에서만 동작하고 실제 MariaDB를 바꾸지 않습니다.</p></section>
    <p class="x-thumbkey small"><span class="x-key-w" aria-hidden="true"></span>파랑으로 채운 상자 = 쓰기를 받을 수 있는 DB 노드 <span class="x-key-r" aria-hidden="true"></span>빈 상자 = 읽기 전용·대기 노드 <span class="x-key-p" aria-hidden="true"></span>점선 상자 = 프록시 · 선은 요청(회색)·복제(파랑)</p>
    ${groups}`;
}
/* how each architecture's explanation is backed: counts of evidence kinds (principle / policy / measured …) */
function evidenceChips(a) {
  const ev = a.evidence || [], c = (k) => ev.filter((x) => x[0] === k).length;
  const refs = new Set(ev.flatMap((x) => x[2] || [])).size, vm = ev.filter((x) => x[3] === "y").length;
  return `<p class="x-evc"><span title="공식 문서로 확인한 기술 원리">원리 ${c("P")}</span><span title="운영자가 고르는 정책">정책 ${c("O")}</span><span title="공식 문서">문서 ${refs}</span><span class="${vm ? "vm" : ""}" title="DBOC가 실제 VM에서 확인">실측 ${vm}</span></p>`;
}

/* ======================================================================
   Detail: scenario player, free lab, learning, compare/design summary
   ====================================================================== */
const TABS = [["sc", "동작 시나리오"], ["lab", "직접 실험"], ["learn", "원리·근거"], ["plan", "비교·설계"]];
const first = (t) => { const m = String(t).match(/^.*?(?:니다|다)\.(?=\s|$)/); return m ? m[0] : String(t); };
function glanceHTML(a) {
  const c = a.cmp, ev = a.evidence || [];
  const pol = a.policies ? `<div class="x-gpol">${a.policies.map((p) => `<button type="button" class="chip" data-go-pol="${p.id}">${e(p.name)}</button>`).join("")}</div><p class="small muted">모두 유효한 선택 — 눌러서 이 정책의 동작을 봅니다.</p>`
    : `<p>${e((ev.find((x) => x[0] === "O") || ev.find((x) => x[0] === "E") || ["", "—"])[1])}</p>${/^galera-(3|vip)$/.test(a.id) ? `<p class="small"><a href="#/explore/galera-haproxy">프록시 정책 4종을 직접 바꿔 보며 비교하기 (Galera + HAProxy)</a></p>` : ""}`;
  const cell = (cls, k, tag, body) => `<div class="x-sc x-g ${cls}"><span class="x-k">${k}${tag ? ` <span class="x-gt ${tag[0]}">${tag[1]}</span>` : ""}</span>${body}</div>`;
  return `<div class="x-glance">
    ${cell("g-solve", "해결하는 것", null, `<p>${e(a.solves)}</p>`)}
    ${cell("g-cost", "새로 생기는 제약", null, `<p>${e(a.costs)}</p>`)}
    ${cell("g-flow", "데이터 흐름 — 쓰기·읽기", null, `<p><b>${e(c.rw)}</b></p><p class="small muted">${e(c.sync)}</p>`)}
    ${cell("g-prin", "기술 원리", ["info", "원리"], `<p>${e(first(a.learn.concept[0]))}</p>`)}
    ${cell("g-fail", "장애가 나면", null, `<p>${e(c.avail)}</p><p class="small muted">전환: ${e(c.failover)}</p>`)}
    ${cell("g-pol", "운영자가 고르는 것", ["warn", "운영 정책"], pol)}
  </div>`;
}
function evidenceBar(a) {
  const ev = a.evidence || [];
  const kinds = Object.entries(KIND).map(([k, [cls, l]]) => [k, cls, l, ev.filter((x) => x[0] === k).length]).filter((x) => x[3]);
  const refs = new Set(ev.flatMap((x) => x[2] || [])).size;
  return `<div class="x-evbar"><span class="x-k">이 화면 설명의 근거</span>${kinds.map(([k, cls, l, n]) => `<span class="st ${cls}">${e(l)} ${n}</span>`).join("")}<span class="muted small">공식 문서 ${refs}건 대조</span><button type="button" class="btn ghost sm" data-go-evid>근거표 보기</button></div>`;
}
function viewDetail(v, arg) {
  const [id, scid, tabArg] = arg.split(":");
  const a = BY[id];
  if (!a) { v.innerHTML = `<div class="callout bad">알 수 없는 아키텍처: ${e(id)}</div><p><a href="#/explore">아키텍처 목록</a></p>`; return; }
  const sc0 = a.scenarios.find((s) => s.id === scid) || a.scenarios[0];
  const st = { tab: tabArg || (scid === "lab" ? "lab" : "sc"), sc: sc0, pol: sc0.pol || (a.policies ? a.policies[0].id : null), step: 0, playing: false, speed: 1, layers: new Set(LAYERS.map((l) => l[0])), sel: null, down: new Set(), labNote: null, labS: null };
  const scList = () => a.scenarios.filter((s) => !s.pol || s.pol === st.pol);
  if (scid === "lab" || scid === "learn" || scid === "plan") st.tab = scid;
  const sup = SUPPORT[a.support.level];
  v.innerHTML = `${X.page(`${e(a.name)} <span class="x-en">${e(a.en)}</span>`, e(a.tagline), `<a class="btn ghost" href="#/explore">목록</a><a class="btn ghost" href="#/compare/${a.id}">비교</a><a class="btn ghost" href="#/design/${a.id}">설계</a>`)}
    <div class="x-head">
      ${glanceHTML(a)}
      <div class="x-sc x-supbox x-supbox-${a.support.level}" data-support="${a.support.level}"><span class="x-k">DBOC 지원</span><p>${badge(a, true)} <span class="muted small">${e(a.support.phase)}</span></p><p class="small">${e(a.support.detail)}</p>
        ${a.support.route ? `<p><a class="btn" href="${a.support.route}" data-real-link>${a.support.level === "deploy" ? "실제 서버에서 구축·운영" : "실제 기능 열기"}</a> <span class="faint small">실제 서버 화면으로 이동</span></p>` : `<p class="faint small">${e(sup.note)}</p>`}</div>
    </div>
    ${evidenceBar(a)}
    <div class="tabs" role="tablist">${TABS.map(([k, l]) => `<button role="tab" data-tab="${k}">${l}</button>`).join("")}</div>
    <div id="xbody"></div>`;
  const body = v.querySelector("#xbody");
  let cancel = () => {}, playTimer = 0;
  const stopPlay = () => { st.playing = false; clearTimeout(playTimer); };
  const syncHash = () => { const h = `#/explore/${a.id}${st.tab === "sc" ? (st.sc !== a.scenarios[0] ? ":" + st.sc.id : "") : ":" + st.tab}`; if (location.hash !== h) history.replaceState(null, "", h); };

  const draw = () => {
    cancel(); stopPlay();
    v.querySelectorAll("[data-tab]").forEach((b) => { b.classList.toggle("on", b.dataset.tab === st.tab); b.setAttribute("aria-selected", b.dataset.tab === st.tab); });
    syncHash();
    if (st.tab === "sc") drawScenario();
    else if (st.tab === "lab") drawLab();
    else if (st.tab === "learn") body.innerHTML = learnHTML(a);
    else body.innerHTML = planHTML(a);
  };
  v.querySelectorAll("[data-tab]").forEach((b) => b.addEventListener("click", () => { st.tab = b.dataset.tab; draw(); }));
  v.querySelectorAll("[data-go-evid]").forEach((b) => b.addEventListener("click", () => { st.tab = "learn"; draw(); const t = body.querySelector("#evidence"); if (t) t.scrollIntoView({ behavior: reduced() ? "auto" : "smooth" }); }));
  v.querySelectorAll("[data-go-pol]").forEach((b) => b.addEventListener("click", () => { st.pol = b.dataset.goPol; st.tab = "sc"; if (st.sc.pol && st.sc.pol !== st.pol) st.sc = a.scenarios.find((x) => x.pol === st.pol) || a.scenarios[0]; st.step = 0; draw(); body.scrollIntoView({ behavior: reduced() ? "auto" : "smooth" }); }));

  const layerChips = () => `<div class="filters x-layers" role="group" aria-label="표시할 경로">${LAYERS.map(([k, l]) => `<button type="button" class="${st.layers.has(k) ? "on" : ""}" data-layer="${k}" aria-pressed="${st.layers.has(k)}">${l}</button>`).join("")}</div>`;
  const bindLayers = (redraw) => body.querySelectorAll("[data-layer]").forEach((b) => b.addEventListener("click", () => { const k = b.dataset.layer; st.layers.has(k) ? st.layers.delete(k) : st.layers.add(k); redraw(); }));
  const nodeInfo = (nid, S) => { const n = a.nodes.find((x) => x.id === nid); if (!n) return ""; const s = S.nodes[nid];
    return `<div class="x-info"><b>${e(n.name)}</b> <span class="muted">${e(s.role)}</span>${s.d ? ` <span class="faint small">${e(s.d)}</span>` : ""}<p>${e(n.info || "")}</p></div>`; };

  /* ----- routing policy chooser (only for architectures that define policies) ----- */
  function policyBox() {
    if (!a.policies) return "";
    const p = policyOf(a, st.pol);
    return `<section class="x-pol" aria-label="운영 정책 선택"><div class="x-pol-h"><span class="x-k">운영 정책 (운영자 선택 — 기술 요구사항 아님)</span>
      <div class="filters" role="radiogroup" aria-label="운영 정책">${a.policies.map((q) => `<button type="button" role="radio" data-pol="${q.id}" aria-checked="${q.id === p.id}" class="${q.id === p.id ? "on" : ""}">${e(q.name)}<small>${e(q.short)}</small></button>`).join("")}</div></div>
      <div class="x-pol-b"><dl class="x-pol-dl"><dt>쓰기</dt><dd>${e(p.writes)}</dd><dt>읽기</dt><dd>${e(p.reads)}</dd><dt>충돌</dt><dd>${e(p.conflict)}</dd><dt>노드 장애</dt><dd>${e(p.fail)}</dd><dt>복귀</dt><dd>${e(p.back)}</dd><dt>맞는 경우</dt><dd>${e(p.fit)}</dd></dl>
        <div><p class="small">${e(p.note)}</p><details><summary class="small">설정 예시 (개념)</summary><pre>${e(p.cfg)}</pre></details></div></div></section>`;
  }
  function bindPolicy(redraw) {
    body.querySelectorAll("[data-pol]").forEach((b) => b.addEventListener("click", () => { if (st.pol === b.dataset.pol) return; st.pol = b.dataset.pol; redraw(); }));
  }

  /* ----- scenario player ----- */
  function drawScenario() {
    const sc = st.sc, steps = sc.steps;
    body.innerHTML = `${policyBox()}<div class="filters x-scs" role="group" aria-label="시나리오">${scList().map((s) => `<button type="button" data-sc="${s.id}" class="${s === sc ? "on" : ""}${s.pol ? " pol" : ""}" aria-pressed="${s === sc}">${e(s.title)}</button>`).join("")}</div>
      <p class="x-goal"><span class="x-k">이 시나리오에서 볼 것</span> ${e(sc.goal)}</p>
      <div class="x-play">
        <div class="x-stagewrap">${SIMNOTE}<div id="xstage"></div>${layerChips()}${legendHTML(a)}<div id="xinfo"></div></div>
        <aside class="x-steps">
          <div class="x-ctl" role="group" aria-label="재생 제어">
            <button type="button" data-c="first" title="처음으로" aria-label="처음으로">처음</button>
            <button type="button" data-c="prev" title="이전 단계" aria-label="이전 단계">◀</button>
            <button type="button" class="primary" data-c="play" aria-label="자동 재생">▶ 재생</button>
            <button type="button" data-c="next" title="다음 단계" aria-label="다음 단계">▶</button>
            <button type="button" data-c="replay" title="이 단계 다시 보기" aria-label="이 단계 다시 보기">↻</button>
            <label class="inl small">속도 <select data-c="speed"><option value="0.5">0.5×</option><option value="1" selected>1×</option><option value="2">2×</option></select></label>
          </div>
          <div class="x-now" aria-live="polite" id="xnow"></div>
          <ol class="x-list">${steps.map((s, i) => `<li><button type="button" data-step="${i}">${e(s.t)}</button></li>`).join("")}</ol>
        </aside>
      </div>`;
    body.querySelector('[data-c="speed"]').value = String(st.speed);
    body.querySelectorAll("[data-sc]").forEach((b) => b.addEventListener("click", () => { st.sc = a.scenarios.find((s) => s.id === b.dataset.sc); st.step = 0; st.sel = null; draw(); }));
    bindPolicy(() => { if (st.sc.pol && st.sc.pol !== st.pol) st.sc = scList()[0]; st.step = 0; st.sel = null; draw(); });
    body.querySelectorAll("[data-step]").forEach((b) => b.addEventListener("click", () => { stopPlay(); go(+b.dataset.step, true); }));
    const C = (k) => body.querySelector(`[data-c="${k}"]`);
    C("first").addEventListener("click", () => { stopPlay(); go(0, true); });
    C("prev").addEventListener("click", () => { stopPlay(); go(Math.max(0, st.step - 1), false); });
    C("next").addEventListener("click", () => { stopPlay(); go(Math.min(steps.length - 1, st.step + 1), true); });
    C("replay").addEventListener("click", () => { stopPlay(); go(st.step, true); });
    C("speed").addEventListener("change", (ev) => { st.speed = +ev.target.value; });
    C("play").addEventListener("click", () => {
      if (st.playing) { stopPlay(); paintPlay(); return; }
      st.playing = true; paintPlay();
      if (st.step >= steps.length - 1) go(0, true, autoNext); else go(st.step + 1, true, autoNext);
    });
    bindLayers(() => render(st.step, false));
    go(st.step, true);
  }
  function paintPlay() { const b = body.querySelector('[data-c="play"]'); if (b) { b.textContent = st.playing ? "❚❚ 일시정지" : "▶ 재생"; b.setAttribute("aria-label", st.playing ? "일시정지" : "자동 재생"); } }
  function autoNext() {
    if (!st.playing) return;
    const steps = st.sc.steps;
    if (st.step >= steps.length - 1) { stopPlay(); paintPlay(); return; }
    const words = (steps[st.step].d || "").length;
    playTimer = setTimeout(() => { if (st.playing && v.isConnected) go(st.step + 1, true, autoNext); }, (1400 + words * 28) / st.speed);
  }
  /* animate=true: show the previous state with this step's link changes, run the packets, then the full new state */
  function go(i, anim, after) {
    cancel(); st.step = i;
    const sc = st.sc, s = sc.steps[i];
    const prev = i > 0 ? stateAt(a, sc, i - 1, st.pol) : initState(a, sc.pol || st.pol), next = stateAt(a, sc, i, st.pol);
    const mid = { ...prev, links: next.links, nodes: Object.fromEntries(Object.entries(prev.nodes).map(([k, n]) => [k, { ...n, st: next.nodes[k].st }])) };
    const runPk = anim && s.pk && s.pk.length;
    render(i, false, runPk ? mid : next);
    const nowEl = body.querySelector("#xnow");
    nowEl.innerHTML = `<div class="x-stepno num">${i + 1} / ${sc.steps.length}</div><h3>${e(s.t)}</h3><div class="callout ${pill(s.lv)} x-desc"><p>${e(s.d)}</p></div>
      ${next.app ? `<p class="small"><span class="x-k">애플리케이션</span> <span class="st ${APPST[next.app[0]]}"><i aria-hidden="true">${GL[APPST[next.app[0]]]}</i>${e(next.app[1])}</span></p>` : ""}
      ${s.sql ? `<div class="x-sql"><span class="x-k">명령·상태 확인 (예시)</span><pre>${e(s.sql)}</pre></div>` : ""}`;
    body.querySelectorAll("[data-step]").forEach((b, k) => { b.classList.toggle("on", k === i); b.classList.toggle("done", k < i); b.setAttribute("aria-current", k === i ? "step" : "false"); });
    body.querySelector('[data-c="prev"]').disabled = i === 0;
    body.querySelector('[data-c="next"]').disabled = i === sc.steps.length - 1;
    paintPlay();
    if (runPk) {
      const svg = body.querySelector("#xstage svg");
      cancel = animate(svg, a, st._G, s.pk, st.speed, () => { if (st.step === i && v.isConnected) { render(i, false, next); if (after) after(); } });
    } else {
      if (after) after(); // stepping back or reduced motion: show the step's resulting state at once
    }
  }
  function render(i, _x, S) {
    S = S || stateAt(a, st.sc, i, st.pol);
    st._S = S;
    const r = stage(a, S, { layers: st.layers, sel: st.sel });
    st._G = r.G;
    const box = body.querySelector("#xstage");
    box.innerHTML = r.svg;
    bindNodes(box, (nid) => { st.sel = st.sel === nid ? null : nid; render(st.step, false, st._S); });
    body.querySelector("#xinfo").innerHTML = st.sel ? nodeInfo(st.sel, S) : `<p class="faint small x-hint">노드를 누르면 역할 설명이 나옵니다.</p>`;
    body.querySelectorAll("[data-layer]").forEach((b) => { b.classList.toggle("on", st.layers.has(b.dataset.layer)); b.setAttribute("aria-pressed", st.layers.has(b.dataset.layer)); });
  }
  function bindNodes(box, fn) {
    box.querySelectorAll("[data-node]").forEach((g) => {
      g.addEventListener("click", () => fn(g.dataset.node));
      g.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); fn(g.dataset.node); } });
    });
  }

  /* ----- free lab ----- */
  function drawLab() {
    const L = LAB[a.id];
    body.innerHTML = `${policyBox()}<p class="x-goal"><span class="x-k">직접 실험</span> 서버를 눌러 장애·복구를 전환하고 요청을 보내 보세요. 결과는 이 구성의 규칙으로 계산한 학습용 예시이며 실제 서버에는 아무것도 보내지 않습니다.</p>
      <div class="x-play">
        <div class="x-stagewrap">${SIMNOTE}<div id="xstage"></div>${layerChips()}${legendHTML(a)}</div>
        <aside class="x-steps">
          <div class="x-ctl" role="group" aria-label="요청 보내기">${L.actions.map(([k, l]) => `<button type="button" data-act="${k}" class="${k === "write" ? "primary" : ""}">${e(l)}</button>`).join("")}</div>
          <div class="x-ctl" role="group" aria-label="장애 전환">${L.toggle.map((nid) => { const n = a.nodes.find((x) => x.id === nid); return `<button type="button" data-tog="${nid}" aria-pressed="${st.down.has(nid)}">${st.down.has(nid) ? "↺ 복구: " : "✕ 장애: "}${e(n.name)}</button>`; }).join("")}
            <button type="button" class="ghost" data-act="reset">모두 정상으로</button></div>
          <div class="x-now" aria-live="polite" id="xnow"></div>
        </aside>
      </div>`;
    const run = (act) => {
      cancel();
      const r = lab(a, st.down, act, st.pol);
      st.labNote = r.note;
      const out = stage(a, r.S, { layers: st.layers, toggle: L.toggle });
      st._G = out.G;
      const box = body.querySelector("#xstage");
      box.innerHTML = out.svg;
      bindNodes(box, (nid) => { if (L.toggle.includes(nid)) toggle(nid); });
      const nowEl = body.querySelector("#xnow");
      const lv = r.note ? r.note[0] : "info";
      nowEl.innerHTML = `${r.note ? `<div class="callout ${pill(lv)} x-desc"><p>${e(r.note[1])}</p></div>` : ""}
        <p class="small"><span class="x-k">애플리케이션</span> <span class="st ${APPST[r.S.app[0]]}"><i aria-hidden="true">${GL[APPST[r.S.app[0]]]}</i>${e(r.S.app[1])}</span></p>
        <p class="small"><span class="x-k">중단된 서버</span> ${st.down.size ? [...st.down].map((nid) => e(a.nodes.find((n) => n.id === nid).name)).join(", ") : "없음"}</p>`;
      body.querySelectorAll("[data-tog]").forEach((b) => { const d = st.down.has(b.dataset.tog); b.setAttribute("aria-pressed", d); b.classList.toggle("danger", !d); b.textContent = `${d ? "↺ 복구: " : "✕ 장애: "}${a.nodes.find((x) => x.id === b.dataset.tog).name}`; });
      cancel = animate(box.querySelector("svg"), a, out.G, r.pk, st.speed, null);
    };
    const toggle = (nid) => { st.down.has(nid) ? st.down.delete(nid) : st.down.add(nid); run(null); };
    body.querySelectorAll("[data-act]").forEach((b) => b.addEventListener("click", () => { if (b.dataset.act === "reset") { st.down.clear(); run(null); } else run(b.dataset.act); }));
    body.querySelectorAll("[data-tog]").forEach((b) => b.addEventListener("click", () => toggle(b.dataset.tog)));
    bindLayers(() => run(null));
    bindPolicy(() => drawLab());
    run(null);
  }
  draw();
}

/* ---------- free-lab rules: given the set of stopped servers and a request, what happens (pure function) ---------- */
let RR = 0;
const LAB = {
  standalone: { toggle: ["db"] }, "primary-replica": { toggle: ["p", "r1", "r2"] }, "active-standby-vip": { toggle: ["a", "b"] },
  "semi-sync": { toggle: ["p", "r1", "r2"] }, "delayed-replica": { toggle: ["p", "r1", "rd"] }, "master-master": { toggle: ["a", "b"], extra: [["both", "양쪽에 같은 행 쓰기"]] },
  "galera-3": { toggle: ["g1", "g2", "g3"], extra: [["concurrent", "두 노드 동시 쓰기"]] }, "galera-vip": { toggle: ["g1", "g2", "g3"] },
  "galera-haproxy": { toggle: ["h1", "h2", "g1", "g2", "g3"], extra: [["concurrent", "두 연결이 같은 행 동시 쓰기"]] }, proxysql: { toggle: ["px", "px2", "p", "r1", "r2"] }, "backup-dr": { toggle: ["p", "r1", "bk", "dr", "off"], extra: [["backup", "백업 받기"]] },
};
for (const L of Object.values(LAB)) L.actions = [["write", "쓰기 요청"], ["read", "읽기 요청"], ...(L.extra || [])];

function lab(a, down, act, pid) {
  const S = initState(a, pid), pk = [], up = (id) => !down.has(id);
  let note = null;
  const say = (lv, t) => { note = [lv, t]; };
  const L = (id, s) => { if (id in S.links) S.links[id] = s; };
  for (const id of down) S.nodes[id].st = "down";
  for (const l of a.links) if ((down.has(l.f) || down.has(l.t)) && S.links[lid(l)] !== "off") S.links[lid(l)] = "broken";
  const path = (ids, label, w0 = 0) => { ids.slice(1).forEach((t, i) => pk.push([ids[i], t, label, w0 + i])); return w0 + ids.length - 1; };
  const fail = (f, t, label, w, msg, appText) => { pk.push([f, t, label, w, "x"]); S.app = ["err", appText]; say("bad", msg); };
  const name = (id) => a.nodes.find((n) => n.id === id).name;
  const quorum = () => {
    const g = a.groups[0], m = g.members, u = m.filter(up), ok = u.length * 2 > m.length;
    if (!ok) u.forEach((id) => { S.nodes[id].st = "nonprimary"; });
    S.groups[g.id] = ok ? `Galera 클러스터 · Primary Component ${u.length}/${m.length}` : u.length ? `Galera 클러스터 · non-Primary ${u.length}/${m.length}` : "Galera 클러스터 · 정지";
    return { ok, u };
  };
  const W = act === "write", lbl = W ? "INSERT" : "SELECT", rep = W ? "OK" : "결과";
  if (!act && down.size) say("info", `${[...down].map(name).join(", ")} 중단 상태입니다. 쓰기·읽기 요청을 보내 애플리케이션이 겪는 결과를 확인하세요.`);
  if (!act && !down.size) say("info", "모든 서버가 정상입니다. 서버를 눌러 장애를 만들거나 요청을 보내 보세요.");

  switch (a.id) {
    case "standalone":
      if (!act) break;
      if (up("db")) { path(["app", "db"], lbl); pk.push(["db", "app", rep, 1]); S.app = ["ok", "정상"]; say("good", "유일한 서버가 처리했습니다."); }
      else fail("app", "db", lbl, 0, "유일한 서버가 중단되어 대신 처리할 곳이 없습니다(SPOF). 재기동·크래시 복구 또는 다른 서버에 백업을 복원할 때까지 서비스가 멈춥니다.", "ERROR 2003 연결 거부");
      break;
    case "primary-replica": case "semi-sync": case "delayed-replica": case "backup-dr": {
      const reps = a.nodes.filter((n) => n.k === "db" && n.id !== "p").map((n) => n.id);
      if (a.id === "backup-dr" && act === "backup") {
        if (up("r1") && up("bk")) { S.nodes.r1.d = "SQL 잠시 정지 · 시점 고정"; path(["r1", "bk"], "덤프 @GTID"); S.nodes.bk.d = "백업 #2 · 미검증";
          if (up("off")) { pk.push(["bk", "off", "사본", 1]); S.nodes.off.d = "백업 #2 사본"; }
          say("good", `원천 Replica의 SQL 스레드만 잠시 멈춰 한 GTID 시점으로 고정한 뒤 덤프했습니다. Primary는 영향을 받지 않습니다.${up("off") ? "" : " 오프사이트가 중단되어 사본은 한 곳에만 있습니다."} 복원 검증 전에는 '미검증'입니다.`); }
        else fail(up("r1") ? "r1" : "p", "bk", "덤프", 0, up("r1") ? "백업 저장소가 중단되어 백업을 보낼 곳이 없습니다." : "백업 원천 Replica가 중단되었습니다. 다른 Replica를 원천으로 고르거나(Primary 부하 감수) 복구 후 다시 받으세요.", "영향 없음");
        if (act === "backup" && note && note[0] === "bad") S.app = ["ok", "정상 (백업만 실패)"];
        break;
      }
      if (!act) break;
      if (W) {
        if (!up("p")) {
          const msg = a.id === "delayed-replica" ? "Primary가 중단되었습니다. 지연 Replica(db-03)는 1시간 전 데이터라 승격 후보가 아닙니다 — 즉시 Replica(db-02)를 승격해야 합니다."
            : a.id === "backup-dr" ? `Primary가 중단되었습니다.${up("dr") ? " 사이트 전체 재해라면 DR Replica 승격을 판단합니다 — 비동기 지연만큼 손실될 수 있고, 오판 시 쓰기 노드가 둘이 됩니다." : ""}`
            : "Primary가 중단되었습니다. 비동기 복제는 스스로 승격하지 않습니다 — DBOC에서는 교차 확인 후 안내형 Failover(승인)로 Replica를 승격합니다. 승격 전까지 쓰기 불가, 전달되지 않은 마지막 트랜잭션은 잃을 수 있습니다.";
          fail("app", "p", W && a.id === "semi-sync" ? "COMMIT" : lbl, 0, msg, "쓰기 실패"); break;
        }
        path(["app", "p"], a.id === "semi-sync" ? "COMMIT" : lbl);
        const live = reps.filter(up), dead = reps.filter((r) => !up(r));
        if (a.id === "semi-sync") {
          live.forEach((r) => pk.push(["p", r, "binlog", 1]));
          if (live.length) { pk.push([live[0], "p", "ACK", 2]); pk.push(["p", "app", "OK", 3]); S.app = ["ok", "정상"];
            say(dead.length ? "warn" : "good", `${name(live[0])}의 ACK(relay log 기록)를 받은 뒤 응답했습니다. ACK는 적용 완료가 아닙니다.${dead.length ? ` ${dead.map(name).join(", ")} 중단 — ACK를 보낼 Replica가 하나 줄었습니다.` : ""}`); }
          else { S.nodes.p.st = "degraded"; S.nodes.p.d = "Rpl_semi_sync_master_status=OFF"; pk.push(["p", "app", "OK (10초 후)", 1]); S.app = ["wait", "10초 대기 후 응답"];
            say("bad", "ACK를 보낼 Replica가 없어 rpl_semi_sync_master_timeout(기본 10초) 동안 기다린 뒤 비동기로 강등했습니다. 이후 커밋은 아무 사본도 보장하지 않습니다 — 강등을 경보로 감시해야 합니다."); }
          break;
        }
        pk.push(["p", "app", "OK", 1]); S.app = ["ok", "정상"];
        live.forEach((r) => pk.push(["p", r, r === "rd" ? "binlog (지연 적용)" : r === "dr" ? "binlog (WAN)" : "binlog", 1]));
        say(dead.length ? "warn" : "good", `Primary가 커밋하고 바로 응답했습니다(비동기 — Replica 수신을 기다리지 않음).${dead.length ? ` ${dead.map(name).join(", ")} 중단 — 복귀하면 gtid_slave_pos부터 이어 받습니다(필요한 binlog가 남아 있을 때).` : ""}${a.id === "delayed-replica" && up("rd") ? " db-03은 받은 이벤트를 1시간 뒤에 적용합니다." : ""}`);
      } else {
        const readable = a.id === "primary-replica" || a.id === "semi-sync" ? reps.filter(up) : [];
        if (readable.length) { const r = readable[RR++ % readable.length]; L(`app-${r}`, "on"); path(["app", r], lbl); pk.push([r, "app", rep, 1]); S.app = ["ok", "정상"];
          say("info", `${name(r)}(Replica)에서 읽었습니다. 복제 지연만큼 오래된 값일 수 있습니다 — 방금 쓴 데이터를 읽어야 하면 Primary에서 읽거나 MASTER_GTID_WAIT로 기다립니다.`); }
        else if (up("p")) { path(["app", "p"], lbl); pk.push(["p", "app", rep, 1]); S.app = ["ok", "정상"];
          say("info", a.id === "primary-replica" || a.id === "semi-sync" ? "읽을 Replica가 없어 Primary에서 읽었습니다. Primary 부하가 늘어납니다." : "Primary에서 읽었습니다."); }
        else fail("app", "p", lbl, 0, "읽기를 처리할 서버가 없습니다.", "읽기 실패");
      }
      break;
    }
    case "active-standby-vip": {
      const holder = up("a") ? "a" : up("b") ? "b" : null;
      if (holder === "b") { L("vip-a", "off"); L("vip-b", "on"); S.nodes.b.d = "적용 501 · VRRP MASTER · read_only"; }
      if (!act) { if (holder === "b") say("warn", "db-a의 VRRP 광고가 끊겨 db-b가 VIP를 가져갔습니다. 하지만 db-b는 아직 read_only Replica입니다 — 쓰기 요청을 보내 확인해 보세요."); break; }
      if (!holder) { fail("app", "vip", lbl, 0, "두 서버가 모두 중단되어 VIP를 가질 서버가 없습니다.", "연결 실패"); break; }
      path(["app", "vip", holder], lbl);
      if (holder === "a") { pk.push(["a", "app", rep, 2]); if (W && up("b")) pk.push(["a", "b", "binlog", 2]); S.app = ["ok", "정상"]; say("good", "VIP를 가진 db-a가 처리했습니다."); }
      else if (W) { pk.push(["b", "app", "ERROR 1290", 2, "err"]); S.app = ["err", "ERROR 1290 --read-only"]; say("bad", "VIP는 db-b로 옮겨졌지만 db-b는 아직 read_only인 Replica라 쓰기를 거부합니다. 승격(운영자 또는 notify 스크립트)이 따로 필요합니다 — VIP 이동 ≠ 장애 조치 완료."); }
      else { pk.push(["b", "app", rep, 2]); S.app = ["ok", "읽기만 가능"]; say("warn", "읽기는 db-b가 처리합니다. db-a에서 전달되지 못한 마지막 트랜잭션은 보이지 않을 수 있습니다."); }
      break;
    }
    case "master-master": {
      if (act === "both") {
        if (!(up("a") && up("b"))) { fail("app", up("a") ? "b" : "a", "UPDATE", 0, "양쪽 쓰기를 보려면 두 노드가 모두 정상이어야 합니다.", "한쪽 실패"); break; }
        L("app-b", "on"); S.nodes.b.role = "Master (Active)";
        pk.push(["app", "a", "잔액=150", 0], ["app", "b", "잔액=80", 0], ["a", "b", "잔액=150", 1], ["b", "a", "잔액=80", 1]);
        S.nodes.a.d = "계좌7 잔액 80"; S.nodes.b.d = "계좌7 잔액 150"; S.app = ["ok", "둘 다 OK (값은 엇갈림)"];
        say("bad", "두 노드가 각자 커밋한 뒤 서로의 변경을 덮어써 값이 엇갈렸습니다. 오류도 복제 정지도 없어서 체크섬 비교로만 발견됩니다. 비동기 양방향 복제에는 충돌 해결 장치가 없습니다.");
        break;
      }
      if (!act) break;
      if (!up("a")) {
        if (up("b")) fail("app", "a", lbl, 0, "Active(db-a)가 중단되었습니다. db-b는 이미 같은 데이터를 받고 있어 복제 재설정은 필요 없지만, 앱의 쓰기 대상을 db-b로 바꾸고 read_only를 해제해야 합니다(VIP·프록시가 없으면 앱 설정 변경).", "연결 실패");
        else fail("app", "a", lbl, 0, "두 노드가 모두 중단되었습니다.", "연결 실패");
        break;
      }
      path(["app", "a"], lbl); pk.push(["a", "app", rep, 1]); S.app = ["ok", "정상"];
      if (W && up("b")) { pk.push(["a", "b", "binlog", 1], ["b", "a", "자기 이벤트 (무시)", 2]); say("good", "db-b가 적용한 뒤 log_slave_updates로 다시 내보낸 이벤트는 원래 server_id가 db-a라서 db-a가 버립니다(루프 방지)."); }
      else say(W ? "warn" : "good", W ? "db-b가 중단되어 변경이 쌓입니다. 복귀하면 이어 받습니다." : "Active(db-a)에서 읽었습니다.");
      break;
    }
    case "galera-3": {
      const q = quorum(), entry = ["g1", "g2", "g3"].find(up);
      if (entry && entry !== "g1") { L(`app-${entry}`, "on"); }
      if (!act) { if (!q.ok && q.u.length) say("bad", `${q.u.length}/3만 남아 과반을 잃었습니다. 남은 노드는 non-Primary가 되어 쿼리를 거부합니다(ERROR 1047). 순서대로 정상 종료했다면 탈퇴로 처리되어 쿼럼이 유지되었을 것입니다.`);
        else if (q.ok && down.size) say("warn", `${q.u.length}/3 과반 유지 — 서비스가 계속됩니다. 중단된 노드는 재기동 시 IST(gcache 범위 안) 또는 SST로 따라잡습니다.`); break; }
      if (!entry) { fail("app", "g1", lbl, 0, "모든 노드가 중단되었습니다. 가장 큰 seqno 노드 한 대에서만 Bootstrap해야 합니다.", "서비스 중단"); break; }
      if (act === "concurrent") {
        if (!q.ok || q.u.length < 2) { fail("app", entry, "UPDATE", 0, "동시 쓰기를 보려면 Primary Component에 노드가 2대 이상 있어야 합니다.", "실패"); break; }
        const [x, y] = q.u; L(`app-${x}`, "on"); L(`app-${y}`, "on");
        pk.push(["app", x, "UPDATE 같은 행", 0], ["app", y, "UPDATE 같은 행", 0], [x, y, "write-set", 1], [y, x, "write-set", 1], [x, "app", "OK", 2], [y, "app", "ERROR 1213", 2, "err"]);
        S.app = ["err", "한쪽 1213 → 재시도 필요"];
        say("warn", `${name(x)}의 write-set이 먼저 전체 순서를 받아 인증을 통과했고, 같은 행을 바꾼 ${name(y)} 쪽은 모든 노드에서 같은 판정으로 인증에 실패해 1213(Deadlock)을 받았습니다. Multi-Primary도 충돌을 없애지 않습니다 — 롤백하고 재시도할 뿐입니다.`);
        break;
      }
      path(["app", entry], W ? "COMMIT" : lbl);
      if (!q.ok) { pk.push([entry, "app", "ERROR 1047", 1, "err"]); S.app = ["err", "ERROR 1047 WSREP not ready"]; say("bad", "이 노드는 과반이 없는 non-Primary라 읽기·쓰기를 모두 거부합니다. 반대편에 과반이 살아 있을 수 있기 때문입니다. 다른 노드가 영구 장애임을 확인한 경우에만 pc.bootstrap으로 강제 지정합니다."); break; }
      if (W) q.u.filter((o) => o !== entry).forEach((o) => pk.push([entry, o, "write-set", 1]));
      pk.push([entry, "app", rep, W ? 2 : 1]); S.app = ["ok", "정상"];
      say(down.size ? "warn" : "good", `${W ? "인증을 통과해 커밋했습니다." : "읽었습니다."} ${q.u.length}/3 과반 유지.${entry !== "g1" ? " 앱이 접속하던 galera-1이 중단되어 다른 노드로 재연결했습니다 — 승격 절차는 없지만 앱의 재연결(또는 VIP·프록시)이 필요합니다." : ""}`);
      break;
    }
    case "galera-vip": {
      const q = quorum(), holder = q.ok ? q.u[0] : null;
      for (const g of ["g1", "g2", "g3"]) { L(`vip-${g}`, g === holder ? "on" : up(g) ? "off" : "broken"); S.nodes[g].role = g === holder ? "Synced · VIP" : S.nodes[g].st === "nonprimary" ? "non-Primary" : "Synced"; }
      if (!act) { if (holder && holder !== "g1") say("info", `VIP가 ${name(holder)}(으)로 이동했습니다. 같은 데이터를 가진 쓰기 가능 노드라 승격은 필요 없습니다.`); if (!holder && q.u.length) say("bad", "Primary Component가 없어 wsrep 상태 기반 검사가 VIP를 어느 노드에도 두지 않습니다."); break; }
      if (!holder) { fail("app", "vip", lbl, 0, "과반을 가진 노드가 없어 VIP를 둘 곳이 없습니다. (프로세스 생존만 보는 검사였다면 VIP가 non-Primary 노드에 남아 ERROR 1047을 돌려줬을 것입니다.)", "연결 실패"); break; }
      path(["app", "vip", holder], lbl);
      if (W) q.u.filter((o) => o !== holder).forEach((o) => pk.push([holder, o, "write-set", 2]));
      pk.push([holder, "app", rep, 3]); S.app = ["ok", "정상 (주소 그대로)"];
      say(holder === "g1" ? "good" : "warn", holder === "g1" ? "VIP 노드가 처리했습니다(단일 Writer)." : `VIP가 ${name(holder)}(으)로 옮겨져 처리했습니다. 커밋 응답을 받지 못한 트랜잭션은 앱이 재시도해야 합니다.`);
      break;
    }
    case "galera-haproxy": {
      /* HAProxy policy: which servers are "active" and which carry the backup flag, per listener */
      const pol = pid || "all";
      const ACT = { all: ["g1", "g2", "g3"], two: ["g1", "g2"], single: ["g1"], split: ["g1"] }[pol] || ["g1", "g2", "g3"];
      const BK = ["g1", "g2", "g3"].filter((g) => !ACT.includes(g));
      const q = quorum(), px = up("h1") ? "h1" : up("h2") ? "h2" : null;
      const healthy = (g) => q.ok && up(g);                                   // wsrep-aware check: Synced + Primary only
      const pick = (act, bk) => { const ha = act.filter(healthy); if (ha.length) return { set: ha, viaBackup: false };
        const hb = bk.filter(healthy); return { set: hb.slice(0, 1), viaBackup: hb.length > 0 }; }; // only the first backup (no allbackups)
      const wr = pick(ACT, BK), rd = pol === "split" ? { set: ["g1", "g2", "g3"].filter(healthy), viaBackup: false } : wr;
      const inUse = new Set([...wr.set, ...rd.set]);
      L("vip-h1", px === "h1" ? "on" : up("h1") ? "off" : "broken"); L("vip-h2", px === "h2" ? "on" : up("h2") ? "off" : "broken");
      for (const h of ["h1", "h2"]) for (const g of ["g1", "g2", "g3"]) {
        const id = `${h}-${g}`;
        S.links[id] = !up(h) || !up(g) ? "broken" : h !== px ? "off" : inUse.has(g) ? "on" : healthy(g) ? "dim" : "off";
        S.lbl[id] = h !== px ? "" : inUse.has(g) ? (pol === "split" ? (wr.set.includes(g) ? "쓰기·읽기" : "읽기 :3307") : wr.viaBackup ? "활성 (backup)" : "활성") : BK.includes(g) ? "backup" : "";
      }
      if (px === "h2") S.nodes.h2.role = "프록시 (VRRP MASTER)";
      if (px) S.nodes[px].d = wr.set.length ? `쓰기 ${wr.set.map(name).join(", ")}` : "보낼 백엔드 없음";
      for (const g of ["g1", "g2", "g3"]) S.nodes[g].role = S.nodes[g].st === "nonprimary" ? "non-Primary · 헬스체크 DOWN" : S.nodes[g].st === "down" ? "DOWN"
        : inUse.has(g) ? `Synced · ${wr.set.includes(g) ? (wr.viaBackup ? "활성 (backup)" : "활성") : "읽기"}` : BK.includes(g) ? "Synced · HAProxy backup" : "Synced";
      if (!act) {
        if (wr.viaBackup) say("warn", `활성 서버가 모두 불가해 첫 번째 backup인 ${name(wr.set[0])}가 모든 연결을 받습니다(option allbackups가 없을 때). 나머지 backup은 쓰이지 않습니다.`);
        else if (down.size && q.ok) say("info", `정책 '${(a.policies.find((p) => p.id === pol) || {}).name}': 남은 활성 서버 ${wr.set.map(name).join(", ")}로 연결을 보냅니다.${BK.some(healthy) && pol !== "all" ? " backup은 활성 서버가 모두 불가할 때만 쓰입니다." : ""}`);
        else if (!q.ok && q.u.length) say("bad", "과반을 잃어 남은 노드가 non-Primary입니다. wsrep 상태 검사라면 모든 백엔드가 DOWN이고, HAProxy·VIP로는 쿼럼을 되살릴 수 없습니다.");
        break;
      }
      if (!px) { fail("app", "vip", lbl, 0, "HAProxy 두 대가 모두 중단되어 DB가 정상이어도 접속할 수 없습니다. 프록시 계층도 장애 지점입니다.", "연결 실패"); break; }
      path(["app", "vip", px], lbl);
      if (act === "concurrent") {
        if (!wr.set.length) { pk.push([px, q.u[0] || "g1", "check 실패", 2, "x"]); S.app = ["err", "연결 실패"]; say("bad", "보낼 백엔드가 없습니다."); break; }
        if (wr.set.length >= 2) { const [x, y] = wr.set;
          pk.push([px, x, "UPDATE 같은 행", 2], [px, y, "UPDATE 같은 행", 2], [x, y, "write-set", 3], [y, x, "write-set", 3], [x, "app", "OK", 4], [y, "app", "ERROR 1213", 4, "err"]);
          S.app = ["err", "한 연결 1213 → 재시도"];
          say("warn", `두 연결이 서로 다른 노드(${name(x)}, ${name(y)})에 배정되어 같은 행을 동시에 바꿨습니다. 먼저 순서를 받은 쪽만 인증을 통과하고 다른 쪽은 1213을 받습니다 — 이 정책에서 앱은 재시도 로직이 필요합니다.`);
        } else { const x = wr.set[0];
          pk.push([px, x, "UPDATE 같은 행 ×2", 2], [x, "app", "OK", 3], [x, "app", "OK (잠금 대기 후)", 4]);
          S.app = ["ok", "둘 다 OK (차례로)"];
          say("good", `두 연결이 모두 ${name(x)} 한 노드로 갔습니다. 같은 노드 안에서는 행 잠금으로 차례가 정해져 두 번째가 잠깐 기다린 뒤 성공합니다 — 노드 간 인증 충돌이 없습니다. 대신 쓰기와 읽기가 한 노드에 모입니다.`); }
        break;
      }
      const tgt = W ? wr : rd;
      if (!tgt.set.length) { pk.push([px, q.u[0] || "g1", "check 실패", 2, "x"]); S.app = ["err", "연결 실패"];
        say("bad", q.ok ? "헬스체크를 통과한 백엔드가 없습니다." : "헬스체크(wsrep 상태)가 모든 백엔드를 DOWN으로 판정해 보낼 노드가 없습니다. 과반을 잃은 클러스터에는 연결을 넘기지 않는 것이 맞는 동작입니다 — 포트만 보는 검사였다면 연결은 되고 쿼리에서 1047을 받습니다."); break; }
      const be = tgt.set[RR++ % tgt.set.length];
      pk.push([px, be, lbl, 2]);
      if (W) q.u.filter((o) => o !== be).forEach((o) => pk.push([be, o, "write-set", 3]));
      pk.push([be, "app", rep, W ? 4 : 3]); S.app = ["ok", "정상"];
      const how = pol === "split" ? (W ? "쓰기 포트(3306) 규칙으로" : "읽기 포트(3307) 순환으로") : tgt.set.length > 1 ? `활성 ${tgt.set.length}대 중 연결 단위로` : tgt.viaBackup ? "첫 번째 backup으로" : ACT.length > 1 ? "남은 활성 서버로" : "유일한 활성 서버로";
      say(down.size ? "warn" : "good", `${px === "h2" ? "VIP가 haproxy-2로 옮겨졌고 " : ""}${name(px)}가 ${how} ${name(be)}에 연결을 넘겼습니다.${!W && pol !== "split" ? " HAProxy는 SELECT와 INSERT를 구분하지 않으므로 읽기도 같은 규칙을 따릅니다." : ""}${down.size ? " 경로가 복구돼도 DB 상태·데이터 일관성은 따로 확인해야 합니다." : ""}`);
      break;
    }
    case "proxysql": {
      const px = up("px") ? "px" : up("px2") ? "px2" : null;   // the app knows both addresses and reconnects (no VIP)
      if (px === "px2") { L("app-px2", "on"); for (const t of ["p", "r1", "r2"]) L(`px2-${t}`, up(t) ? "on" : "broken"); }
      if (!act) { if (!up("p") && px) say("bad", "Primary가 중단되어 writer 호스트그룹(HG10)이 비었습니다. ProxySQL은 비동기 복제를 승격하지 않습니다.");
        else if (px === "px2") say("warn", "proxysql-1이 중단되어 앱이 주소 목록의 두 번째 주소(proxysql-2)로 재연결했습니다. 설정은 ProxySQL Cluster로 이미 같습니다. VIP가 있었다면 앱은 주소 하나만 알면 됩니다.");
        break; }
      if (!px) { fail("app", "px", lbl, 0, "ProxySQL 두 대가 모두 중단되어 DB가 모두 정상이어도 앱이 접속하지 못합니다.", "연결 실패"); break; }
      const via = px === "px2" ? " (두 번째 Proxy 경유)" : "";
      if (W) {
        path(["app", px], lbl);
        if (!up("p")) { pk.push([px, "p", lbl, 1, "x"]); S.app = ["err", "쓰기 실패"]; say("bad", "writer 호스트그룹이 비어 쓰기를 보낼 곳이 없습니다. 외부 도구(DBOC Failover 등)가 Replica를 승격해 read_only=0이 되면 ProxySQL 모니터가 그 노드를 HG10으로 옮깁니다."); break; }
        pk.push([px, "p", lbl, 1], ["p", "app", "OK", 2]); ["r1", "r2"].filter(up).forEach((r) => pk.push(["p", r, "binlog", 2])); S.app = ["ok", "정상"];
        say("good", `쿼리 규칙에 맞지 않는 INSERT는 기본 호스트그룹(HG10 writer)으로 갔습니다${via}.`);
      } else {
        const rs = ["r1", "r2"].filter(up);
        path(["app", px], lbl);
        if (!up("p") && rs.length) { pk.push([px, rs[0], lbl, 1, "x"]); S.app = ["err", "읽기 실패"]; say("warn", "Primary가 멈춰 Replica의 IO 스레드가 끊기면 Seconds_Behind_Master가 NULL이 되고, ProxySQL은 이를 60초 지연(slave_lag_when_null 기본값)으로 보고 reader를 SHUNNED합니다 — 승격 전까지 읽기도 멈출 수 있습니다(DBOC 4차 실측)."); break; }
        if (rs.length) { const r = rs[RR++ % rs.length]; pk.push([px, r, lbl, 1], [r, "app", rep, 2]); S.app = ["ok", "정상"]; say("info", `'^SELECT' 규칙으로 reader 호스트그룹(HG20)의 ${name(r)}에 보냈습니다${via}. 방금 쓴 행이 아직 없을 수 있습니다(Read-after-Write) — 중요한 읽기는 힌트·트랜잭션으로 writer에 보냅니다.`); }
        else if (up("p")) { pk.push([px, "p", lbl, 1], ["p", "app", rep, 2]); S.app = ["ok", "정상"]; say("warn", "reader가 모두 중단되었습니다. writer가 reader 그룹에도 속해 있으면 그쪽으로 읽기가 갑니다(DBOC 정책 '쓰기 노드도 읽기 담당'이 켜져 있을 때)."); }
        else { pk.push([px, "p", lbl, 1, "x"]); S.app = ["err", "읽기 실패"]; say("bad", "읽기를 보낼 백엔드가 없습니다."); }
      }
      break;
    }
  }
  return { S, pk, note };
}

/* ---------- learning tab ---------- */
function learnHTML(a) {
  const L = a.learn, myths = MYTHS.filter((m) => m.arch === a.id);
  return `<div class="cols even x-learn">
    <section class="panel"><h3>개념</h3>${L.concept.map((p) => `<p>${e(p)}</p>`).join("")}
      <h3 class="mt">용어</h3><dl class="x-terms">${L.terms.map(([t, d]) => `<dt>${e(t)}</dt><dd>${e(d)}</dd>`).join("")}</dl></section>
    <section class="panel"><h3>장점</h3><ul class="x-pros">${L.pros.map((p) => `<li>${e(p)}</li>`).join("")}</ul>
      <h3 class="mt">단점·제약</h3><ul class="x-cons">${L.cons.map((p) => `<li>${e(p)}</li>`).join("")}</ul>
      <h3 class="mt">장애 사례와 대응</h3><table class="x-tbl"><thead><tr><th>상황</th><th>대응·결과</th></tr></thead><tbody>${L.failures.map(([s, r]) => `<tr><td><b>${e(s)}</b></td><td>${e(r)}</td></tr>`).join("")}</tbody></table></section>
  </div>
  ${a.policies ? policyTable(a) : ""}
  ${evidenceHTML(a)}
  <section class="panel"><h3>확인 방법 — 명령과 기대 결과</h3><p class="muted small">아래는 직접 구축한 서버에서 확인할 때 쓰는 명령 예시입니다. 이 화면은 명령을 실행하지 않습니다.</p>
    <div class="x-verify">${L.verify.map(([t, sql, exp]) => `<div><b>${e(t)}</b><pre>${e(sql)}</pre><p class="small"><span class="x-k">기대 결과</span> ${e(exp)}</p></div>`).join("")}</div></section>
  ${myths.length ? `<section class="panel"><h3>흔한 오해</h3>${myths.map(mythHTML).join("")}</section>` : ""}`;
}
/* Operating policies side by side (architectures that define policies) */
function policyTable(a) {
  const rows = [["writes", "쓰기"], ["reads", "읽기"], ["conflict", "동시 쓰기 충돌"], ["fail", "노드 장애"], ["back", "노드 복귀"], ["fit", "맞는 경우"]];
  return `<section class="panel"><h3>운영 정책 비교</h3><p class="muted small">같은 기술 위에서 운영자가 고르는 선택입니다. 어느 하나가 정답이 아니며, 동작 시나리오 탭에서 정책을 바꿔 장애·복귀 결과를 직접 볼 수 있습니다.</p>
    <div class="tablewrap"><table class="x-tbl x-poltbl"><thead><tr><th></th>${a.policies.map((p) => `<th scope="col">${e(p.name)}<div class="small muted">${e(p.short)}</div></th>`).join("")}</tr></thead>
    <tbody>${rows.map(([k, l]) => `<tr><th scope="row">${e(l)}</th>${a.policies.map((p) => `<td>${e(p[k])}</td>`).join("")}</tr>`).join("")}
      <tr><th scope="row">참고</th>${a.policies.map((p) => `<td class="small">${e(p.note)}</td>`).join("")}</tr></tbody></table></div></section>`;
}
/* What each statement is (principle / common practice / operator policy / environment / simplification / measured) and where it comes from */
function evidenceHTML(a) {
  const ev = a.evidence || [];
  const used = [...new Set(ev.flatMap((x) => x[2] || []))];
  const tag = (k) => { const [c, l] = KIND[k]; return `<span class="st ${c} x-kind"><i aria-hidden="true">${k === "V" ? "✓" : k === "O" || k === "E" ? "!" : "•"}</i>${e(l)}</span>`; };
  const vm = (v) => { const [c, g, l] = VM[v]; return `<span class="st ${c}"><i aria-hidden="true">${g}</i>${e(l)}</span>`; };
  return `<section class="panel x-evid" id="evidence"><h3>설명의 성격과 근거</h3>
    <p class="muted small">이 구성의 핵심 설명이 기술 원리인지, 흔한 관례인지, 운영자가 고르는 정책인지, 환경에 따라 달라지는지, 교육을 위해 단순화했는지, DBOC가 실제 VM에서 확인했는지를 구분합니다. 근거 링크는 5차 감수에서 실제로 읽고 내용을 대조한 공식 문서만 붙였습니다.</p>
    <div class="tablewrap"><table class="x-tbl"><thead><tr><th>구분</th><th>내용</th><th>공식 근거</th><th>DBOC 실노드</th></tr></thead><tbody>
      ${ev.map(([k, t, refs, v]) => `<tr><td class="nowrap">${tag(k)}</td><td>${e(t)}</td><td class="small">${(refs || []).length ? refs.map((r) => `<a href="${e(REFS[r].url)}" target="_blank" rel="noopener noreferrer">${e(REFS[r].t)}</a>`).join("<br>") : '<span class="faint">대조 안 함</span>'}</td><td class="nowrap">${vm(v)}</td></tr>`).join("")}
    </tbody></table></div>
    ${used.length ? `<h3 class="mt">참고한 공식 문서</h3><ul class="plain x-refs">${used.map((r) => `<li><a href="${e(REFS[r].url)}" target="_blank" rel="noopener noreferrer">${e(REFS[r].t)}</a> <span class="faint small">${e(REFS[r].prod)}</span><div class="small muted">확인한 내용: ${e(REFS[r].checked)}</div></li>`).join("")}</ul>` : ""}
    <p class="faint small">문서 확인일 2026-12-09. 외부 링크는 새 탭에서 열립니다. 문서가 바뀌면 내용이 달라질 수 있습니다.</p></section>`;
}
const mythHTML = (m) => `<div class="x-myth"><p class="x-claim"><s>${e(m.claim)}</s></p><p>${e(m.truth)}</p><a href="#/explore/${m.arch}:${m.sc}">시나리오로 보기: ${e(BY[m.arch].name)} — ${e(BY[m.arch].scenarios.find((s) => s.id === m.sc).title)}</a></div>`;

/* ---------- compare/design summary inside the detail page ---------- */
function planHTML(a) {
  return `<div class="cols even">
    <section class="panel flush"><table class="x-tbl"><thead><tr><th>기준</th><th>${e(a.name)}</th></tr></thead><tbody>${CRITERIA.map(([k, l]) => `<tr><th scope="row">${e(l)}</th><td>${e(a.cmp[k])}</td></tr>`).join("")}</tbody></table></section>
    <div>${designReview(a)}<section class="panel"><h3>요구사항별 적합성</h3><table class="x-tbl"><tbody>${REQS.map(([k, l]) => fitRow(l, a.fit[k])).join("")}</tbody></table>
      <p class="mt"><a class="btn" href="#/compare/${a.id}">다른 구성과 비교</a> <a class="btn" href="#/design/${a.id}">설계 화면에서 검토</a></p></section></div>
  </div>`;
}
const fitCell = (f) => { const [c, g, w] = FITW[f[0]]; return `<span class="st ${c}"><i aria-hidden="true">${g}</i>${w}</span>`; };
const fitRow = (l, f) => `<tr><th scope="row">${e(l)}</th><td>${fitCell(f)}<div class="small muted">${e(f[1])}</div></td></tr>`;
function designReview(a) {
  const d = a.design;
  return `<section class="panel"><h3>필요한 서버·구성 요소</h3><table class="x-tbl"><thead><tr><th>역할</th><th class="num">수량</th><th>메모</th></tr></thead><tbody>${d.roles.map(([r, n, m]) => `<tr><td><b>${e(r)}</b></td><td class="num">${e(n)}</td><td>${e(m)}</td></tr>`).join("")}</tbody></table>
    <p class="small"><span class="x-k">포트</span> ${e(d.ports)}</p>
    <h3 class="mt">주의할 점</h3><ul class="x-cons">${d.cautions.map((c) => `<li>${e(c)}</li>`).join("")}</ul></section>`;
}

/* ======================================================================
   Compare
   ====================================================================== */
export async function viewCompare(v, arg, helpers) {
  X = helpers;
  let sel = (arg || "").split(",").filter((id) => BY[id]);
  if (sel.length < 2) sel = [...new Set([...sel, "standalone", "primary-replica", "galera-3"])].slice(0, 3);
  const draw = () => {
    history.replaceState(null, "", `#/compare/${sel.join(",")}`);
    const cols = sel.map((id) => BY[id]);
    v.innerHTML = `${X.page("아키텍처 비교", "같은 기준으로 2~4개 구성을 나란히 봅니다. 순위를 매기지 않습니다 — 요구사항에 따라 맞는 구성이 달라집니다.")}
      ${flowStrip("compare")}
      <section class="panel"><h3>비교할 구성 (최대 4개)</h3><div class="filters" role="group" aria-label="비교할 구성">${ARCH.map((a) => `<button type="button" data-pick="${a.id}" class="${sel.includes(a.id) ? "on" : ""}" aria-pressed="${sel.includes(a.id)}" ${!sel.includes(a.id) && sel.length >= 4 ? "disabled" : ""}>${e(a.name)}</button>`).join("")}</div></section>
      <section class="panel flush"><div class="tablewrap"><table class="x-cmp"><thead><tr><th></th>${cols.map((a) => `<th scope="col"><a href="#/explore/${a.id}">${e(a.name)}</a><div>${badge(a)}</div><div class="x-thumb" aria-hidden="true">${stage(a, initState(a), { mini: true }).svg}</div></th>`).join("")}</tr></thead>
      <tbody><tr><th scope="row">해결하는 것</th>${cols.map((a) => `<td>${e(a.solves)}</td>`).join("")}</tr><tr><th scope="row">새로 생기는 제약</th>${cols.map((a) => `<td>${e(a.costs)}</td>`).join("")}</tr>
      ${CRITERIA.map(([k, l]) => `<tr><th scope="row">${e(l)}</th>${cols.map((a) => `<td>${e(a.cmp[k])}</td>`).join("")}</tr>`).join("")}
      <tr><th scope="row">DBOC 지원</th>${cols.map((a) => `<td>${badge(a)}<div class="small muted">${e(a.support.phase)}</div></td>`).join("")}</tr></tbody></table></div></section>
      <section class="panel"><h3>비교할 때 자주 틀리는 것</h3><div class="x-myths">${MYTHS.map(mythHTML).join("")}</div></section>`;
    v.querySelectorAll("[data-pick]").forEach((b) => b.addEventListener("click", () => {
      const id = b.dataset.pick;
      if (sel.includes(id)) { if (sel.length > 2) sel = sel.filter((x) => x !== id); else { X.toast("최소 2개를 비교합니다."); return; } }
      else if (sel.length < 4) sel = [...sel, id];
      draw();
    }));
  };
  draw();
}

/* ======================================================================
   Design: requirements → fit annotations → review → (supported only) real build path
   ====================================================================== */
export async function viewDesign(v, arg, helpers) {
  X = helpers;
  const want = new Set(["ha_write", "mistake"]);
  let pick = BY[arg] ? arg : null;
  // Real inventory, read-only, only to tell the user what they would build a supported design with.
  const [hosts, clusters] = await Promise.all([X.api("/hosts").catch(() => null), X.api("/clusters").catch(() => null)]);
  const draw = () => {
    history.replaceState(null, "", `#/design${pick ? "/" + pick : ""}`);
    const reqs = REQS.filter(([k]) => want.has(k));
    v.innerHTML = `${X.page("아키텍처 설계", "필요한 것을 고르면 구성마다 충족 여부와 이유를 표시합니다. 점수나 추천 순위는 매기지 않습니다. 구성을 골라 서버 역할·데이터 흐름·주의점을 검토하고, DBOC가 지원하는 구성이면 실제 구축 경로로 이어집니다.")}
      ${flowStrip("design")}
      <section class="panel"><h3>1. 필요한 것 고르기</h3><div class="filters" role="group" aria-label="요구사항">${REQS.map(([k, l]) => `<button type="button" data-req="${k}" class="${want.has(k) ? "on" : ""}" aria-pressed="${want.has(k)}">${e(l)}</button>`).join("")}</div></section>
      <section class="panel flush"><div class="section-head x-pad"><h3>2. 구성별 충족 여부</h3><span class="muted small">목록 순서는 고정입니다(순위 아님). ✓ 충족 · ◐ 조건부 · ✕ 아님 — 이유를 함께 읽으세요.</span></div>
        <div class="tablewrap"><table class="x-cmp x-fit"><thead><tr><th>구성</th>${reqs.map(([, l]) => `<th scope="col">${e(l)}</th>`).join("")}<th>DBOC 지원</th><th></th></tr></thead><tbody>
        ${ARCH.map((a) => `<tr class="${pick === a.id ? "sel" : ""}"><th scope="row"><a href="#/explore/${a.id}">${e(a.name)}</a></th>${reqs.map(([k]) => `<td>${fitCell(a.fit[k])}<div class="small muted">${e(a.fit[k][1])}</div></td>`).join("")}<td>${badge(a)}</td><td><button type="button" data-pickarch="${a.id}" class="${pick === a.id ? "primary" : ""}">검토</button></td></tr>`).join("")}
        </tbody></table></div></section>
      <div id="review"></div>`;
    v.querySelectorAll("[data-req]").forEach((b) => b.addEventListener("click", () => { const k = b.dataset.req; want.has(k) ? want.delete(k) : want.add(k); draw(); }));
    v.querySelectorAll("[data-pickarch]").forEach((b) => b.addEventListener("click", () => { pick = b.dataset.pickarch; draw(); v.querySelector("#review").scrollIntoView({ behavior: reduced() ? "auto" : "smooth", block: "start" }); }));
    if (pick) v.querySelector("#review").innerHTML = reviewHTML(BY[pick], hosts, clusters);
  };
  draw();
}

function reviewHTML(a, hosts, clusters) {
  const flows = LAYERS.map(([k, l]) => { const ls = a.links.filter((x) => x.layers.includes(k) && x.k !== "group" && !x.dim && (x.init || "on") === "on");
    return ls.length ? `<li><b>${l}</b>: ${ls.map((x) => `${e(a.nodes.find((n) => n.id === x.f).name)} → ${e(a.nodes.find((n) => n.id === x.t).name)}${x.label ? ` (${e(x.label)})` : ""}`).join(", ")}</li>` : ""; }).join("");
  const gal = (a.groups || []).length && a.fam !== "protect" && a.links.some((l) => l.k === "group") ? `<li><b>복제·동기화</b>: ${e(a.groups[0].members.map((m) => a.nodes.find((n) => n.id === m).name).join(", "))}가 하나의 그룹으로 write-set을 주고받음</li>` : "";
  return `<h2 class="x-h2">3. 검토: ${e(a.name)}</h2>
    <div class="cols even">
      <section class="panel"><h3>구성도 (초기 상태)</h3>${SIMNOTE}${stage(a, initState(a)).svg}
        <h3 class="mt">데이터 흐름</h3><ul class="plain x-flows">${flows}${gal}</ul>
        <p><a class="btn" href="#/explore/${a.id}">동작 시나리오 보기</a> <a class="btn ghost" href="#/explore/${a.id}:lab">직접 실험</a></p></section>
      <div>${designReview(a)}${buildPath(a, hosts, clusters)}</div>
    </div>`;
}

/* What DBOC can actually do with this design, against the real inventory. Learning-only designs get no build button. */
function buildPath(a, hosts, clusters) {
  const s = SUPPORT[a.support.level];
  if (a.support.level === "learn") {
    return `<section class="panel x-build x-build-learn" data-build="learn"><h3>4. 구축</h3>
      <p><span class="st ${s.cls}"><i aria-hidden="true">${s.glyph}</i>${e(s.label)}</span> <span class="muted small">${e(a.support.phase)}</span></p>
      <div class="callout info"><p>DBOC는 이 구성을 자동 구축하지 않습니다. ${e(a.support.detail)}</p><p class="small">구축 버튼을 제공하지 않으며, 위 검토 내용은 직접 구축하거나 향후 단계 개발 시 참고하는 설계 자료입니다.</p></div></section>`;
  }
  const real = `<span class="x-realtag">실제 서버</span>`;
  if (!hosts) return `<section class="panel x-build" data-build="${a.support.level}"><h3>4. 구축 ${real}</h3><div class="callout bad">서버 목록을 읽지 못했습니다.</div></section>`;
  const trusted = hosts.filter((h) => h.hostkey_fingerprint), ready = hosts.filter((h) => h.state === "ready"), free = trusted.filter((h) => !h.services.length);
  const repl = (clusters || []).filter((c) => c.topology === "replication");
  const inv = `<ul class="plain x-inv"><li>등록 서버 <b class="num">${hosts.length}</b> · 호스트 키 신뢰 <b class="num">${trusted.length}</b> · Preflight 통과(준비됨) <b class="num">${ready.length}</b> · DB 서비스가 없는 신뢰 서버 <b class="num">${free.length}</b></li>
    ${(clusters || []).map((c) => `<li>클러스터 <a href="#/topology">${e(c.name)}</a> — ${e(c.topology)} · 노드 ${c.services.length}대 (${c.services.map((x) => `${e(x.host_name)} ${e(x.role || "")}`).join(", ")})</li>`).join("")}</ul>`;
  const step = (t, href, ok, note) => `<li class="${ok ? "ok" : ""}"><span class="st ${ok ? "good" : "none"}"><i aria-hidden="true">${ok ? "✓" : "•"}</i>${ok ? "충족" : "할 일"}</span> <a href="${href}">${e(t)}</a>${note ? ` <span class="muted small">${e(note)}</span>` : ""}</li>`;
  let steps = "";
  if (a.id === "standalone") {
    steps = step("서버 등록·호스트 키 신뢰", "#/inventory", trusted.length > 0, `${trusted.length}대 신뢰`)
      + step("Preflight", "#/inventory", ready.length > 0 || hosts.some((h) => h.services.length), "OS·저장소·포트·기존 MariaDB 점검")
      + step("Standalone 구축 계획 → 승인 → 실행", "#/deploy", false, free.length ? `후보 ${free.length}대` : "DB 서비스가 없는 신뢰 서버가 없습니다");
  } else if (a.id === "primary-replica") {
    const r = repl[0];
    steps = step("서버 등록·호스트 키 신뢰 (2대 이상)", "#/inventory", trusted.length >= 2, `${trusted.length}대 신뢰`)
      + step("Standalone으로 첫 노드 구축 (Primary가 됨)", "#/deploy", hosts.some((h) => h.services.length), "")
      + step("첫 Replica 추가: 아직 화면에 없음, API로 계획 (GTID·TLS·시딩). 두 번째부터 클러스터 화면", "#/topology", !!r, r ? `${r.name}: ${r.services.length}대` : "")
      + step("복제·일관성 점검, Switchover·Failover·재합류", "#/topology", false, "실제 클러스터에서 계획·승인 후 실행")
      + `<li class="faint small">앱 접속: '접속 계층'에서 ProxySQL을 앞에 두면 Primary가 바뀌어도 앱 주소는 그대로입니다(VIP는 미구현).</li>`;
  } else if (a.id === "galera-3") {
    const g = (clusters || []).find((c) => c.topology === "galera"), r = repl.find((c) => c.services.length >= 3);
    steps = step("서버 등록·호스트 키 신뢰 (3대, 홀수)", "#/inventory", trusted.length >= 3, `${trusted.length}대 신뢰`)
      + step("Standalone 구축 + Replica 추가 2회(첫 번째는 API)로 3노드 복제 클러스터", "#/topology", !!r || !!g, r ? `${r.name}: ${r.services.length}대` : g ? "이미 Galera로 전환됨" : "")
      + step("클러스터 화면 'Galera로 전환' — 사전 점검(패키지·포트·디스크·InnoDB·복제 따라잡음) → 계획 → 원본 호스트 이름으로 승인", "#/topology", !!g, g ? `${g.name}: Galera ${g.services.length}대` : "관리자 전용")
      + step("멤버십·쿼럼 관측, 점검(교차 쓰기·CHECKSUM·충돌 시험), 노드 중지·장애 주입, 복구(Bootstrap), 강제 SST", "#/topology", false, "실제 클러스터에서 계획·승인 후 실행")
      + `<li class="faint small">빈 서버에서 바로 Galera를 만드는 경로, 네트워크 분할 시험, Galera 트래픽·SST 암호화, VIP는 포함되지 않습니다. ProxySQL 접속 계층은 '접속 계층'에서 추가합니다.</li>`;
  } else if (a.id === "backup-dr") {
    steps = step("복제 클러스터의 Replica에서 백업", "#/backup", repl.length > 0, "SQL 스레드 정지로 GTID 시점 고정")
      + step("예약 백업·보관 개수 정책·자동 복원 검증", "#/backup", false, "정책이 만든 백업만 정리")
      + step("격리 인스턴스 복원 검증", "#/backup", false, "체크섬·행 수 비교")
      + step("범위 지정 복원 (복원 전 자동 백업, 관리자 승인)", "#/backup", false, "")
      + `<li class="faint small">미지원: 오프사이트 보관, binlog PITR, 물리 백업, DR 사이트 구성.</li>`;
  } else if (a.id === "proxysql") {
    const target = (clusters || []).filter((c) => ["replication", "galera"].includes(c.topology) && c.services.length >= 2);
    steps = step("복제(2대 이상) 또는 Galera 클러스터", "#/topology", target.length > 0, target.map((c) => `${c.name} (${c.topology})`).join(", "))
      + step("'접속 계층'에서 ProxySQL 서버 1~2대 선택 → 사전 점검 → 계획 → 승인", "#/proxy", false, "공식 저장소 3.0.x, 기존 ProxySQL이 있으면 건드리지 않음")
      + step("앱을 ProxySQL 주소(6033)로 전환, 앱 사용자 추가", "#/proxy", false, "두 Proxy 주소를 모두 알려 재연결하게 함")
      + step("라우팅 점검·트래픽 시험·드레인·역할 변경 추종 확인", "#/proxy", false, "실측 결과가 작업 기록으로 남음")
      + `<li class="faint small">미지원: Keepalived VIP, ProxySQL 전용 서버 배치, 관리 인터페이스 TLS·방화벽 제한, GTID 인과 읽기(ProxySQL 3.0.12+ binlog reader).</li>`;
  }
  return `<section class="panel x-build" data-build="${a.support.level}"><h3>4. 구축 ${real}</h3>
    <p><span class="st ${s.cls}"><i aria-hidden="true">${s.glyph}</i>${e(s.label)}</span> <span class="muted small">${e(a.support.detail)}</span></p>
    <h3 class="mt">지금 가진 것 (실측, 읽기 전용)</h3>${inv}
    <h3 class="mt">DBOC 구축 경로</h3><ol class="x-path">${steps}</ol>
    <p class="muted small">각 단계는 실제 운영 화면에서 계획 → 승인 → Job Engine 실행 → 검증 순서로 진행합니다. 이 설계 화면은 아무것도 실행하지 않습니다.</p></section>`;
}

/* ======================================================================
   Academy: missions + glossary
   ====================================================================== */
export async function viewAcademy(v, arg, helpers) {
  X = helpers;
  const terms = [];
  const seen = new Set();
  for (const a of ARCH) for (const [t, d] of a.learn.terms) { const k = t.toLowerCase(); if (!seen.has(k)) { seen.add(k); terms.push([t, d, a]); } }
  terms.sort((x, y) => x[0].localeCompare(y[0], "ko"));
  v.innerHTML = `${X.page("학습 과제·용어", "설계서 Academy 과제를 시뮬레이션 시나리오와 연결했습니다. DBOC가 실제로 보여 줄 수 있는 과제는 실제 운영 화면 링크를 함께 둡니다.")}
    ${flowStrip("learn")}
    <section class="panel flush"><div class="section-head x-pad"><h3>과제</h3><span class="muted small">질문을 먼저 예상해 보고 시나리오를 단계별로 진행하세요.</span></div>
      <div class="tablewrap"><table class="x-tbl x-missions"><thead><tr><th>질문</th><th>시뮬레이션</th><th>실제 서버에서 확인</th></tr></thead><tbody>
      ${MISSIONS.map((m) => { const a = BY[m.arch], sc = a.scenarios.find((s) => s.id === m.sc);
        return `<tr><td>${e(m.q)}</td><td><a href="#/explore/${a.id}:${sc.id}">${e(a.name)} — ${e(sc.title)}</a></td><td>${m.real ? `<a href="${m.real}" data-real-link>${e(m.realNote)}</a>` : `<span class="faint small">DBOC 미지원 구성 — 시뮬레이션으로만</span>`}</td></tr>`; }).join("")}
      </tbody></table></div></section>
    <section class="panel"><div class="section-head"><h3>용어</h3><input id="gq" type="search" placeholder="용어 검색" aria-label="용어 검색"></div>
      <dl class="x-terms x-gloss" id="gl"></dl></section>
    <section class="panel"><h3>다른 학습 자료와의 연계</h3><p class="muted small">각 아키텍처 페이지의 개념·용어·확인 명령은 HackNyang Linux·DB 교육 과정, 강의 영상, HTML 교재에서 같은 구성 이름(예: <code>primary-replica</code>, <code>galera-3</code>)으로 연결할 수 있도록 고정 주소(<code>#/explore/&lt;구성&gt;</code>, <code>#/explore/&lt;구성&gt;:&lt;시나리오&gt;</code>)를 씁니다. 외부 강의·교재 연동 자체는 이번 범위에 포함하지 않았습니다.</p></section>`;
  const draw = (q) => { v.querySelector("#gl").innerHTML = terms.filter(([t, d]) => !q || (t + d).toLowerCase().includes(q)).map(([t, d, a]) => `<dt>${e(t)}</dt><dd>${e(d)} <a class="small" href="#/explore/${a.id}:learn">${e(a.name)}</a></dd>`).join("") || `<dd class="muted">일치하는 용어가 없습니다.</dd>`; };
  draw("");
  v.querySelector("#gq").addEventListener("input", (ev) => draw(ev.target.value.trim().toLowerCase()));
}
