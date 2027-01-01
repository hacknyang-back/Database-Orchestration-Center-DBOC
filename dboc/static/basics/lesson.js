import { current, mode } from "./course.js";
import { fresh, progress } from "./progress.js";
import { observation, explain } from "./observe.js";
import { questions, grade } from "./exam.js";

const button = (action, text, main=false) =>
  `<button type="button" data-do="${action}" class="${main ? "primary" : ""}">${text}</button>`;
const labels = { predict:"결과 예상", observe:"결과 관찰", exam:"독립 평가", review:"복습", explain:"자기 말로 설명하기", complete:"학습 완료" };
const rubric = `<ol><li>근거 · 표의 구체적인 값이나 오류를 직접 짚나요?</li>
  <li>원리 · 예상과 결과가 같거나 달랐던 이유를 설명하나요?</li>
  <li>적용 · 조건 하나가 달라졌을 때 결과를 다시 설명하나요?</li></ol>
  <p>각 항목을 ‘혼자 설명’, ‘힌트 뒤 설명’, ‘다시 실습’으로 구분하세요. 세 항목 모두 혼자 설명하면 발표 통과입니다. 부족한 항목은 조건을 바꿔 다시 묻습니다.</p>`;

export function learn(root, id, doc, res, draw, esc, fmt) {
  const book = current(), project = id === "final", examples = res?.examples;
  const task = observation(id, examples, doc);
  const source = res ? `저장된 실측 · ${esc(res.server)} · ${esc(res.made)} · 시각·경과 미기록` : "교육 모형 · 교육용 예시";
  const speech = project ? "3분 발표 · 1분씩 수강표의 중복과 키 설계, 주문 연결과 집계 근거, 잘못된 변경과 백업 복구 순서를 설명하세요." :
    "30초 설명 · "+explain[id];
  const answers = root.parentElement.querySelectorAll(".b-ans");
  const bookState = () => structuredClone(book.records[id] || fresh());
  let s = bookState(), set, setSeed, stale = false;
  function warning() {
    const box = root.querySelector("[data-warning]");
    if (!box) return;
    const issue = stale ? "다른 탭에서 변경했습니다. 최신 기록을 불러와 주세요." : book.issues[id];
    box.innerHTML = issue ? esc(issue)+" "+(stale ? button("load","최신 기록 보기") : button("save","다시 저장")) : "";
  }
  function save() {
    if (!stale) book.save(id, structuredClone(s)).then(warning);
  }
  function transition(phase) {
    s.phase = phase;
    save();
    render(true);
  }
  function teacher() {
    const prompts = set.filter(q=>q.options).map(q=>`<li><b>${esc(q.prompt)}</b>
      <p>흔한 오답 · ${esc(q.options.find(v=>v!==q.answer))}<br>다시 짚을 점 · ${esc(q.why)}</p></li>`).join("");
    return `<details class="m-guide"><summary>강사 질문과 평가 기준</summary>
      <p>핵심 질문 · ${esc(task.prompt)}</p><p>${esc(speech)}</p>
      <ul>${prompts}</ul>${rubric}</details>`;
  }
  function evidence(step) {
    return `<div class="m-evidence"><b>${esc(step.title)}</b> <span class="muted small">${source} ${esc(step.key)}</span>${draw(step)}</div>`;
  }
  function compare() {
    const step = task.steps[s.step];
    return `<p>${esc(task.prompt)}</p>
      <div class="m-tools">${s.step ? button("back","← 앞 단계") : ""}<b>관찰 ${s.step+1} / ${task.steps.length}</b>
      ${s.step+1 < task.steps.length ? button("next","다음 관찰 →",true) : button("start","독립 평가 시작",true)}</div>
      ${evidence(step)}<details><summary>원리와 근거 보기</summary><p>${fmt(step.why)}</p></details>
      ${s.step ? `<details><summary>앞 단계와 비교</summary>${evidence(task.steps[s.step-1])}</details>` : ""}
      ${s.step===task.steps.length-1 ? `<p class="m-note">내 예상 ${esc(s.prediction)} · 결과 ${task.expected} · ${Number(s.prediction)===task.expected ? "예상과 같습니다." : "예상과 다릅니다. 어떤 조건에서 차이가 생겼는지 앞 단계와 견주어 보세요."} 예상은 점수에 들어가지 않습니다.</p>` : ""}`;
  }
  function inputs(q,i) {
    const attrs = `name="q${i}" data-answer="${i}" required`;
    return `<fieldset><legend>${i+1}. ${esc(q.prompt)}</legend>${q.options ?
      q.options.map(o=>`<label><input type="radio" ${attrs} value="${esc(o)}" ${s.answers[i]===o?"checked":""}> ${esc(o)}</label>`).join("") :
      `<label>숫자로 답하기 <input ${attrs} inputmode="numeric" pattern="[0-9]+" maxlength="10" value="${esc(s.answers[i])}"></label>`}</fieldset>`;
  }
  function feedback() {
    const result = grade(set,s.answers);
    return `<p><b>${result.score} / ${set.length} 정답</b> · ${s.phase==="review" ? "오답 또는 정답 열람으로 이번 시도는 복습입니다. 새 조건으로 다시 풀어 보세요." : "도움 없이 모두 맞혔습니다."}</p>
      <ol class="m-results">${set.map((q,i)=>`<li><b>${result.correct[i]?"정답":s.answers[i]?"다시 보기":"미응답"}</b> · ${esc(q.prompt)}
      <p>내 답 · ${esc(s.answers[i]||"없음")}<br>정답 · ${esc(q.answer)}<br>${esc(q.why)}</p></li>`).join("")}</ol>`;
  }
  function body() {
    switch (s.phase) {
      case "predict": return `<form><label>${esc(task.prompt)}
        <input data-predict required maxlength="10" pattern="[0-9]+" inputmode="numeric" placeholder="예상 숫자" value="${esc(s.prediction)}"></label>
        <button type="submit" class="primary">예상하고 확인하기</button></form>
        <p class="muted small">예상은 연습입니다. 이 화면은 SQL을 실행하지 않습니다. ${project?"저장된 수강·주문 자료로 판단하세요.":"아래 교재도 자유롭게 볼 수 있습니다."} 정답을 열면 이번 시도는 복습으로 바뀝니다.</p>`;
      case "observe": return compare();
      case "exam": return `<p>교육용 예시 · ${project?"아래 실측 표를 바탕으로 새 조건을 적용합니다.":"앞에서 본 것과 조건이 다릅니다."} 모두 맞힌 뒤 자신의 말로 설명하세요.</p>
        ${project ? task.steps.map(evidence).join("") : ""}
        <form>${set.map(inputs).join("")}<div class="m-tools"><button class="primary" type="submit">채점하기</button>${button("reveal","정답과 해설 보기 · 복습 처리")}</div></form>`;
      case "review": return feedback()+button("retry", "새 조건으로 다시 풀기", true);
      case "explain": return `<p><b>${set.length} / ${set.length} 독립 통과</b></p><details><summary>관찰한 자료 다시 보기</summary>${task.steps.map(evidence).join("")}</details>
        <form><label>${esc(speech)}<textarea data-speech required rows="4" maxlength="800" placeholder="관찰한 값과 이유를 적어 보세요.">${esc(s.speech)}</textarea></label>
        <p class="muted small">이 브라우저에 저장됩니다. 개인 정보는 적지 마세요. 설명 내용은 자동 채점하지 않습니다.</p>
        <details><summary>발표 평가 기준</summary>${rubric}</details>
        <label><input type="checkbox" required> 결과와 이유, 조건이 바뀔 때의 차이를 직접 설명했습니다.</label>
        <button type="submit" class="primary">${project?"발표":"단원"} 완료</button></form>`;
      case "complete": {
        const p = progress(book.records);
        return `<h3>${p.rank} · ${p.next?"현재 단계":"수료 휘장 취득"}</h3>
        <p>${project && p.next ? "종합을 통과했습니다. 남은 단원도 완료하면 수료합니다." : "독립 평가와 설명을 마쳤습니다."}</p>
        ${project?'<details><summary>선택 구두 평가 · 주문 R13</summary><p>내 결론 / 직접 확인한 두 가지 / 배제한 가설 / 아직 모르는 점 / 다음 조치</p><p>근거의 정확성과 설명은 강사가 평가합니다. 수료 점수에는 반영하지 않습니다.</p>'+rubric+'</details>':""}
        <details><summary>채점 근거 보기</summary>${feedback()}</details>
        <details><summary>내 설명 다시 보기</summary><p>${esc(s.speech)}</p></details>
        <div class="m-tools">${p.next?`<a class="btn primary" href="#/basics/${p.next}">다음 목표 · ${p.next==="final"?"종합 프로젝트":p.next} →</a>`:'<a class="btn primary" href="#/basics">휘장 보기 →</a>'}
        ${button("retry","새 조건으로 연습")}</div>`;
      }
    }
  }
  function render(focus=false) {
    if (!set || setSeed !== s.seed) {
      set = questions(id,s.seed,examples);
      setSeed = s.seed;
    }
    if (s.step>=task.steps.length || (s.phase==="explain" && !grade(set,s.answers).passed)) {
      s.phase = "review";
      s.step = 0;
    }
    root.innerHTML = `<div class="m-head"><h2 tabindex="-1" data-phase="${s.phase}">${labels[s.phase]}</h2>${mode()}</div>
      <div role="status" data-warning></div>
      ${s.done && s.phase!=="complete" ? `<details><summary>지난 통과 기록 · 내 설명</summary><p>${esc(s.lastSpeech)}</p></details>` : ""}
      ${body()}${book.teaching ? teacher() : ""}`;
    warning();
    if (focus) {
      const title = root.querySelector("h2");
      title.focus({preventScroll:true});
      title.scrollIntoView({block:"start"});
    }
  }
  root.oninput = ev => {
    const x = ev.target;
    if (stale) return;
    if (x.matches("[data-answer]")) s.answers[+x.dataset.answer] = x.value;
    else if (x.matches("[data-predict]")) s.prediction = x.value;
    else if (x.matches("[data-speech]")) { s.speech = x.value; x.setCustomValidity(""); }
    else return;
    save();
  };
  root.onsubmit = ev => {
    ev.preventDefault();
    if (stale) return warning();
    if (s.phase==="predict") transition("observe");
    else if (s.phase==="exam") transition(grade(set,s.answers).passed ? "explain":"review");
    else if (s.phase==="explain") {
      if (!s.speech.trim()) {
        const field = root.querySelector("textarea");
        field.setCustomValidity("직접 설명한 내용을 적어 주세요.");
        return field.reportValidity();
      }
      s.done = true;
      s.lastSpeech = s.speech;
      transition("complete");
    }
  };
  root.onclick = ev => {
    const action = ev.target.closest("button")?.dataset.do;
    if (!action) return;
    if (action==="load") {
      answers.forEach(a=>a.open=false);
      stale = false;
      s = bookState();
      render(true);
      return;
    }
    if (stale) return warning();
    if (action==="save") save();
    if (action==="next" || action==="back") { s.step += action==="next"?1:-1; transition("observe"); }
    if (action==="start") transition("exam");
    if (action==="reveal") transition("review");
    if (action==="retry") {
      answers.forEach(a=>a.open=false);
      const observed = s.prediction && s.step===task.steps.length-1;
      s = { ...fresh((s.seed+1)%1e9), done:s.done, lastSpeech:s.lastSpeech, prediction:s.prediction, step:s.step };
      transition(observed ? "exam" : "predict");
    }
  };
  answers.forEach(a=>a.ontoggle = () => {
    if (a.open && !stale && s.phase!=="review") {
      s.phase = "review";
      save();
      render();
    }
  });
  render();
  return () => { stale=true; warning(); };
}
