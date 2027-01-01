// Standalone, offline HTML. Student markup is built solely from this fixed prompt list.
const prompts = [
  ["요청 R13","완료 뒤 주문이 안 보입니다. 다시 주문하기 전, 가장 먼저 무엇을 확인할까요?"],
  ["키와 수강","101번이 서로 다른 과목을 신청합니다. 이름이 같은 사람과 중복 등록을 어떻게 구별할까요?"],
  ["연결과 합계","A는 결제 100과 취소 50, B는 취소 70, C는 주문 없음. ON과 WHERE 각각에서 고객별 COUNT(주문키), COUNT(*), SUM을 적으세요."],
  ["두 세션","A가 작업 중일 때 B의 일반 조회와 같은 행 UPDATE는 어떻게 달라질까요? 대기 근거와 확정 이후의 값을 적으세요."],
  ["검색","인덱스 전후 결과와 EXPLAIN, 실제로 읽은 행 수를 비교하세요."],
  ["복제·교대","수신·적용과 실제 조회 서버를 구분하고 기존 연결은 어떻게 확인할지 쓰세요."],
  ["복구","12건을 백업한 뒤 한 건을 추가했습니다. 어떤 복구 자료와 확인 절차가 필요할까요?"],
  ["30초 설명","내 결론 / 확인한 근거 두 가지 / 배제한 가설 / 모르는 점 / 다음 조치"]
];
function page(title, rows) {
  return `<!doctype html><html lang="ko"><meta charset="utf-8"><title>${title}</title>
<style>@page{size:A4;margin:14mm}body{max-width:180mm;margin:auto;font:11pt/1.45 sans-serif;color:#152335}
h1{font-size:18pt}section{break-inside:avoid;border-top:1px solid #456;min-height:27mm;padding:2mm 0;box-sizing:border-box}
b{margin-right:4mm}p{margin:1mm 0}</style><h1>Maestro · ${title}</h1>${rows.map(([name,q])=>`<section><b>${name}</b>${q}</section>`).join("")}</html>`;
}
export function student() { return page("주문 추적 실습지",prompts); }
export function teacher() {
  return page("강사용 시연표와 정답",[
    ["0–5분 · S10","R13의 응답과 확정은 별개. 동일 키의 확정과 중복 방지를 먼저 확인. 응답이 없으면 모른다고 답할 수 있어야 합니다."],
    ["5–10분 · T05","3명과 4건. 동명이인은 학생번호로 구분하고 학생번호·과목번호가 모두 같으면 중복입니다."],
    ["10–25분 · S05","ON은 A(1,1,100), B·C(0,1,NULL). WHERE는 A만. B의 취소 행과 C의 원본 부재를 각각 짚게 하세요."],
    ["25–45분 · S07","B의 일반 읽기는 100, 같은 행 변경은 B → A. 1020이면 새 트랜잭션으로 재검산합니다. 확정 경로 201, 취소 경로 101."],
    ["45–50분 · S09","같은 집계값부터 대조. 추정 rows와 ANALYZE r_rows를 구별합니다. 흔한 값에서 ALL 유지도 가능합니다."],
    ["50–70분 · S10","R13 수신만 됐을 때 0건, 적용 뒤 1건. 구 경로 차단, RUNTIME, 새 연결과 기존 연결의 실제 서버를 대조합니다."],
    ["70–85분 · 복원","논리 백업만으로 12건. 연속 binlog와 시작·목표 위치를 갖춘 실험에서 13건. 빈 표와 NULL까지 대조하세요."],
    ["85–90분 · 구두 평가","관측 두 가지의 정확성, 가설 배제의 타당성, 모르는 점과 안전한 다음 행동을 각각 독립 설명 / 도움 후 설명 / 재실습으로 기록합니다."]
  ]);
}
export function download(kind) {
  const url=URL.createObjectURL(new Blob([kind==="student"?student():teacher()],{type:"text/html;charset=utf-8"}));
  const a=document.createElement("a");
  a.href=url;
  a.download="maestro-"+kind+".html";
  a.click();
  setTimeout(()=>URL.revokeObjectURL(url),30000);
}
