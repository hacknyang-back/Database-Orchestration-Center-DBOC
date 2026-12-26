/* HackNyang DBOC — access layer (ProxySQL) screens. Loaded on first use (dynamic import, like the Explorer).
   Everything shown comes from /api/proxies (the collector reads ProxySQL's runtime tables every few seconds); a value
   that was not collected is shown as '미측정'. Every button creates an ordinary job (plan → approval → log → verify). */

const HG_LABEL = { writer: "쓰기(writer)", reader: "읽기(reader)", backup_writer: "대기 writer", offline: "제외(offline)" };
const LV = { good: ["good", "정상"], warn: ["warn", "주의"], bad: ["bad", "장애"], none: ["none", "미측정"] };
const SV = { ONLINE: "good", SHUNNED: "warn", OFFLINE_SOFT: "warn", OFFLINE_HARD: "bad" };
const SV_LABEL = { ONLINE: "ONLINE", SHUNNED: "SHUNNED (자동 제외)", OFFLINE_SOFT: "OFFLINE_SOFT (드레인)", OFFLINE_HARD: "OFFLINE_HARD (격리)" };
const POLICY_LABEL = {
  read_split: ["읽기 분리", "SELECT를 reader hostgroup으로 보냅니다. 끄면 모든 쿼리가 writer로 갑니다."],
  reads_on_writer: ["writer도 읽기 담당", "Replica가 모두 빠져도 읽기가 writer에서 계속됩니다."],
  max_lag_s: ["최대 복제 지연(초)", "복제: Seconds_Behind_Master가 이 값보다 크면 그 Replica를 읽기에서 뺍니다 (0 = 끔). NULL(IO 끊김)은 60초로 간주."],
  max_writers: ["동시 writer 수", "Galera: 쓰기를 받는 노드 수. 1이면 인증 충돌(1213)이 생기지 않습니다."],
  max_transactions_behind: ["최대 수신 대기열", "Galera: wsrep_local_recv_queue가 이보다 크면 읽기에서 뺍니다."],
};
let H = null;  // helpers from app.js: { esc, api, page, toast, status, ago, fmtTs, fmtNum, empty, me, canChange, addTimer, jobState }

const e = (v) => H.esc(v);
const st = (lvl, label, big = false) => `<span class="st ${lvl}${big ? " big" : ""}"><i aria-hidden="true">${{ good: "✓", warn: "!", bad: "✕", info: "•", none: "" }[lvl] || ""}</i>${e(label)}</span>`;
const lv = (l, big) => st(...(LV[l] || LV.none), big);
const srv = (s) => st(SV[s] || "none", SV_LABEL[s] || s || "-");

function nameMap(d) { return Object.fromEntries((d.members || []).map((m) => [m.address, m.host_name])); }

async function go(path, body, out) {
  try { const j = await H.api(path, { method: "POST", body }); location.hash = `#/jobs/${j.id}`; }
  catch (err) {
    const d = err.detail && typeof err.detail === "object" ? err.detail : null;
    const html = `<div class="callout small"><b>${e(d ? d.message : err.message)}</b>${d && d.reasons && d.reasons.length ? `<ul>${d.reasons.map((r) => `<li>${e(r)}</li>`).join("")}</ul>` : ""}<p class="muted">계획을 만들지 않았습니다. 원격 서버는 바뀌지 않았습니다.</p></div>`;
    if (out) { out.classList.remove("hidden"); out.innerHTML = html; } else H.toast(d ? d.message : err.message, true);
  }
}

