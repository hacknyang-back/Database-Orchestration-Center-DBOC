import { cases } from "./questions.js";

// Synthetic exercises. None of these operations evaluates SQL or writes the fixtures.
const number = (prompt, value, why) => ({ prompt, answer: String(value), why });
const choice = ([prompt, answer, other, why], flip) =>
  ({ prompt, answer, why, options: flip ? [other, answer] : [answer, other] });

function calculations(id, n, m, odd) {
  const total = n + m, limit = Math.min(n, m);
  switch (id) {
    case "T01": return [
      number(`서버 한 대에 DB ${n}개가 있고 각각 표가 ${m}개입니다. 전체 표 수는?`, n*m, `DB마다 ${m}개씩 ${n}묶음입니다.`),
      number(`학생 ${total}명의 표를 한 명 한 줄로 저장했습니다. SELECT * FROM students로 받는 줄 수는?`, total, "열을 모두 받고 줄을 거르는 조건도 없습니다.")];
    case "T02": return [
      number(`한 학생이 ${n}과목을 듣습니다. 과목마다 이름을 복사한 나무에서 개명 때 고칠 곳은 몇 군데인가요?`, n, "과목 아래 이름을 각각 고쳐야 합니다."),
      number(`학생 ${m}명이 각자 ${n}과목을 듣습니다. 관계형에서 한 쌍이 한 줄인 수강 표는 몇 줄인가요?`, m*n, "학생 이름은 한 번씩 저장해도 수강 관계는 모두 남깁니다.")];
    case "T03": return [
      number(`${n}행 ${m}열에 새 줄 ${m}개를 넣었습니다. 차수는?`, m, "차수는 열 수이므로 줄 추가와 무관합니다."),
      number(`서로 다른 ${total}줄 중 ${n}줄만 한 번씩 더 넣었습니다. 제약 없는 SQL 표의 전체 행 수는?`, total+n, "원래 줄 수에 추가한 줄 수를 더합니다.")];
    case "T04": return [
      number(`기존 과목 하나에 서로 다른 학생 ${total}명이 처음 등록합니다. 부모 줄이 모두 있으면 성공하는 수강 건수는?`, total, "같은 과목이어도 학생과 과목의 쌍은 모두 다릅니다."),
      number(`빈 표에 같은 기본 키로 INSERT를 ${n}번 따로 시도합니다. 중복으로 거절될 횟수는?`, n-1, "첫 줄만 들어가고 나머지는 이미 있는 키입니다.")];
    case "T05": return [
      number(`고객 ${n}명 중 한 명은 주문이 없고 나머지는 각 ${m}건입니다. 주문 표의 줄 수는?`, (n-1)*m, "주문한 고객 수에 한 명당 건수를 곱합니다."),
      number(`학생 ${n}명과 과목 ${m}개를 모두 서로 연결했습니다. 연결 표에 필요한 쌍은 몇 개인가요?`, n*m, "학생마다 모든 과목에 한 번씩 연결합니다.")];
    case "T06": return [
      number(`수강 ${total}건에 강사 ${m}명의 이름이 한 줄에 하나씩 있습니다. 강사 전원이 등장하면 이름 저장 칸은 분리 후 몇 개 줄까요?`, n, "수강 건수에서 고유한 강사 수를 뺍니다."),
      number(`학생 ${m}명이 각 ${n}과목을 듣습니다. 학생·과목을 따로 떼고 남은 수강 관계는 몇 줄인가요?`, n*m, "이름의 중복을 없애도 각 수강 사실은 보존합니다.")];
    case "T07": return [
      number(`센서 ${n}대가 분당 한 건씩 ${m}분 동안 빠짐없이 값을 남깁니다. 시계열 측정 건수는?`, n*m, "센서 수와 센서당 측정 수를 곱합니다."),
      number(`서로 다른 세션 키 ${total}개 중 ${m}개가 만료돼 삭제됐습니다. 남은 키 수는?`, n, "만료된 키만 전체에서 뺍니다.")];
    case "S01": return [
      number(`일반 표 ${n}개가 각 ${m}열입니다. 이 표만 보이는 DB에서 SHOW TABLES 결과 줄 수는?`, n, "표 하나가 목록 한 줄입니다."),
      number(`직원 ${total}명이 든 ${m}열짜리 일반 표를 DESCRIBE하면 몇 줄인가요?`, m, "열마다 정의 한 줄이 나옵니다.")];
    case "S02": return [
      number(`WHERE를 통과한 ${total}줄에 LIMIT ${m} OFFSET ${n+1}을 적용하면 몇 줄인가요?`, m-1, "앞줄을 건너뛰고 남은 줄과 LIMIT 중 작은 값입니다."),
      number(`급여가 기준보다 큰 직원 ${m}명, 같은 직원 ${n}명입니다. ${odd ? ">=" : ">"} 조건으로 몇 명을 받나요?`, odd ? total : m, odd ? "같은 값도 포함합니다." : "같은 값은 제외합니다.")];
    case "S03": return [
      number(`메일 ${total}칸 중 NULL이 ${n}개, 나머지는 빈 문자열입니다. email IS NOT NULL인 줄은?`, m, "빈 문자열은 NULL이 아닙니다."),
      number(`서울 ${m}명, 부산 ${n}명, 미입력(NULL) ${limit}명 중 NOT (city = '서울')이 참인 사람 수는?`, n, "도시 미입력은 알 수 없음으로 남고 부산만 참입니다.")];
    case "S04": return [
      number(`고객 ${n}명의 주문이 각 ${m}건입니다. 한 명의 주문만 전부 취소입니다. 취소 제외 후 고객별 GROUP BY 결과 줄 수는?`, n-1, "취소 고객은 묶기 전에 사라집니다."),
      number(`${total}건 중 금액 NULL이 ${m}건, 나머지 금액은 0입니다. COUNT(amount)는?`, n, "NULL만 빼고 0도 셉니다.")];
    case "S05": return [
      number(`고객 ${n}명 중 한 명만 주문이 없고 나머지는 각 ${m}건입니다. 고객 LEFT JOIN 주문의 결과 줄 수는? 고객번호로 잇습니다.`, (n-1)*m+1, "주문 건수에 짝 없는 고객 한 줄을 더합니다."),
      number(`${m}줄과 ${n}줄을 CROSS JOIN하면 몇 줄인가요?`, n*m, "모든 조합이 한 줄씩 나옵니다.")];
    case "S06": return [
      number(`서로 다른 번호 ${n}개가 각각 ${m}번씩 안쪽 결과에 있습니다. 바깥에 해당 번호가 한 줄씩만 있다면 IN으로 남는 줄은?`, n, "목록에 여러 번 있어도 바깥 줄을 복제하지 않습니다."),
      number(`급여가 ${n}인 직원과 ${total}인 직원이 각각 ${m}명입니다. 평균 초과 직원 수는?`, m, "평균은 두 급여 사이입니다. 높은 쪽만 남습니다.")];
    case "S07": return [
      number(`InnoDB ${n}줄에서 트랜잭션으로 ${m}줄을 추가하고 ${odd ? "COMMIT" : "ROLLBACK"}했습니다. 최종 줄 수는?`, odd ? total : n, odd ? "추가분도 확정합니다." : "추가분만 사라집니다."),
      number(`잔액 ${total}에서 ${m}을 빼고 확정했습니다. 새 트랜잭션에서 ${n}을 더하다 취소하면 잔액은?`, n, "취소 범위는 마지막 확정 뒤입니다.")];
    case "S08": return [
      number(`전체 팀원 ${total}명 중 ${m}명이 속한 팀을 ON DELETE CASCADE로 지우면 남을 팀원은?`, n, "그 팀을 참조한 줄만 함께 사라집니다."),
      number(`팀원 ${m}명의 팀을 지웠습니다. 모두 같은 팀이고 ON DELETE SET NULL이 성공하면 남은 팀원 줄 수는?`, m, "팀번호만 비어도 팀원 줄은 남습니다.")];
    case "S09": return [
      number(`EXPLAIN의 rows가 ${n*m*100}에서 ${m*100}으로 변했습니다. 전 추정치는 후의 몇 배인가요?`, n, "두 추정치를 나눕니다. 실행 시간의 비율은 따로 재야 합니다."),
      number(`같은 자료에서 조건에 맞는 줄이 ${total}개입니다. 인덱스 추가 뒤 같은 COUNT(*)의 값은?`, total, "찾아가는 길만 바뀝니다.")];
    case "S10": return [
      number(`${n}건을 백업한 뒤 ${m}건을 추가했다가 모두 지웠습니다. 로그 없이 그 백업만 복원하면 몇 건인가요?`, n, "백업 이후의 추가분은 포함되지 않았습니다."),
      number(`매일 0시에만 백업합니다. 오늘 ${total}시에 장애가 났고 로그가 없다면 마지막 백업 이후 몇 시간의 변경이 위험한가요?`, total, "장애 시각에서 마지막 백업 시각을 뺍니다.")];
  }
}

