import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { grade, questions } from "../dboc/static/basics/exam.js";
import { fresh, ids, units, ranks, progress, prefix, notebook } from "../dboc/static/basics/progress.js";

const data = id => JSON.parse(readFileSync(new URL(`../dboc/static/basics/results/${id}.json`, import.meta.url)));
const examples = { ...data("T05").examples, ...data("T06").examples };
for (const id of ids) test(id + " · distinct retry, independent numeric answers, partial credit", () => {
  for (let seed=0; seed<112; seed++) {
    const q = questions(id, seed, examples);
    const retry = questions(id, seed+1, examples);
    assert.equal(q.length, id === "final" ? 8 : 5);
    assert.equal(q.filter(x => !x.options).length, id === "final" ? 4 : 2);
    assert.ok(q.every(x => x.prompt && x.why && (x.options ? x.options.includes(x.answer) && new Set(x.options).size === 2 : /^\d+$/.test(x.answer))));
    assert.notDeepEqual(q.map(x=>x.prompt).sort(), retry.map(x=>x.prompt).sort());
    assert.deepEqual(q, questions(id, seed, examples));
    const answers = q.map(x=>x.answer);
    assert.ok(grade(q,answers).passed);
    answers[1] = "";
    assert.equal(grade(q,answers).score, q.length-1);
    assert.equal(grade(q,[]).score, 0);
    assert.ok(!grade(q,answers).passed);
  }
});
test("recompute every generated project join from individual order pairs", () => {
  for (let seed=0; seed<18; seed++) {
    const q = questions("final",seed,examples);
    const missing = seed%2 ? 1 + Number(seed%9 >= 3) : Number(seed%9 >= 3);
    const matched = (seed%2 ? 0 : [4,4,4,4,3,3,3,3,2][seed%9]) + (seed%9 < 3 ? 2 : 0);
    assert.equal(+q.find(x=>x.prompt.includes("결과 줄")).answer, missing+matched);
    assert.equal(+q.find(x=>x.prompt.includes("묶음 수")).answer, missing);
  }
});
test("no credit for visits, no skipping ranks or awarding an early diploma", () => {
  const records = { final: {done:true} };
  for (const id of units) records[id] = fresh();
  for (const [i,id] of units.entries()) {
    assert.equal(progress(records).rank, ranks.filter(([,n])=>n<=i).at(-1)[0]);
    records[id].done = true;
  }
  assert.equal(progress(records).badges.length,7);
  records.final.done = false;
  assert.equal(progress(records).rank, "DB 관리자");
});
test("stale tabs, unknown versions, corrupt records, storage errors and recovery", async () => {
  const map = new Map([["dboc_theme","light"],[prefix+"S01","{"],[prefix+"T02",'{"v":2}']]);
  const store = () => ({ getItem:k=>map.get(k)??null, setItem:(k,v)=>map.set(k,v), removeItem:k=>map.delete(k) });
  const a = notebook(store), b = notebook(store);
  await a.save("T01",fresh(7));
  await b.save("T01",fresh(8));
  await b.save("S01",fresh());
  await b.save("T02",fresh());
  assert.equal(Object.keys(b.issues).length,3);
  assert.equal(notebook(store).records.T01.seed,7);
  assert.equal(map.get(prefix+"S01"),"{");
  assert.equal(map.get(prefix+"T02"),'{"v":2}');
  const broken = notebook(()=>{throw Error()});
  await broken.save("S02",fresh(9));
  assert.equal(broken.records.S02.seed,9);
  await a.erase();
  assert.deepEqual([...map], [["dboc_theme","light"]]);
});

import { observation, explain } from "../dboc/static/basics/observe.js";

test("each prediction is consistent with its stored example or labelled model", () => {
  const expected = [3,2,5,2,4,2,7,7,3,1,5,10,1,1,1,1000,12,1];
  for (const [i,id] of ids.entries()) {
    const doc = id==="final" ? null : JSON.parse(readFileSync(new URL(`../dboc/static/basics/units/${id}.json`, import.meta.url)));
    const recorded = doc?.db ? data(id).examples : examples;
    const task = observation(id,recorded,doc);
    assert.equal(task.expected, expected[i],id);
    assert.ok(task.prompt && task.steps.length >= 2 && (explain[id] || id==="final"));
    for (const step of task.steps) {
      assert.ok(step.title && step.why);
      if (["T02","T07"].includes(id)) assert.ok(step.figure);
      else assert.ok(step.st.sql && recorded[step.key].includes(step.st));
    }
  }
});

test("unit calculation keys for a two-by-three example and a three-by-four retry", () => {
  // Known counts worked separately for the two scenarios, independent of question order.
  const pairs = [
    [[5,6],[7,12]], [[2,6],[3,12]], [[3,7],[4,10]], [[1,5],[2,7]],
    [[3,6],[8,12]], [[2,6],[3,12]], [[2,6],[3,12]], [[2,3],[3,4]],
    [[2,3],[3,7]], [[2,3],[3,4]], [[1,2],[2,3]], [[4,6],[9,12]],
    [[2,3],[3,4]], [[2,2],[3,7]], [[2,3],[3,4]], [[2,5],[3,7]], [[2,5],[3,7]]
  ];
  units.forEach((id,i)=>pairs[i].forEach((pair,seed)=>{
    const calc = questions(id,seed).filter(q=>!q.options);
    assert.deepEqual(calc.map(q=>Number(q.answer)).sort((a,b)=>a-b),pair,id);
    assert.equal(grade(calc,["",""]).score,0);
    assert.equal(grade(calc,calc.map(q=>"0"+q.answer)).score,2);
  }));
});

test("correct answer positions vary and old answers do not unlock the next attempt", () => {
  for (const id of ids) {
    const positions = new Set();
    for (let seed=0; seed<50; seed++) {
      const set = questions(id,seed,examples);
      positions.add(set.map(q=>q.options?.indexOf(q.answer)??"-").join(""));
      assert.ok(!grade(questions(id,seed+1,examples),set.map(q=>q.answer)).passed);
    }
    assert.ok(positions.size>5,id);
  }
});

test("a failed write is retried without overwriting malformed or future records", async () => {
  let failure = true;
  const map = new Map();
  const book = notebook(()=>{
    if (failure) throw Error();
    return {getItem:k=>map.get(k)??null, setItem:(k,v)=>map.set(k,v)};
  });
  await book.save("T01",fresh(1));
  failure = false;
  await book.save("T01",fresh(2));
  assert.equal(JSON.parse(map.get(prefix+"T01")).seed,2);
  assert.equal(book.issues.T01,undefined);
  map.set(prefix+"T02",JSON.stringify({...fresh(),done:true,phase:"complete"}));
  await book.save("T02",fresh(3));
  assert.ok(book.issues.T02);
  assert.equal(JSON.parse(map.get(prefix+"T02")).phase,"complete");
});