/* ---------------- path diagram: app → proxies → databases ---------------- */
function pathGraph(d) {
  const names = nameMap(d), ins = d.instances, ms = d.members || [];
  const W = 720, H_ = 300, nw = 150, nh = 54;
  const xs = (n, w) => Array.from({ length: n }, (_, i) => (W / n) * i + (W / n - w) / 2);
  const pxX = xs(ins.length, nw), dbX = xs(ms.length, nw), appX = W / 2 - 80;
  // per database: role it plays in each instance's live view
  const roleOf = (inst, addr) => {
    const v = inst.observed?.view; if (!inst.observed?.admin_ok || !v) return null;
    const r = {};
    for (const [hg, xs_] of Object.entries(v)) for (const x of xs_) if (x.host === addr) r[hg] = x.status;
    return r;
  };
  let edges = "", labels = "";
  ins.forEach((inst, i) => {
    const x1 = pxX[i] + nw / 2, y1 = 112 + nh;
    ms.forEach((m, k) => {
      const r = roleOf(inst, m.address); if (!r) return;
      const w = r.writer === "ONLINE", rd = r.reader === "ONLINE";
      const cls = w ? "good" : rd ? "info" : (r.writer || r.reader || r.backup_writer || r.offline) ? "bad" : "";
      if (!cls) return;
      edges += `<line class="rg-edge ${cls}" x1="${x1}" y1="${y1}" x2="${dbX[k] + nw / 2}" y2="226"/>`;
    });
  });
  ms.forEach((m, k) => {
    const rs = ins.map((i) => roleOf(i, m.address)).filter(Boolean);
    const w = rs.some((r) => r.writer === "ONLINE"), rd = rs.some((r) => r.reader === "ONLINE");
    const bw = rs.some((r) => r.backup_writer === "ONLINE");
    const out = rs.length && !w && !rd;
    const role = !rs.length ? "미측정" : [w && "쓰기", rd && "읽기", bw && !w && "대기 writer", out && "제외"].filter(Boolean).join("·");
    const cls = !rs.length ? "" : out ? "bad" : rs.some((r) => Object.values(r).some((s) => s !== "ONLINE") && !(r.writer === "SHUNNED" && r.backup_writer === "ONLINE")) ? "warn" : "good";
    labels += `<g class="rg-node ${cls}"><rect x="${dbX[k]}" y="226" width="${nw}" height="${nh}" rx="9"/>
      <text class="rg-name" x="${dbX[k] + 12}" y="248">${e(m.host_name)}</text><text class="rg-role" x="${dbX[k] + nw - 10}" y="248" text-anchor="end">DB</text>
      <text class="rg-sub" x="${dbX[k] + 12}" y="268">${e(role)}</text></g>`;
  });
  const pnodes = ins.map((inst, i) => {
    const o = inst.observed || {};
    const cls = { good: "good", warn: "warn", bad: "bad" }[o.level] || "";
    const sub = o.admin_ok ? `${o.qps == null ? "QPS 미측정" : `${H.fmtNum(o.qps)} q/s`} · 연결 ${o.globals?.Client_Connections_connected ?? "?"}` : (o.service ? `systemd ${o.service}` : "미측정");
    return `<g class="rg-node ${cls}"><rect x="${pxX[i]}" y="112" width="${nw}" height="${nh}" rx="9"/>
      <text class="rg-name" x="${pxX[i] + 12}" y="134">${e(inst.host_name)}</text><text class="rg-role" x="${pxX[i] + nw - 10}" y="134" text-anchor="end">:${inst.port}</text>
      <text class="rg-sub" x="${pxX[i] + 12}" y="154">${e(sub)}</text></g>
      <line class="rg-edge" x1="${appX + 80}" y1="62" x2="${pxX[i] + nw / 2}" y2="112"/>`;
  }).join("");
  return `<svg class="rgraph" viewBox="0 0 ${W} ${H_}" role="img" aria-label="애플리케이션에서 ProxySQL을 거쳐 데이터베이스로 가는 경로">
    <g class="rg-node info"><rect x="${appX}" y="12" width="160" height="50" rx="9"/><text class="rg-name" x="${appX + 12}" y="34">애플리케이션</text>
      <text class="rg-sub" x="${appX + 12}" y="52">주소 목록 ${e(ins.map((i) => i.host_name).join(", "))}</text></g>
    ${pnodes}${edges}${labels}
  </svg>
  <p class="small muted">위에서부터 애플리케이션 → ProxySQL(접속 계층) → 데이터베이스(복제·Galera는 DB가 담당). 선: <span class="st good"><i aria-hidden="true">✓</i>쓰기 경로</span> <span class="st info"><i aria-hidden="true">•</i>읽기 경로</span> <span class="st bad"><i aria-hidden="true">✕</i>제외(SHUNNED·OFFLINE)</span> — 각 ProxySQL의 runtime_mysql_servers 그대로입니다.</p>`;
}

/* ---------------- routing table: backend × instance ---------------- */
function routingTable(d) {
  const ms = d.members || [];
  const cell = (inst, m) => {
    const o = inst.observed || {};
    if (!o.admin_ok) return `<td class="muted small">미측정</td>`;
    const parts = [];
    let used = 0, q = 0, err = 0;
    for (const [hg, xs] of Object.entries(o.view || {})) for (const x of xs) if (x.host === m.address) {
      parts.push(`<div>${e(HG_LABEL[hg] || hg)} ${srv(x.status)}</div>`);
      used += x.conn_used || 0; q += x.queries || 0; err += x.conn_err || 0;
    }
    const mon = (o.monitor || {})[m.address] || {};
    const monErr = mon.connect_error || mon.ping_error || (d.cluster?.topology === "galera" ? mon.galera_error : mon.read_only_error || mon.lag_error);
    const galera = d.cluster?.topology === "galera";   // monitor logs keep rows from an earlier topology: show only what applies now
    const lag = !galera && mon.repl_lag != null && mon.repl_lag !== "" ? `지연 ${e(mon.repl_lag)}초` : null;
    return `<td class="small">${parts.join("") || '<span class="muted">구성에 없음</span>'}
      <div class="muted">사용 연결 ${used} · 쿼리 ${q}${err ? ` · 연결 오류 ${err}` : ""}${lag ? ` · ${lag}` : ""}${galera && mon.wsrep_state != null ? ` · wsrep 상태 ${e(mon.wsrep_state)}${mon.recv_queue != null ? `, 수신 대기열 ${e(mon.recv_queue)}` : ""}` : ""}</div>
      ${monErr ? `<div class="bad-text">모니터: ${e(String(monErr).slice(0, 140))}</div>` : ""}</td>`;
  };
  return `<div class="tablewrap"><table><thead><tr><th>DB 백엔드</th>${d.instances.map((i) => `<th>${e(i.host_name)} ProxySQL의 판단</th>`).join("")}${H.canChange() ? "<th>운영</th>" : ""}</tr></thead><tbody>
    ${ms.map((m) => `<tr><td><b>${e(m.host_name)}</b><div class="mono small muted">${e(m.address)}:${m.port}</div>${(d.drained || []).includes(m.id) ? '<span class="tag">드레인 지정</span>' : ""}</td>
      ${d.instances.map((i) => cell(i, m)).join("")}
      ${H.canChange() ? `<td class="nowrap">${(d.drained || []).includes(m.id) ? `<button class="small-btn" data-bk="online" data-sid="${m.id}">복귀</button>` : `<button class="small-btn" data-bk="drain" data-sid="${m.id}">드레인</button>`}</td>` : ""}</tr>`).join("")}
  </tbody></table></div>
  <p class="small muted">SHUNNED는 ProxySQL 모니터가 스스로 뺀 상태(연결 실패·지연 초과·Galera 상태)이고 조건이 풀리면 스스로 돌아옵니다. OFFLINE_SOFT는 운영자 드레인, OFFLINE_HARD는 DBOC가 격리(fenced) 노드에 건 상태입니다.</p>`;
}

