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
