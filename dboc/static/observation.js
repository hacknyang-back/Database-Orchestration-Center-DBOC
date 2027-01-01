// This module belongs to the authenticated host detail page. It only reads the
// collector's existing snapshots. No host data is exported to the course.
export function sample(h, expected) {
  const services=h.services.filter(s=>s.kind==="mariadb");
  const s=services[0], o=h.observations?.mariadb, v=o?.value;
  const ok=services.length===1 && h.id===expected && !!h.hostkey_fingerprint &&
    s.host_id===h.id && !s.stale && s.observed?.sql_ok===true && !s.observed.sql_error &&
    !o?.error && Number.isFinite(o?.ts) && o.ts>0 && Number.isFinite(o.age_s) && o.age_s>=0 && o.age_s<=30 &&
    Number.isFinite(s.observed_at) && Math.abs(s.observed_at-o.ts)<5 && v?.server_id!=null &&
    Number(v.server_id)>0 && Number(v.server_id)===Number(s.server_id) &&
    Number(v.server_id)===Number(s.observed.server_id) && v.gtid_domain_id!=null && v.gtid_domain_id!=="" &&
    Number(v.gtid_domain_id)===Number(s.gtid_domain_id) && s.gtid_domain_id!=null;
  if(!ok) throw Error("identity or freshness");
  return {
    identity:JSON.stringify([h.id,h.hostkey_fingerprint,h.address,s.id,s.created_at,s.port,s.cluster_id,
      v.server_id,v.gtid_domain_id,v.hostname,v.datadir]),
    at:o.ts, age:o.age_s, server:v.server_id,
    values:{read_only:v.read_only, gtid_binlog_pos:v.gtid_binlog_pos, gtid_slave_pos:v.gtid_slave_pos,
      row_lock_waits:v.row_lock_waits, deadlocks:v.deadlocks, uptime_s:v.uptime_s}
  };
}
export function attachComparison(root,host,read,esc) {
  let before=null, newest=0, ticket=0, round=0;
  const output=root.querySelector("output");
  const label=x=>`DB #${esc(x.server)} · ${new Date(x.at*1000).toISOString()} · 조회 당시 ${x.age}초 전`;
  root.ontoggle=()=>{
    if(!root.open) { ticket++; before=null; output.textContent=""; }
  };
  root.onclick=async e=>{
    const cmd=e.target.closest("button")?.dataset.compare;
    if(!cmd) return;
    const mine=++ticket;
    if(cmd==="clear" || cmd==="pin") { before=null; round++; }
    if(cmd==="clear") { output.textContent="기준을 지웠습니다."; return; }
    if(cmd==="again" && !before) { output.textContent="먼저 실습 전 값을 고정하세요."; return; }
    output.textContent="수집 기록 확인 중…";
    const live=()=>root.isConnected && mine===ticket;
    try {
      const now=sample(await read(),host);
      if(!live()) return;
      if(now.at<newest || (before && (now.identity!==before.identity || now.at<=before.at))) throw Error();
      newest=now.at;
      if(cmd==="pin") before=now;
      const val=x=>x==null || x===""?"확인 불가":esc(x);
      const rows=Object.entries(now.values).map(([key,x])=>{
        const old=before.values[key], changed=old!=null && x!=null && old!=="" && x!=="" && old!==x;
        return `<tr><th>${key}</th><td>${val(old)}</td><td>${changed?"<b>변경 · "+val(x)+"</b>":val(x)}</td></tr>`;
      });
      output.innerHTML=`<p>Controller SQL 수집 · 회차 ${round} · 고정 ${label(before)}<br>지금 관측한 기록 · ${label(now)}</p>
        <div class="tablewrap"><table><thead><tr><th>항목</th><th>실습 전</th><th>이번 조회</th></tr></thead><tbody>${rows.join("")}</tbody></table></div>
        <p>새로 수집될 때만 비교합니다. 재시작이나 다른 세션도 수치를 바꿉니다. 같은 실습의 요청 키, 시각과 GTID 계보를 따로 확인하세요.</p>`;
    } catch {
      if(live()) output.textContent="확인 불가 · 비교 보류. 대상, 권한, 연결, 새 수집 시각을 확인하세요.";
    }
  };
}