/* ---------------- instances ---------------- */
function instanceTable(d) {
  const can = H.canChange();
  return `<div class="tablewrap"><table><thead><tr><th>ProxySQL</th><th>판정</th><th>관리 인터페이스</th><th>버전</th><th>QPS</th><th>앱 연결</th><th>가동</th>${can ? "<th>서비스</th>" : ""}</tr></thead><tbody>
    ${d.instances.map((i) => { const o = i.observed || {}, g = o.globals || {};
      return `<tr><td><a href="#/hosts/${i.host_id}">${e(i.host_name)}</a><div class="mono small muted">${e(i.address)}:${i.port} (관리 ${i.admin_port})</div></td>
        <td>${lv(o.level)}<div class="small">${e(o.text || "")}</div></td>
        <td class="small">${o.admin_ok ? "응답" : o.admin_ok === false ? `응답 없음${o.service ? ` · systemd ${e(o.service)}` : " · systemd 미측정"}` : "미측정"}<div class="muted">${i.observed_age_s == null ? "" : `${Math.round(i.observed_age_s)}초 전`}</div></td>
        <td class="small mono nowrap">${e(o.version || i.version || "-")}</td><td class="num">${o.qps == null ? "미측정" : H.fmtNum(o.qps)}</td>
        <td class="num">${g.Client_Connections_connected ?? "미측정"}</td><td class="small nowrap">${g.ProxySQL_Uptime != null ? `${Math.round(g.ProxySQL_Uptime / 60)}분` : "미측정"}</td>
        ${can ? `<td class="nowrap"><select data-psact="${i.id}" aria-label="${e(i.host_name)} ProxySQL 서비스 동작"><option value="start">시작</option><option value="restart">재시작</option><option value="stop">중지</option>
          ${i.lab_safe ? '<option value="crash">장애 주입: 작업 프로세스 kill</option><option value="crash-hold">장애 주입: 전체 kill·정지 유지</option>' : ""}</select> <button class="small-btn" data-psgo="${i.id}">계획</button></td>` : ""}</tr>`; }).join("")}
  </tbody></table></div>`;
}

