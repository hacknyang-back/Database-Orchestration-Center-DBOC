// Only loaded on explicit request. All scenes use synthetic people and orders.
import { verify, readFile } from "./record.js";

const topics = {
  incident:"주문 R13", keys:"학생과 수강", join:"고객과 주문", lock:"두 세션",
  plan:"인덱스", replica:"수신과 적용", cut:"역할과 경로", galera:"쿼럼", restore:"복원 범위"
};
const questions = {
  keys:"학생 명단과 수강 명단의 행 수는 같을까요?", join:"결제한 주문만 연결하면 고객 몇 명이 남을까요?",
  lock:"A가 바꾼 값을 B도 곧바로 볼까요?", plan:"인덱스를 만들면 어떤 숫자가 바뀔까요?",
  incident:"주문 완료 뒤 목록이 비었습니다. 다시 주문해도 될까요?", replica:"성공 응답 직후 읽은 서버에는 무엇이 있을까요?",
  cut:"화면에 Primary가 하나입니다. 앱이 쓸 수 있는 경로도 하나일까요?",
  galera:"세 대 중 몇 대가 응답해야 할까요?", restore:"최신 주문까지 복원됐는지 어떻게 알까요?"
};
const cases = [
  ["성공","101 · 1건","101 · 배송만 0건","상태 조건을 빼면 완료 1건",0,"같은 서버와 시점에서 조건만 바꿨습니다. 결제와 배송을 구별하세요."],
  ["성공","101 · 1건","101 · 기존 읽기 0건","같은 조건, 새 트랜잭션 1건",0,"기존 REPEATABLE READ 스냅숏의 시작과 확정 시각을 대조하세요."],
  ["성공","101 · 1건","102 · 키 조회 0건","수신 7, 적용 6 → 7 뒤 1건",1,"같은 계보의 도메인 0입니다. 수신만으로 적용을 보장하지 않습니다."],
  ["성공","101 · 1건","103 · 키 조회 0건","연결 기록상 103은 별도 실습 DB",1,"읽은 서버부터 확인하세요. 다른 계보의 GTID 숫자는 비교할 수 없습니다."],
  ["응답 유실","확인 불가","대상 미상 · 0건","확정 위치와 UNIQUE 정책 모두 미확인",2,"응답 유실만으로 실패를 단정할 수 없습니다. 요청 키와 중복 방지 범위를 먼저 대조하세요."],
  ["성공","101 · 1건","102 · 배송만 0건","적용 뒤에도 배송 0건, 키만 찾으면 1건",1,"적용 지연과 조건 오류가 겹칠 수 있습니다. 같은 시점에 한 조건만 바꾸세요."]
];
const options=["다른 서버를 읽었다","Primary에 확정된 행이 없다","둘 다 배제할 수 없다"];
const cut = [
  ["전환 전","승인 P · read_only P OFF / R ON","앱 쓰기 P · 요청 R13 성공","응답 목록과 저장 키를 별도 보관합니다. read_only만으로 앱의 권한을 알 수 없습니다."],
  ["계획 검토","교대 후보 R · 계획 당시 위치 7","변경 전 상태를 다시 확인","계획 이후 역할이 바뀌면 중단하고 새 계획을 검토합니다."],
  ["기존 경로","승인 P · P ON / R ON","신규·기존 앱 쓰기 모두 거절","직접 연결과 예외 권한도 검사합니다. 차단 증거가 없으면 승격을 보류하세요."],
  ["복제 위치","같은 계보 0-101-7까지 적용","R에서 R13 확인","도메인과 분기, 수신과 적용을 따로 봅니다. 불일치하면 중단합니다."],
  ["역할 변경","승인 R · P ON / R OFF","앱 경로 확인 전","결과 불명이면 재시도 전에 양쪽 쓰기 상태와 작업 기록부터 확인합니다."],
  ["라우팅","MEMORY R · RUNTIME P · DISK P","기존·새 연결 확인 전","실행 중인 경로가 아직 P입니다. 반영과 재시작 후 보존을 각각 확인해야 합니다."],
  ["앱 검산","MEMORY R · RUNTIME R · DISK R","새 연결 R · 기존 P 거절 → 재연결 R","성공 응답 키 전부를 R의 저장 행과 대조하세요. 한 건만으로 무손실을 보장하지 않습니다."],
  ["복귀","P 격리 유지 · 분기 확인","재합류 전 쓰기 차단 재확인","갈라진 쓰기가 있으면 자동 병합할 수 없습니다. 이력과 검증 기록을 보존하세요."],
  ["장애 전환","P 통신 불가 · R 마지막 확인 6","R13 성공 기록 · R에 없음","P 차단 미확인 상태입니다. 후보에서 확인된 누락 R13, 6 이후 손실 가능 구간, 마지막 확정 위치와 총손실 미상입니다."]
];
const quorum = [
  ["3 / 3","Primary · ON · ON · Synced","정책 1 writer · 앱 접속 확인","Galera의 다중 쓰기 특성과 앱의 단일 쓰기 정책을 나눠 봅니다."],
  ["2 / 3","Primary · ON · ON · Synced","정책 유지 · 앱 접속 미확인","동일 가중치 3대에서 한 대가 갑자기 이탈했습니다. 구성원 수만으로 앱 상태를 알 수 없습니다."],
  ["1 / 3","non-Primary · ON · OFF · 미확인","앱 쓰기 보류","갑작스러운 분할로 과반을 잃었습니다. 다른 쪽의 상태를 확인하세요. 복귀 시 IST와 SST는 로그 근거가 필요합니다."]
];
const restoreNames = {dump:"논리 백업",commit:"원본 추가 확정",hash:"파일 해시 재대조",load:"빈 DB 적재",compare:"전체 대조",app:"앱 권한 조회",pitr:"로그 적용·재조회",controls:"반례 검산"};
const phases = {
  read:"A와 B가 각각 START TRANSACTION. B는 다른 행을 바꾼 뒤 일반 SELECT로 읽었습니다.",
  wait:"B → A · INNODB_LOCK_WAITS와 INNODB_TRX로 확인한 단방향 대기입니다. 순환 대기는 관측하지 않았습니다.",
  conflict:"A 확정 뒤 B에 오류 1020. innodb_snapshot_isolation=1에서 처음 읽은 값과 현재 값이 충돌했습니다. 이 실험에서는 B를 롤백하고 새로 시작했습니다.",
  end:"B의 +1 변경까지 확정한 뒤 양쪽에서 다시 읽었습니다.",
  snapshot:"B가 일관 스냅숏을 만든 뒤 A가 +1을 확정했습니다. B의 일반 조회는 이전 값을 봅니다.",
  new:"B가 COMMIT하고 새 트랜잭션으로 읽었습니다."
};
const button=(key,text,more="")=>`<button type="button" data-sc="${key}" ${more}>${text}</button>`;
const pick=(index,label,active)=>button("pick",label,`data-k="${index}" aria-pressed="${active}"`);
const table=(headers,rows,selected=-1,focus=-1)=>`<div class="tablewrap" tabindex="0"><table><thead><tr>${headers.map((h,i)=>`<th class="${focus===i?"hot":""}">${h}</th>`).join("")}</tr></thead><tbody>${rows.map((r,n)=>`<tr class="${n===selected?"marked":""}">${r.map((v,i)=>`<td class="${focus===i?"hot":""}">${v??"확인 불가"}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
const block=(label,body)=>`<section><h3>${label}</h3>${body}</section>`;
const model = "교육 모형 · 합성 자료 · 관측 시각 없음";
function people(step,k) {
  const names=["김민수","이지은",step?"김민수":"박준호"];
  const links=[[101,301],[101,302],[102,301],[103,303]];
  if(step===2) links.push([101,301]);
  const selected=links.filter(r=>r[0]===101+k);
  return [`<div class="scene-cols">${block("학생 · 번호 선택",table(["키","이름"],names.map((n,i)=>[pick(i,101+i,k===i),n]),k,0))}
    ${block("수강 신청 · 입력",table(["학생","과목"],links))}
    ${block("선택한 학생의 신청",table(["학생","과목"],selected,-1,1))}</div>`,
    ["101 한 명이 두 과목을 듣습니다. 학생 3명과 관계 4건을 구분하세요.",
     "103의 이름만 바꿨습니다. 이름으로 묶으면 서로 다른 두 학생의 과목이 섞입니다. 학생번호로 구분하세요.",
     "마지막 신청은 (101,301)이 같습니다. 복합 기본 키로 중복을 거절합니다. 동명이인과 별개입니다."][step]];
}
function joins(frames,step,k) {
  const orders=[["A",1,"결제",100],["A",2,"취소",50],["B",3,"취소",70]];
  const id="ABC"[k], input=orders.filter(o=>o[0]===id), v=frames[step].values;
  const result=Array.from({length:v[1]},(_,i)=>[pick(i,"ABC"[i],k===i),...v.slice(2+i*3,5+i*3).map(x=>x??"NULL")]);
  const why=["주문 1만 결제입니다. 취소 2는 조건을 통과하지 못합니다.","주문 3은 취소입니다. 결제 조건을 만족하는 주문은 없습니다.","원본 주문 자체가 없습니다."][k];
  return [`<p>교육 모형 · SQL 의미를 따라갑니다. 실제 실행 순서는 계획에서 확인하세요.</p>
    <div class="scene-cols">${block("① 원본 · 고객 선택",["A","B","C"].map((c,i)=>pick(i,c,k===i)).join(" ")+table(["고객","키","상태","금액"],orders))}
    ${block(step?"② 연결 뒤 WHERE 결제":"② ON에서 결제만 연결",table(["키","조건"],input.map(o=>[o[1],o[2]==="결제"?"통과":"제외"]))+
      `<p>${why}</p><b>${k===0?"주문 1 연결":step?"남은 행 없음":"NULL로 채운 한 행"}</b>`)}
    ${block("③ 저장된 집계 · 행 선택",table(["고객","COUNT(키)","COUNT(*)","SUM"],result,k,1))}</div>
    <pre>SELECT p.id, COUNT(t.k), COUNT(*), SUM(t.amount)
FROM people p LEFT JOIN ticket t ON p.id=t.id ${v[0]} t.paid=1
GROUP BY p.id ORDER BY p.id</pre>`,
    step?"WHERE는 연결 뒤에 조건을 적용합니다. B의 취소와 C의 NULL 모두 참이 아니어서 빠집니다.":
    "B와 C는 원인이 달라도 NULL 확장 행은 하나씩입니다. COUNT(*)는 그 행도 세고 SUM은 더할 값이 없어 NULL입니다."];
}
function detail(topic,frames,i,k,choice) {
  if(topic==="keys") return people(i,k);
  if(topic==="join") return joins(frames,i,k);
  if(topic==="incident") {
    const [ack,primary,read,extra,right,why]=cases[i];
    return [table(["요청","응답","Primary","앱 조회"],[["R13",ack,primary,read]],0,3)+
      `<p>${extra}</p><b>배제할 수 있는 가설을 고르세요.</b><div class="m-tools">${options.map((x,n)=>pick(n,x,n===choice)).join("")}</div>`,
      (choice===null?"":choice===right?"근거와 일치합니다. ":"다시 확인하세요. ")+options[right]+" · "+why+" 재주문 전 같은 요청 키의 확정 여부와 중복 방지 조건부터 확인합니다."];
  }
  if(["cut","galera"].includes(topic)) {
    const list=topic==="cut"?cut:quorum;
    return [table(topic==="cut"?["시점","역할·정책","앱·경로"]:["구성원","컴포넌트 · 연결 · 준비 · 동기화","정책·앱"],list.slice(Math.max(i-1,0),i+1).map(r=>r.slice(0,3)),i?1:0,1),list[i][3]];
  }
  const v=frames[i].values;
  if(topic==="lock") {
    if(frames[i].scene==="timeout") return [table(["B","오류","rollback_on_timeout","트랜잭션 활성","앞선 변경"],[v],0,3),
      "1205 · HY000은 대기 시간 초과입니다. 오류 뒤 @@in_transaction과 다른 행의 777 유지 여부를 확인했습니다. 설정에 따라 전체 롤백 여부가 다릅니다."];
    const [,a,b,,,phase]=v;
    const show=([end,,,x,y,p])=>[({read:"미확정",wait:"동일 행 UPDATE",conflict:"COMMIT 직후",end:end+" 뒤",snapshot:"기존 스냅숏",new:"새 트랜잭션"})[p],x,p==="wait"?"대기":p==="conflict"?"오류 "+y:y];
    const compare=i>0 && !["read","snapshot"].includes(phase);
    return [`<p>InnoDB · REPEATABLE READ · autocommit 1 · 명시적 트랜잭션</p>`+
      table(["경계","A #"+a,"B #"+b],frames.slice(compare?i-1:i,i+1).map(f=>show(f.values)),compare?1:0,2)+
      (phase==="wait"?`<p>대기 B #${b} → 차단 A #${a} · 대기 메타데이터 확인</p>`:""),phases[phase]];
  }
  if(topic==="plan") {
    const same=frames.slice(0,i+1).filter(f=>f.values[0]===v[0] && f.values[1]===v[1]);
    const rows=same.map(({values:x})=>[x[2]?"추가 후":"추가 전",x[3],x[4],x[5],x[6]??"없음",...x.slice(7)]);
    return [`<p>${v[0]}행 · city = '${v[1]}' · COUNT(*)와 SUM(amount)를 먼저 대조하세요.</p>`+
      table(["인덱스","건수","합계","type","key","추정 rows","실측 r_rows","예열 7회 중앙 ms"],rows,rows.length-1,6)+
      "<p>EXPLAIN은 계획입니다. ANALYZE는 실제 SELECT를 실행합니다. 시간은 별도 SELECT 왕복입니다.</p>",
      rows.length===1?"이 측정의 결과와 접근 방법을 기록하세요. 다음 관찰에서 같은 조건의 추가 후와 대조합니다.":
      "같은 집계값을 확인했습니다. 흔한 값이나 작은 표에서는 전수 탐색이 유지되거나 더 느릴 수도 있습니다. 한 회차로 일반화하지 마세요."];
  }
  if(topic==="replica") return [
    "<p>R13 · 앱 COMMIT 응답 수신 · Primary 101 키 조회 1건 · 동일 실습 계보, 도메인 0</p>"+
    table(["Primary","수신","적용","IO","SQL","표시 지연 s","박동 순번","조회 서버","건수"],frames.slice(0,i+1).map(f=>f.values),i,8),
    "박동 최신 순번은 2입니다. 이 실험은 시계 차로 지연을 계산하지 않습니다. 0초도 행의 증명이 아닙니다. 요청 키와 실제 조회 대상을 대조하세요."];
  const descriptions=[
    "논리 덤프 생성만 확인했습니다. 물리 파일 사본이나 Controller의 상태 백업과는 대상이 다릅니다.",
    "백업 시점 뒤에 R13을 확정했습니다. 복제본은 실수로 지운 행까지 따라갈 수 있습니다.",
    "생성 직후의 SHA-256과 일치합니다. 실제로 적재해 볼 차례입니다.",
    "빈 인스턴스 적재만으로 내용 일치를 알 수 없습니다.",
    "빈 표 포함 5개 표의 정의와 키, 전체 행, 금액, 한글, NULL과 날짜를 원본 시점과 대조했습니다.",
    "별도 SELECT 계정으로 확인했습니다. 백업 이후 한 건은 비어 있습니다. 실서비스 재개 시간은 미측정입니다.",
    "같은 파일의 연속된 binlog를 백업 위치부터 R13 확정 끝 위치까지 적용하고 13건과 요청 키를 확인했습니다.",
    "건수 유지·NULL을 빈 문자열로 교체, 빈 표 누락을 각각 검출했습니다. 원본은 그대로입니다."
  ];
  return [table(["검사","주문","합계","적재 시작부터 ms"],frames.slice(0,i+1).map(f=>[restoreNames[f.values[0]],...f.values.slice(1).map(x=>x??"—")]),i,1)+
    "<p>RPO는 허용할 데이터 공백, RTO는 허용할 중단 시간의 목표입니다. 누적 검산 시간에는 앱 전환이 포함되지 않습니다.</p>", descriptions[i]];
}
const initial = id=>id[0]==="T"?"keys":id==="S09"?"plan":["S07","S08"].includes(id)?"lock":["S10","final"].includes(id)?"incident":"join";
const counts={keys:3,incident:cases.length,cut:cut.length,galera:quorum.length};
export function openScene(v,id,raw,teaching) {
  const bundled=verify(raw);
  let data=bundled, topic=initial(id), step=0, k=0, choice=null, revealed=false, observed=false, seq=0;
  const dlg=document.createElement("dialog");
  dlg.className="scene";
  dlg.setAttribute("aria-label","한 장면 실습");
  dlg.innerHTML=`<div class="m-tools"><b>Maestro · ${id} / 한 장면</b><select aria-label="장면 선택">${Object.entries(topics).map(([key,t])=>`<option value="${key}">${t}</option>`).join("")}</select>
    ${button("close","단원으로 · Esc")}</div>
    <h2></h2><label>직접 입력 · 내 예상과 근거 <input maxlength="180" placeholder="이 장면에서만 보입니다"></label>
    <div class="m-tools" data-nav>${button("prev","← 이전")}${button("next","한 단계 관찰 →",'class="primary"')}${button("reveal","해설 · R")}</div>
    <div role="status"></div><article></article>
    <p>30초 설명 · 직접 확인한 두 가지와 아직 모르는 점을 짚고, 조건 하나를 바꿔 다시 확인하세요.</p>
    <details><summary>터미널 실험과 비교 · 저장된 실측 열기</summary>
      <p>별도 실습기에서 scripts/order_lab.py로 생성한 JSON 한 회차만 엽니다. 32 KiB 이하 · 파일 진위는 제공자에게 확인하세요. 이전 회차와 합치지 않습니다.</p>
      <input type="file" accept=".json" aria-label="실험 파일">${button("reset","교재 회차로 복귀")}<p role="alert"></p></details>
    <div class="m-tools"><a href="#/explore/primary-replica:switchover">교대 모형</a><a href="#/explore/galera-3:quorum">쿼럼 모형</a><a href="#/explore/proxysql:rw">라우팅 모형</a><a href="#/academy">Academy</a>
      ${teaching?"":'<a href="#/inventory">시연 종료 후 운영 서버 선택 · 현재 관측</a>'}</div>`;
  const el=s=>dlg.querySelector(s), select=el("select"), file=el("[type=file]");
  select.value=topic;
  const frames=()=>data.frames.filter(f=>f.scene===topic || (topic==="lock" && f.scene==="timeout"))
    .sort((a,b)=>topic==="plan"? a.values[0]-b.values[0] || a.values[1].localeCompare(b.values[1]) || a.values[2]-b.values[2]:0);
  const size=()=>counts[topic]??frames().length;
  function draw() {
    const list=frames(), f=list[step], n=size(), shown=observed && !!n;
    el("h2").textContent=questions[topic];
    el('[data-sc="prev"]').disabled=!shown;
    el('[data-sc="reveal"]').disabled=!shown;
    el('[data-sc="next"]').disabled=!n || (shown && step===n-1);
    el('[data-sc="next"]').textContent=shown?"조건 바꿔 관찰 →":"한 단계 관찰 →";
    el('[role="status"]').textContent=!n?"확인 불가 · 이 회차에 복제 실측이 없습니다.":`${shown?step+1:0} / ${n} · `+
      (f?`저장된 실측 · ${data===bundled?"교재":"로컬 파일 · 진위 미확인"} · MariaDB ${data.engine} · 실습 ${data.run} · ${topic==="replica"?"101 → 102":topic==="restore"?"원본 / 복원본":"DB 103"}`+
        (shown?` · ${new Date(f.at).toLocaleString("ko-KR",{timeZone:"Asia/Seoul"})+" KST"} · 시작 +${f.ms} ms`:""):model);
    const [body,why]=shown?detail(topic,list,step,k,choice):["<p>먼저 결과를 예상하세요. 방향키로 앞뒤를 보고 R로 해설을 여닫습니다.</p>",""];
    el("article").innerHTML=body+(revealed?`<aside><b>근거 해설</b> · ${why}</aside>`:"");
    if(dlg.open && (!dlg.contains(document.activeElement) || document.activeElement.disabled)) el('[data-nav] button:enabled').focus({preventScroll:true});
  }
  function reset() {
    step=k=0; choice=null; observed=revealed=false;
    el("input").value="";
    draw();
  }
  function move(action) {
    if(action==="close") return dlg.close();
    if(action==="reset") { ++seq; data=bundled; file.value=""; el('[role="alert"]').textContent=""; return reset(); }
    if(!size()) return;
    if(action==="next") {
      if(observed && step===size()-1) return;
      if(observed) step++;
      observed=true;
    }
    if(action==="prev") { if(step) step--; else observed=false; }
    if(action==="reveal") { revealed=observed && !revealed; return draw(); }
    choice=null; revealed=false; draw();
  }
  select.onchange=()=>{ ++seq; file.value=""; topic=select.value; reset(); };
  file.onchange=async()=>{
    const ticket=++seq;
    try {
      const incoming=await readFile(file.files[0]);
      if(ticket!==seq || !dlg.isConnected) return;
      data=incoming;
      el('[role="alert"]').textContent="새 회차를 열었습니다. 장면을 골라 관찰하세요.";
      reset();
    } catch {
      if(ticket===seq) el('[role="alert"]').textContent="비교 보류 · 올바른 실험 파일이 아닙니다. 기존 회차를 유지합니다.";
    } finally { if(ticket===seq) file.value=""; }
  };
  dlg.onclick=ev=>{
    const b=ev.target.closest("[data-sc]");
    if(!b) return;
    if(b.dataset.sc!=="pick") return move(b.dataset.sc);
    if(topic==="incident") choice=+b.dataset.k; else k=+b.dataset.k;
    draw();
    el(`[data-k="${b.dataset.k}"]`)?.focus({preventScroll:true});
  };
  dlg.onkeydown=ev=>{
    if(ev.isComposing || ev.target.matches("input,select") || ev.ctrlKey || ev.metaKey || ev.altKey) return;
    const action={ArrowRight:"next",ArrowLeft:"prev",r:"reveal",R:"reveal"}[ev.key];
    if(action) { ev.preventDefault(); move(action); }
  };
  dlg.onclose=()=>{ ++seq; dlg.remove(); v.querySelector("[data-scene]")?.focus({preventScroll:true}); };
  v.append(dlg);
  draw();
  dlg.showModal();
  el('[data-sc="next"]').focus();
}