function project(seed, examples, flip) {
  const rows = key => examples[key][0].rows;
  const teacher = rows("T06-13")[seed % 2][0];
  const repeated = rows("T06-02").filter(r => r[5] === teacher).length;
  const customers = rows("T05-06").slice(seed % 2, seed % 2 + 2).map(r => r[0]);
  const min = (seed % 9 + 1) * 100000;
  const counts = customers.map(c => rows("T05-07").filter(r => r[1] === c && +r[2] >= min).length);
  const intro = `고객 ${customers.join(", ")}만 왼쪽에 둡니다. 고객번호가 같고 금액이 ${min} 이상인 주문만 ON에서 연결하는 LEFT JOIN입니다.`;
  const odd = seed % 2;
  return [
    number(`강사 ${teacher}의 이름을 한 곳에서만 관리하면 통합 수강표보다 몇 칸 줄어드나요?`, repeated-1, `해당 강사 이름 ${repeated}칸이 강사 표 한 칸이 됩니다.`),
    choice(cases.T06[4+odd], flip()),
    choice(odd
      ? ["한 과목을 여러 강사가 함께 맡고 강사도 여러 과목을 맡습니다. 중복 배정을 막는 기본 키는?", "담당 표의 (course_id, instructor_id)", "담당 표의 course_id 하나", "과목만 유일하면 두 번째 강사를 넣을 수 없습니다. 각 번호는 과목과 강사 표를 참조합니다."]
      : ["같은 과목의 중복 수강을 막되 여러 과목을 들을 수 있게 하려면?", "수강 표의 (student_id, course_id)를 기본 키로", "수강 표의 student_id만 기본 키로", "학생 하나만 유일하면 두 번째 과목을 넣을 수 없습니다. 각각 학생과 과목을 참조합니다."], flip()),
    number(`${intro} 결과 줄 수는?`, counts.reduce((s,c) => s+Math.max(1,c),0), `일치 건수는 차례로 ${counts.join(", ")}입니다. 0건도 한 줄 남깁니다.`),
    number(`${intro} 고객별로 묶은 뒤 COUNT(order_id)가 0인 묶음 수는?`, counts.filter(c => !c).length, "주문번호가 NULL뿐인 묶음만 해당합니다."),
    choice(odd ? cases.S07[1] : cases.S07[3], flip()),
    choice(odd ? cases.S10[3] : cases.S10[5], flip()),
    number(`어제 백업 당시 ${min/1000}건, 이후 ${seed%17+1}건이 추가됐습니다. 오늘 삭제가 복제된 뒤 어제 백업만 복원하면 몇 건을 잃나요?`, seed%17+1, "삭제 전 마지막 백업 이후 추가분은 별도 로그가 있어야 되살릴 수 있습니다.")
  ];
}

export function questions(id, seed, examples) {
  let state = seed + 1;
  const next = () => (state = (Math.imul(1664525, state) + 1013904223) >>> 0);
  const flip = () => next() >>> 31;
  const odd = seed % 2;
  const set = id === "final" ? project(seed, examples, flip) : [
    ...[0,2,4].map(i => choice(cases[id][i+odd], flip())),
    ...calculations(id, 2+seed%8, 3+(seed+Math.floor(seed/8))%7, odd)
  ];
  for (let i=set.length-1; i>0; i--) {
    const j = next() % (i+1);
    [set[i], set[j]] = [set[j], set[i]];
  }
  return set;
}

export function grade(set, answers) {
  const correct = set.map((q,i) => {
    const value = answers[i]?.trim();
    return q.options ? value === q.answer : /^[0-9]+$/.test(value) && Number(value) === Number(q.answer);
  });
  return { correct, score: correct.filter(Boolean).length, passed: correct.every(Boolean) };
}