/* ---------------- policy & rules ---------------- */
function policyPanel(d) {
  const p = d.policy, adm = H.me().role === "admin", galera = d.cluster?.topology === "galera";
  const rules = (d.instances.find((i) => i.observed?.rules) || {}).observed?.rules || [];
  const keys = galera ? ["read_split", "reads_on_writer", "max_writers", "max_transactions_behind"] : ["read_split", "reads_on_writer", "max_lag_s"];
  return `<div class="cols even">
    <div><h3>라우팅 정책</h3>
      <form id="polf">${keys.map((k) => { const [l, help] = POLICY_LABEL[k];
        return `<div class="pfield">${typeof p[k] === "boolean"
          ? `<label class="inl"><input type="checkbox" name="${k}" ${p[k] ? "checked" : ""} ${adm ? "" : "disabled"}> ${e(l)}</label>`
          : `<label class="inl">${e(l)} <input type="number" name="${k}" min="${k === "max_writers" ? 1 : 0}" value="${e(p[k])}" ${adm ? "" : "disabled"}></label>`}<p class="small muted">${e(help)}</p></div>`; }).join("")}
        ${adm ? '<button class="primary">정책 변경 계획</button>' : ""}</form>
      <div class="callout info small"><b>Read-after-Write</b> — 읽기 분리 상태에서 방금 쓴 행을 다른 연결의 SELECT로 읽으면 Replica(또는 동기화 전 Galera 노드)가 아직 받지 못했을 수 있습니다.
        그 SELECT에 <span class="mono">/* ${e(d.writer_hint)} */</span> 주석을 붙이면 writer로 갑니다. 트랜잭션(BEGIN…COMMIT) 안의 쿼리는 모두 writer에 머뭅니다(transaction_persistent).
        ProxySQL 3.0.12부터는 DB 노드마다 binlog reader를 두면 MariaDB에서도 GTID 기반 인과 읽기를 쓸 수 있지만, DBOC는 이를 구성하지 않으므로 자동 보장은 없습니다.</div></div>
    <div><h3>쿼리 규칙 (DBOC 소유 100–299)</h3>
      ${rules.length ? `<div class="tablewrap"><table><thead><tr><th>#</th><th>규칙</th><th>대상</th><th>적중</th></tr></thead><tbody>${rules.map((r) => `<tr><td class="num">${e(r.id)}</td><td class="small">${e(String(r.comment || "").replace(/^dboc: /, ""))}${String(r.active) === "0" ? ' <span class="tag">꺼짐</span>' : ""}</td>
        <td class="small">${r.dest == null || r.dest === "" ? "경로 변경 없음" : e({ 10: "writer", 20: "reader" }[r.dest] || r.dest)}</td><td class="num">${e(r.hits ?? "-")}</td></tr>`).join("")}</tbody></table></div>
        <p class="small muted">적중 수는 ProxySQL 재시작·규칙 재적용 때 0으로 돌아갑니다. 규칙에 걸리지 않은 쿼리(INSERT/UPDATE 등)는 사용자 기본 hostgroup인 writer로 갑니다.</p>` : '<p class="small muted">규칙 관측 없음</p>'}</div>
  </div>`;
}

/* ---------------- tests: probe + traffic ---------------- */
function trafficChart(t) {
  const tl = t && t.timeline; if (!tl || !tl.length) return "";
  const W = 720, H_ = 120, n = tl.length, bw = W / n;
  const max = Math.max(1, ...tl.map((b) => b.w_ok + b.w_err));
  const bars = tl.map((b, i) => {
    const hOk = (b.w_ok / max) * 90, hErr = (b.w_err / max) * 90;
    return `<rect class="tbar ok" x="${(i * bw + 1).toFixed(1)}" y="${(100 - hOk).toFixed(1)}" width="${Math.max(1, bw - 2).toFixed(1)}" height="${hOk.toFixed(1)}"><title>+${+b.s}초: 성공 ${+b.w_ok}, 실패 ${+b.w_err}, 경유 ${e(b.via || "-")}, 실행 ${e(b.backend || "-")}</title></rect>`
      + (b.w_err ? `<rect class="tbar err" x="${(i * bw + 1).toFixed(1)}" y="102" width="${Math.max(1, bw - 2).toFixed(1)}" height="${Math.max(3, hErr / 3).toFixed(1)}"><title>+${b.s}초 실패 ${b.w_err}</title></rect>` : "");
  }).join("");
  return `<svg class="rgraph tchart" viewBox="0 0 ${W} ${H_}" role="img" aria-label="초당 쓰기 성공과 실패">${bars}
    <line class="rg-edge" x1="0" x2="${W}" y1="100.5" y2="100.5"/><text class="rg-elabel" x="2" y="118">0초</text><text class="rg-elabel" x="${W - 2}" y="118" text-anchor="end">${n}초</text></svg>
    <p class="small muted">막대: 초당 성공한 쓰기(파랑) · 아래 붉은 표시 <span class="st bad"><i aria-hidden="true">✕</i>실패한 쓰기</span>. 막대에 마우스를 올리면 그 초의 경유 Proxy와 실행 노드가 보입니다.</p>`;
}

function testsPanel(d) {
  const can = H.canChange();
  const check = d.jobs.find((j) => j.type === "proxy-check" || (j.type === "proxy-configure" && j.probes) || (j.type === "proxy-deploy" && j.probes));
  const traffic = d.jobs.find((j) => j.type === "proxy-traffic" && j.traffic);
  const probes = check && check.probes ? Object.entries(check.probes) : [];
  const dist = (x) => Object.entries(x || {}).map(([k, v]) => `${({ read: "읽기", tx: "트랜잭션", lock: "잠금 읽기", hint: "힌트", write: "쓰기" })[k] || k}: ${Object.entries(v).map(([n, c]) => `${n} ${c}`).join(", ")}`).join(" · ");
  const t = traffic && traffic.traffic;
  return `<div class="cols even">
    <div><h3>라우팅 점검</h3>
      <p class="small muted">DBOC 전용 계정(${e(d.probe_user)})으로 각 ProxySQL에 앱처럼 접속해 쓰기·읽기·트랜잭션·잠금 읽기·힌트·Read-after-Write를 실행하고, 실제로 어느 DB가 실행했는지(@@report_host) 기록합니다. DBOC 프로브 테이블만 씁니다.</p>
      ${can ? '<button data-pcheck>라우팅 점검 실행</button>' : ""}
      ${check ? `<p class="small mt">${H.status(H.jobState, check.status)} <a href="#/jobs/${check.id}">작업 #${check.id}</a> · ${H.ago(check.finished_at || check.created_at)}</p>
        ${probes.map(([n, r]) => `<div class="callout ${r.ok ? "good" : "bad"} small"><b>${e(n)}</b> ${r.ok ? "정상" : "문제"} — writer ${e((r.writer || []).join(", ") || "-")}, reader ${e((r.readers || []).join(", ") || "-")}<br>${e(dist(r.distribution))}
          ${r.raw ? `<br>쓴 직후 다른 쿼리로 읽기: ${r.raw.n}회 중 ${r.raw.stale}회 안 보임${r.raw.stale ? ` (${e((r.raw.stale_backends || []).join(", "))})` : ""} · 힌트 사용 시 ${r.raw.hint_stale}회` : ""}
          ${(r.problems || []).length ? `<br>${e(r.problems.join("; "))}` : ""}${r.error ? `<br>${e(r.error)}` : ""}</div>`).join("")}
        ${check.client ? `<p class="small">여러 주소를 아는 앱: ${check.client.connected_via ? `${e(check.client.connected_via)}로 연결 (${check.client.seconds}초)` : "연결 실패"}${(check.client.skipped || []).length ? ` · 건너뜀 ${e(check.client.skipped.join("; "))}` : ""}</p>` : ""}` : '<p class="small muted">아직 점검하지 않았습니다.</p>'}</div>
    <div><h3>트래픽 시험</h3>
      <p class="small muted">초당 N회 쓰기+읽기를 반복하고, 연결이 끊기면 다른 Proxy 주소로 다시 붙습니다(VIP 없음). 잠금 없이 실행되므로 돌아가는 동안 Switchover·서비스 중지 같은 작업을 실행해 앱이 겪는 중단을 잴 수 있습니다. 끝나면 응답받은 쓰기가 모두 남아 있는지 확인합니다.</p>
      ${can ? `<form id="trf" class="row wrap"><label class="inl">시간(초) <input name="seconds" type="number" min="10" max="600" value="60"></label><label class="inl">초당 <input name="rate" type="number" min="1" max="50" value="5"></label><button>트래픽 시험 시작</button></form>` : ""}
      ${traffic ? `<p class="small mt">${H.status(H.jobState, traffic.status)} <a href="#/jobs/${traffic.id}">작업 #${traffic.id}</a> · ${H.ago(traffic.finished_at || traffic.created_at)}</p>
        ${t ? `<dl class="plan-meta"><dt>시도</dt><dd>${t.attempts ?? "-"} (성공 ${t.acked ?? "-"}, 실패 ${t.failed ?? "-"})</dd>
          <dt>최장 중단</dt><dd>${(t.gaps || []).length ? `${Math.max(...t.gaps.map((g) => g.seconds)).toFixed(1)}초 (${t.gaps.length}회)` : "없음"}</dd>
          <dt>Proxy 전환</dt><dd>${(t.switches || []).length ? e(t.switches.map((s) => `+${s.t}초 ${s.from}→${s.to}`).join(", ")) : "없음"}</dd>
          <dt>응답받은 쓰기 손실</dt><dd>${t.lost_acked == null ? "확인 전" : t.lost_acked.length ? st("bad", `${t.lost_acked.length}건`) : st("good", "0건")}</dd>
          <dt>실행 노드</dt><dd>${e(Object.entries(t.writes_by_backend || {}).map(([k, v]) => `${k} ${v}`).join(", ") || "-")}</dd></dl>${trafficChart(t)}` : ""}` : '<p class="small muted">아직 실행하지 않았습니다.</p>'}</div>
  </div>`;
}

/* ---------------- users ---------------- */
function usersPanel(d) {
  const adm = H.me().role === "admin";
  return `<div class="tablewrap"><table><thead><tr><th>사용자</th><th>DB</th><th>권한</th><th>추가</th>${adm ? "<th></th>" : ""}</tr></thead><tbody>
    ${d.users.map((u) => `<tr><td class="mono">${e(u.name)}${u.removing ? ` <span class="tag">제거가 끝나지 않음 <a href="#/jobs/${+u.removing}">#${+u.removing}</a></span>` : ""}</td><td class="mono">${e(u.database)}</td><td>${u.privileges === "rw" ? "읽기·쓰기" : "읽기 전용"}</td><td class="small">${H.fmtTs(u.created)} <a href="#/jobs/${u.job}">#${u.job}</a></td>
      ${adm ? `<td><button class="small-btn danger" data-urm="${e(u.name)}">제거 계획</button></td>` : ""}</tr>`).join("") || `<tr><td colspan="5" class="muted small">DBOC로 만든 앱 사용자가 없습니다. (내부 프로브 계정 ${e(d.probe_user)}만 있음)</td></tr>`}
  </tbody></table></div>
  ${adm ? `<form id="uaf" class="row wrap mt" autocomplete="off"><label class="inl">사용자 <input name="username" required pattern="[a-z][a-z0-9_]{2,31}" maxlength="32"></label>
    <label class="inl">DB <input name="database" required maxlength="64"></label>
    <label class="inl">권한 <select name="privileges"><option value="rw">읽기·쓰기</option><option value="ro">읽기 전용</option></select></label>
    <label class="inl">비밀번호 <input name="password" type="password" required minlength="12" maxlength="128" autocomplete="new-password"></label><button>추가 계획</button></form>
    <p class="small muted">모든 DB 노드에 <span class="mono">사용자@Proxy 주소</span> 계정을 만들고(sql_log_bin=0, 해시) ProxySQL에도 같은 해시를 등록합니다. 평문 비밀번호는 어디에도 저장하지 않습니다.</p>` : ""}`;
}

/* ---------------- deploy form (no layer yet) ---------------- */
function deployForm(clusters, hosts, layers) {
  const free = clusters.filter((c) => c.mode === "managed" && ["replication", "galera"].includes(c.topology) && !layers.some((l) => l.cluster?.id === c.id));
  if (H.me().role !== "admin") return "";
  if (!free.length) return `<p class="small muted">접속 계층을 새로 둘 수 있는 클러스터가 없습니다 (관리 중인 복제/Galera 클러스터당 1개).</p>`;
  const cand = hosts.filter((h) => h.hostkey_fingerprint && ["ready", "operational"].includes(h.state));
  return `<form id="pdf" class="form"><label>클러스터 <select name="cluster">${free.map((c) => `<option value="${c.id}">${e(c.name)} (${e(c.topology)})</option>`).join("")}</select></label>
    <fieldset><legend class="small">ProxySQL을 설치할 서버 (1~2대)</legend>${cand.map((h) => `<label class="inl"><input type="checkbox" name="host" value="${h.id}"> ${e(h.name)} <span class="muted small">${e(h.address)}${(h.services || []).length ? " · DB와 같은 서버" : ""}</span></label>`).join("")}</fieldset>
    <button class="primary">사전 점검·계획</button></form><div class="hidden" id="pdout"></div>
    <p class="small muted">사전 점검(원격 변경 없음): OS, 기존 ProxySQL·포트 사용, 메모리·디스크, 저장소 접근. 통과하면 계획이 만들어지고 첫 서버 이름을 입력해 승인해야 설치합니다. 이미 DBOC 마커 없는 ProxySQL이 있으면 건드리지 않습니다.</p>`;
}

/* ---------------- pages ---------------- */
function layerTiles(layers) {
  return layers.map((l) => `<a class="tile ${({ good: "good", warn: "warn", bad: "bad" })[l.verdict] || ""} proxytile" href="#/proxy/${l.id}">
      <div class="tile-top"><div><div class="tile-name">${e(l.name)}</div><div class="tile-addr">→ ${e(l.cluster?.name || "?")} (${e(l.cluster?.topology || "?")})</div></div>${lv(l.status === "active" ? l.verdict : "none")}</div>
      <div class="tile-role"><b>ProxySQL ${e(l.series || "")}</b><span class="muted small">${l.instances.map((i) => `${e(i.host_name)}:${i.port}`).join(", ")}</span>${l.status !== "active" ? `<span class="tag">${e(l.status)}</span>` : ""}${l.stale_topology ? '<span class="tag">재구성 필요</span>' : ""}</div>
      <dl>${l.instances.map((i) => `<div><dt>${e(i.host_name)}</dt><dd>${lv(i.observed?.level)}</dd></div>`).join("")}<div><dt>관측</dt><dd>${l.observed_age_s == null ? "없음" : `${Math.round(l.observed_age_s)}초 전`}</dd></div></dl></a>`).join("")
      || `<section class="panel">${H.empty("접속 계층이 없습니다", "<p>앱은 지금 DB 주소(3306)에 직접 접속합니다. 아래에서 ProxySQL을 구축하면 앱 접속 주소가 ProxySQL로 바뀝니다(기존 직접 접속은 그대로 동작).</p>")}</section>`;
}

export async function viewProxyList(v, _arg, helpers) {
  H = helpers;
  const [layers, clusters, hosts] = await Promise.all([H.api("/proxies"), H.api("/clusters"), H.api("/hosts")]);
  v.innerHTML = `${H.page("접속 계층", "앱은 ProxySQL(6033)에 접속하고, ProxySQL이 쿼리를 쓰기/읽기 대상으로 나눕니다. 승격·복구는 DB 쪽 작업(Switchover·Failover·Galera 복구)이 하고, ProxySQL은 관측한 역할(read_only·wsrep 상태)을 따라갑니다.")}
    <div id="pxtiles">${layerTiles(layers)}</div>
    <section class="panel section"><div class="section-head"><h2>ProxySQL 구축</h2><span class="small muted">공식 저장소 3.0.x, 서명 키 고정</span></div>${deployForm(clusters, hosts, layers)}</section>
    <section class="panel section"><h2>범위와 한계</h2><ul class="small">
      <li>VIP(Keepalived)·HAProxy는 구성하지 않습니다. ProxySQL 2대의 주소를 앱이 모두 알고 재연결해야 Proxy 장애를 넘깁니다.</li>
      <li>ProxySQL을 DB 서버에 함께 두면 그 서버 장애 때 DB와 Proxy를 함께 잃습니다.</li>
      <li>ProxySQL은 승격하지 않습니다. 복제 Primary 장애 때 쓰기는 DBOC Failover가 끝날 때까지 실패합니다. Replica의 IO 스레드가 끊겨 지연이 NULL이 되면 ProxySQL은 이를 60초 지연(<code>mysql-monitor_slave_lag_when_null</code> 기본값)으로 보고 reader도 SHUNNED하므로, 그동안 읽기도 멈출 수 있습니다(4차 실측). <a href="#/explore/proxysql:failover">학습 시나리오</a></li>
      <li>ProxySQL Cluster는 설정(서버·규칙·사용자·변수)만 동기화합니다. 접속 고가용성은 앱의 다중 주소 재연결이나 VIP가 맡습니다. <a href="#/explore/proxysql:proxy-fail">학습 시나리오</a></li>
      <li>Galera에서는 writer 1대(max_writers=1)가 정책입니다. 원래 writer가 돌아오면 writer도 되돌아가고, 이전 writer에 붙어 있던 기존 세션은 끊길 때까지 그 노드에 남을 수 있습니다(4차 실측).</li>
      <li>관리 포트 6032는 Controller·피어 접속을 위해 LAN에 열립니다(무작위 자격 증명). 운영에서는 방화벽으로 Controller와 피어 Proxy 주소만 허용해야 합니다 — DBOC는 SSH 단절 위험이 있는 방화벽 변경을 하지 않습니다.</li>
      <li>트래픽 시험의 중단 시간·손실 건수는 이 환경의 시험 부하에서 잰 값입니다. 실제 서비스 영향은 연결 풀·드라이버 재연결·트랜잭션 길이에 따라 다릅니다.</li></ul></section>`;
  const f = v.querySelector("#pdf");
  if (f) f.addEventListener("submit", (ev) => { ev.preventDefault();
    const ids = [...f.querySelectorAll("input[name=host]:checked")].map((x) => +x.value);
    const out = v.querySelector("#pdout"); out.classList.remove("hidden"); out.innerHTML = '<p class="small muted">사전 점검 중… (원격 변경 없음)</p>';
    go(`/clusters/${f.cluster.value}/proxy`, { host_ids: ids }, out); });
  if (!v.isConnected) return;
  // only the tiles: the form below keeps what was filled in
  H.addTimer(async () => { const n = await H.api("/proxies").catch(() => null); if (n) v.querySelector("#pxtiles").innerHTML = layerTiles(n); }, 15000);
}

export async function viewProxy(v, id, helpers) {
  H = helpers;
  const d = await H.api(`/proxies/${id}`);
  const adm = H.me().role === "admin", can = H.canChange();
  const roles = d.role_jobs || [];
  v.innerHTML = `${H.page(`접속 계층 ${e(d.name)}`, `ProxySQL ${e(d.series || "")} → <a href="#/topology">${e(d.cluster?.name)}</a> (${e(d.cluster?.topology)}). 앱 접속 주소: <span class="mono">${e(d.instances.map((i) => `${i.address}:${i.port}`).join(", "))}</span>`,
      `<span id="pxlv">${lv(d.status === "active" ? d.verdict : "none", true)}</span><span class="small muted" id="pxage">${d.observed_age_s == null ? "관측 없음" : `관측 ${Math.round(d.observed_age_s)}초 전 · ${d.interval_s}초 간격`}</span>`)}
    ${d.status !== "active" ? `<div class="callout bad">계층 상태 ${e(d.status)} — 구축 작업이 끝나지 않았습니다. 같은 클러스터·서버로 다시 계획하면 끝난 단계는 건너뜁니다.</div>` : ""}
    ${d.stale_topology ? `<div class="callout bad"><b>재구성 필요</b> — 이 계층은 ${e(d.topology)}용으로 구성되어 있는데 클러스터는 지금 ${e(d.cluster?.topology)}입니다. ${adm ? '<button class="primary" data-reconf>지금 재구성 계획</button>' : ""}</div>` : ""}
    <div id="pxlive">${live(d)}</div>
    <section class="panel section"><div class="section-head"><h2>정책·규칙</h2></div>${policyPanel(d)}</section>
    <section class="panel section"><div class="section-head"><h2>점검·시험</h2></div><div id="pxtests">${testsPanel(d)}</div></section>
    <section class="panel section"><div class="section-head"><h2>앱 사용자</h2></div>${usersPanel(d)}</section>
    <div class="cols even">
      <section class="panel"><div class="section-head"><h2>역할 변경 후 따라가기</h2></div>
        <p class="small muted">Switchover·Failover·재합류·Galera 작업이 끝날 때 DBOC가 각 ProxySQL의 writer가 새 역할을 따라갔는지 확인한 기록입니다(DB 작업의 성패에는 영향 없음).</p>
        ${roles.length ? `<ul class="small plain">${roles.map((j) => `<li><a href="#/jobs/${j.id}">#${j.id}</a> ${e(j.title)} ${H.status(H.jobState, j.status)}<br>${j.proxy_follow ? Object.entries(j.proxy_follow).map(([n, x]) => n.startsWith("status:") ? `${e(n.slice(7))}: 백엔드 상태 ${e((x.changed || []).join(", "))}` : `${e(n)}: ${x.followed ? st("good", `따라감 ${x.seconds ?? "-"}초`) : x.followed === false ? st("bad", `writer ${(x.writer || []).join(",")}`) : st("none", x.error || "확인 안 함")}`).join("<br>") : '<span class="muted">기록 없음 (접속 계층 구축 전 작업)</span>'}</li>`).join("")}</ul>` : '<p class="small muted">아직 없습니다.</p>'}</section>
      <section class="panel"><div class="section-head"><h2>이벤트</h2><a class="small" href="#/events">전체 타임라인</a></div><div id="pxev">${events(d)}</div></section>
    </div>
    <section class="panel section"><div class="section-head"><h2>작업 기록</h2></div><ul class="small plain">${d.jobs.map((j) => `<li><a href="#/jobs/${j.id}">#${j.id}</a> ${e(j.title)} ${H.status(H.jobState, j.status)} <span class="muted">${H.fmtTs(j.created_at)}</span></li>`).join("") || '<li class="muted">없음</li>'}</ul></section>
    ${adm ? `<div class="actions section"><button class="danger" data-unreg>접속 계층 등록 해제 (DBOC 메타데이터만)</button><span class="small muted">영향 범위를 먼저 보여 줍니다. ProxySQL 서버는 계속 실행되고 앱 접속도 계속 받습니다.</span></div><div id="unreg-slot"></div>` : ""}`;

  const bind = () => {
    v.querySelectorAll("[data-bk]").forEach((b) => b.addEventListener("click", () => go(`/proxies/${d.id}/backend`, { service_id: +b.dataset.sid, action: b.dataset.bk })));
    v.querySelectorAll("[data-psgo]").forEach((b) => b.addEventListener("click", () => go(`/proxy-instances/${b.dataset.psgo}/service`, { action: v.querySelector(`[data-psact="${b.dataset.psgo}"]`).value })));
  };
  bind();
  v.querySelector("[data-unreg]")?.addEventListener("click", () => H.unregister(v.querySelector("#unreg-slot"), "proxies", d.id, () => { location.hash = "#/proxy"; }));
  v.querySelector("[data-reconf]")?.addEventListener("click", () => go(`/proxies/${d.id}/configure`, {}));
  v.querySelector("[data-pcheck]")?.addEventListener("click", () => go(`/proxies/${d.id}/check`, {}));
  v.querySelector("#trf")?.addEventListener("submit", (ev) => { ev.preventDefault(); const f = ev.target; go(`/proxies/${d.id}/traffic`, { seconds: +f.seconds.value, rate: +f.rate.value }); });
  v.querySelector("#polf")?.addEventListener("submit", (ev) => { ev.preventDefault(); const f = ev.target, body = {};
    for (const el of f.elements) if (el.name) body[el.name] = el.type === "checkbox" ? el.checked : +el.value;
    go(`/proxies/${d.id}/configure`, body); });
  v.querySelector("#uaf")?.addEventListener("submit", (ev) => { ev.preventDefault(); const f = ev.target;
    const body = { action: "add", username: f.username.value.trim(), database: f.database.value.trim(), privileges: f.privileges.value, password: f.password.value };
    f.password.value = ""; go(`/proxies/${d.id}/users`, body); });
  v.querySelectorAll("[data-urm]").forEach((b) => b.addEventListener("click", () => go(`/proxies/${d.id}/users`, { action: "remove", username: b.dataset.urm })));
  if (!can) v.querySelectorAll("[data-bk],[data-psgo]").forEach((b) => b.remove());

  if (!v.isConnected) return;
  H.addTimer(async () => {
    if (!location.hash.startsWith(`#/proxy/${id}`)) return;
    try { const n = await H.api(`/proxies/${id}`), busy = v.querySelector("#pxlive select:focus, #pxlive input:focus");
      v.querySelector("#pxage").textContent = n.observed_age_s == null ? "관측 없음" : `관측 ${Math.round(n.observed_age_s)}초 전 · ${n.interval_s}초 간격${busy ? " · 아래 표는 선택하는 동안 멈춤" : ""}`;
      v.querySelector("#pxlv").innerHTML = lv(n.status === "active" ? n.verdict : "none", true);
      if (busy) return;
      const chosen = [...v.querySelectorAll("[data-psact]")].map((s) => [s.dataset.psact, s.value]);
      v.querySelector("#pxlive").innerHTML = live(n); v.querySelector("#pxev").innerHTML = events(n);
      for (const [i, x] of chosen) { const s = v.querySelector(`[data-psact="${i}"]`); if (s) s.value = x; }
      bind(); } catch { /* next tick */ }
  }, 5000);
}

