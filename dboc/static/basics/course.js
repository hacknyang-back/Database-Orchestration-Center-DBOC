import { ids, ranks, progress, notebook, prefix } from "./progress.js";

const personal = notebook(() => localStorage);
const demo = { teaching: true, records: {}, issues: {}, async save(id, data) { this.records[id] = data; } };
const modeKey = "dboc.basics.demo";
let teaching = false;
try { teaching = sessionStorage.getItem(modeKey) === "yes"; } catch { /* cannot enter demo */ }
document.documentElement.dataset.courseDemo=teaching?"yes":"no";
export const current = () => teaching ? demo : personal;
export const status = s => !s ? "시작 전" : s.phase === "review" ? (s.done ? "완료 · 복습" : "복습") :
  s.done ? "완료" : s.phase === "explain" ? "설명 대기" : "진행 중";
export const mode = () => `<div class="m-tools"><b>${teaching ? "강의 시연 · 학생 진도에 반영되지 않습니다" : "개인 학습"}</b>
  <button class="small-btn" type="button" data-mode>${teaching ? "개인 학습으로" : "강의 시연으로"}</button></div>`;

export function dashboard(all, esc) {
  const book = current(), p = progress(book.records), count = p.completed.length;
  const name = id => id === "final" ? "종합 프로젝트" : id+" "+all.find(u=>u.id===id).title;
  const next = ranks[p.badges.length];
  const links = list => list.map(id=>`<a href="#/basics/${id}">${id==="final" ? "종합" : id}</a>`).join(" · ") || "없음";
  return `<section class="panel m-course">
    <div class="m-head"><img src="/static/brand/maestro-176.png" width="64" height="64" alt="마에스트로">
      <div><span class="muted small">현재 단계 · ${p.badges.length} / 7</span><h2 data-rank>${p.rank}</h2></div>${mode()}</div>
    <div class="m-tools"><b>단원 ${count} / 17 · ${Math.round(100*count/17)}%</b><progress max="17" value="${count}" aria-label="단원 완료"></progress>
    <a class="btn" href="#/basics/final">종합 프로젝트 · ${status(book.records.final)}</a></div>
    <ol class="m-ranks" aria-label="단계별 휘장">${ranks.map(([title,n],i)=>`<li class="${i<p.badges.length?"earned":""}"><b>${i<p.badges.length?"✓ ":""}${title}</b><small>${i<p.badges.length?"취득":n===18?"전 단원과 종합 통과":ids[n-1]+"까지 완료"}</small></li>`).join("")}</ol>
    <div class="m-tools">${p.next ? `<a class="btn primary" href="#/basics/${p.next}">이어가기 · ${esc(name(p.next))} →</a><span>다음 목표 · ${next[0]}</span>` : '<b>수료 휘장 취득 · 17단원과 종합 프로젝트 완료</b><a href="#/academy">Academy로 →</a>'}</div>
    <p>완료 단원 · ${links(p.completed)}<br>복습 대상 · ${links(p.review)}</p>
    <div class="m-tools"><a href="#/basics/S10">첫 5분 · 주문 R13</a><button data-sheet="student">학생 A4 실습지 받기</button>${teaching ? '<button data-sheet="teacher">강사 시연표 받기</button>' : ""}</div>
    <details><summary>진급 기준과 기록 관리</summary>
    <p>DB 입문에서 시작해 순서대로 완료한 범위에 따라 진급합니다. 어느 단원이나 먼저 볼 수 있습니다. 예상과 관찰 뒤 다섯 문제를 도움 없이 모두 맞히고 자신의 말로 설명하세요. 종합은 여덟 문제와 3분 발표입니다.</p>
    <p>정답 열람과 오답은 복습으로 남습니다. 새 조건으로 통과하면 복습 표시가 사라집니다. 이미 받은 휘장은 유지됩니다.</p>
    ${teaching ? "시연은 이 탭의 메모리에서만 진행합니다. 새로고침하면 시연 진도는 사라집니다." : '<p>답과 설명은 이 브라우저에 익명으로 저장됩니다. 같은 브라우저를 쓰는 사람도 볼 수 있습니다. 개인 정보는 적지 마세요.</p><label>삭제 범위 <select data-erase-range><option value="">과정 전체</option>'+ids.map(x=>'<option>'+x+'</option>').join("")+'</select></label><button type="button" data-erase>개인 학습 기록 삭제</button>'}</details>
    <div role="status" data-warning>${Object.entries(book.issues).map(([id,msg])=>esc(id+" · "+msg)).join("<br>")}</div>
  </section>`;
}

let watch;
export function connect(v, refresh, id, onChange) {
  watch = { v, refresh, id, onChange };
  v.onclick = event => {
    const sheet=event.target.closest("[data-sheet]");
    if(sheet) {
      const kind=sheet.dataset.sheet;
      import("./print.js").then(m=>{ if(sheet.isConnected && (kind==="student" || teaching)) m.download(kind); })
        .catch(()=>{ if(sheet.isConnected) sheet.textContent="자료 로딩 실패 · 다시 받기"; });
      return;
    }
    const toggle=event.target.closest("[data-mode]");
    if (!toggle) return;
    const next=teaching?"no":"yes";
    try {
      sessionStorage.setItem(modeKey,next);
      if(sessionStorage.getItem(modeKey)!==next) throw Error();
    } catch {
      toggle.textContent="시연 전환 보류 · 탭 저장 권한과 공간 확인 후 재시도";
      return;
    }
    teaching = !teaching;
    demo.records={};
    document.documentElement.dataset.courseDemo=next;
    document.documentElement.toggleAttribute("data-lecture",teaching);
    refresh();
  };
  const erase = v.querySelector("[data-erase]");
  if (erase) erase.onclick = async () => {
    const unit=v.querySelector("[data-erase-range]").value;
    if (!confirm((unit || "과정 전체")+" 답과 설명을 삭제하고 휘장을 다시 계산할까요? 되돌릴 수 없습니다.")) return;
    try { await personal.erase(unit || undefined); if(v.isConnected) refresh(); }
    catch { v.querySelector("[data-warning]").textContent = "기록을 모두 삭제하지 못했습니다. 브라우저 권한을 확인하세요."; }
  };
}

// Do not retain a detached lesson and its tables after leaving the course.
window.addEventListener("hashchange", () => { if (!watch?.v.isConnected) watch = null; });
window.addEventListener("storage", event => {
  const changed = ids.filter(id=>event.key===null || event.key===prefix+id);
  const before = changed.map(id=>status(personal.records[id]));
  changed.forEach(personal.read);
  if (!changed.length || teaching || !watch?.v.isConnected) return;
  if (!watch.id) {
    if (changed.some((id,i)=>before[i]!==status(personal.records[id]) || personal.issues[id])) watch.refresh();
  }
  else if (changed.includes(watch.id)) watch.onChange();
});