function live(d) {
  return `${(d.alerts || []).map((a) => `<div class="callout ${a.level === "bad" ? "bad" : ""} small"><b>${e(a.host || "")} ${e(a.what)}</b>${a.why ? ` — ${e(a.why)}` : ""}</div>`).join("")}
    <section class="panel"><div class="section-head"><h2>경로</h2><span class="small muted">ProxySQL Cluster 설정 동기화: ${d.cluster_sync == null ? "미측정" : d.cluster_sync ? "일치" : "불일치"}${d.expected_writer ? ` · DBOC 모델의 Primary ${e(d.expected_writer)}` : ""}</span></div>
      <div class="rgraph-wrap">${pathGraph(d)}</div></section>
    <section class="panel section"><div class="section-head"><h2>백엔드별 라우팅</h2><span class="small muted">hostgroup: writer 10 · reader 20${d.cluster?.topology === "galera" ? " · 대기 writer 30 · offline 40" : ""}</span></div>${routingTable(d)}</section>
    <section class="panel section"><div class="section-head"><h2>ProxySQL 인스턴스</h2></div>${instanceTable(d)}</section>`;
}

function events(d) {
  const ev = d.events || [];
  return ev.length ? `<ul class="timeline">${ev.slice(0, 15).map((x) => `<li><span class="dot ${e(x.severity)}"></span><b class="small">${e(x.title)}</b><span class="when"> ${H.fmtTs(x.ts)}</span>${x.detail ? `<p>${e(String(x.detail).slice(0, 300))}</p>` : ""}</li>`).join("")}</ul>` : '<p class="small muted">이벤트 없음</p>';
}

/* ---------------- operations timeline ---------------- */
const SRC = { proxysql: "접속 계층", galera: "Galera", backup: "백업", scheduler: "예약", host: "서버 상태", job: "작업" };
export async function viewEvents(v, _arg, helpers) {
  H = helpers;
  const rows = await H.api("/events?limit=300");
  v.innerHTML = `${H.page("운영 이벤트", "수집기가 관측한 상태 변화(ProxySQL 라우팅·Galera 구성원·서버 상태), 예약 작업, 끝난 작업을 한 줄로 모았습니다. 수집 간격 사이의 짧은 변화는 놓칠 수 있습니다.")}
    <div class="row wrap"><div class="seg" id="evsrc"><button class="on" data-s="">전체</button>${Object.entries(SRC).map(([k, l]) => `<button data-s="${k}">${l}</button>`).join("")}</div>
      <label class="inl small"><input type="checkbox" id="evbad"> 주의·장애만</label></div>
    <section class="panel section"><ul class="timeline" id="evl"></ul></section>`;
  let src = "";
  const draw = () => {
    const onlyBad = v.querySelector("#evbad").checked;
    const f = rows.filter((x) => (!src || x.source === src) && (!onlyBad || ["warn", "bad"].includes(x.severity)));
    v.querySelector("#evl").innerHTML = f.map((x) => {
      const link = x.scope?.startsWith("job:") ? `#/jobs/${x.scope.slice(4)}` : x.scope?.startsWith("proxy:") ? `#/proxy/${x.scope.slice(6)}` : x.scope?.startsWith("host:") ? `#/hosts/${x.scope.slice(5)}` : x.scope?.startsWith("cluster:") ? "#/topology" : null;
      return `<li><span class="dot ${e(x.severity)}"></span><span class="tag">${e(SRC[x.source] || x.source)}</span> ${link ? `<a href="${link}"><b class="small">${e(x.title)}</b></a>` : `<b class="small">${e(x.title)}</b>`}
        <span class="when"> ${H.fmtTs(x.ts)}</span>${x.detail ? `<p>${e(String(x.detail).slice(0, 400))}</p>` : ""}</li>`; }).join("") || `<li>${H.empty("이벤트가 없습니다")}</li>`;
  };
  v.querySelectorAll("#evsrc button").forEach((b) => b.addEventListener("click", () => { src = b.dataset.s; v.querySelectorAll("#evsrc button").forEach((x) => x.classList.toggle("on", x === b)); draw(); }));
  v.querySelector("#evbad").addEventListener("change", draw);
  draw();
}

/* ---------------- overview strip (used by app.js) ---------------- */
export async function overviewStrip(helpers) {
  H = helpers;
  const [layers, ev] = await Promise.all([H.api("/proxies"), H.api("/events?limit=8")]);
  const lay = layers.map((l) => `<a class="tile ${({ good: "good", warn: "warn", bad: "bad" })[l.verdict] || ""}" href="#/proxy/${l.id}">
      <div class="tile-top"><div><div class="tile-name">${e(l.name)}</div><div class="tile-addr">ProxySQL → ${e(l.cluster?.name || "?")}</div></div>${lv(l.status === "active" ? l.verdict : "none")}</div>
      <dl>${l.instances.map((i) => `<div><dt>${e(i.host_name)}:${i.port}</dt><dd>${lv(i.observed?.level)} ${i.observed?.qps == null ? "" : `${H.fmtNum(i.observed.qps)} q/s`}</dd></div>`).join("")}</dl>
      ${l.stale_topology ? '<p class="small bad-text">재구성 필요 — 클러스터 토폴로지가 바뀌었습니다</p>' : ""}</a>`).join("");
  const evs = ev.map((x) => `<li><span class="dot ${e(x.severity)}"></span><b class="small">${e(x.title)}</b><span class="when"> ${H.ago(x.ts)}</span></li>`).join("");
  return { layers: lay, events: evs };
}
