import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import {verify,readFile} from "../dboc/static/basics/record.js";
import {student,teacher} from "../dboc/static/basics/print.js";
import {sample,attachComparison} from "../dboc/static/observation.js";
const source=fs.readFileSync(new URL("../dboc/static/basics/order.json",import.meta.url),"utf8");
const valid=()=>JSON.parse(source);
test("a complete lab, optional replication, no unknown or duplicate fields",async()=>{
  assert.equal((await readFile(new Blob([source]))).frames.length,30);
  const data=valid();
  data.frames.splice(-2);
  verify(data);
  for(const raw of [source.replace('"v": 1','"v": 2, "v": 1')," ".repeat(33000),"{",source.replace("11.8.10","<img>")])
    await assert.rejects(readFile(new Blob([raw])));
});
test("bad references, oversized counts, broken timelines and mismatched pairs are refused",()=>{
  for(const tamper of [
    d=>d.extra=0,d=>d.frames[0].values[1]=1e8,d=>d.frames[1].ms=-1,d=>d.frames[0].values[0]="<script>",
    d=>d.frames[3].values[1]="123",d=>d.frames[14].values[3]="0",d=>d.frames.pop(),
    d=>d.frames.at(-1).values[0]="1-101-7",d=>d.frames[3].scene="__proto__",d=>d.frames[4].values.push(""),
    d=>d.frames[1].at=0,d=>d.frames[3].values[2]=d.frames[3].values[1]
  ]) {const d=valid(); tamper(d); assert.throws(()=>verify(d));}
});
test("student document has no answer, link, asset, metadata or active markup",()=>{
  assert.doesNotMatch(student(),/강사|정답|1020|수신만|101,301|<!--|href|src=|script|hidden|https?:|url\(|display:|password|@import/i);
  assert.match(teacher(),/강사용/);
});
function host(ts=1,id=1) {
  return {id,hostkey_fingerprint:"test",services:[{id:1,host_id:id,kind:"mariadb",observed_at:ts,
    server_id:101,gtid_domain_id:0,observed:{sql_ok:true,server_id:101}}],observations:{mariadb:{
    value:{read_only:"OFF",server_id:101,gtid_domain_id:0,row_lock_waits:ts},age_s:2,ts}}};
}
test("unknown and partial samples cannot stand for zero",()=>{
  for(const change of [h=>h.services[0].stale=true,h=>h.services[0].server_id=3,h=>h.observations.mariadb.age_s=40,
    h=>h.services[0].observed.sql_ok=false,h=>h.observations.mariadb.error="denied",h=>h.id=2]) {
    const h=host();change(h);assert.throws(()=>sample(h,1));
  }
});
test("late responses, target switch, old snapshots after reconnect, detached views and permission loss",async()=>{
  const output={}, root={isConnected:true,querySelector:()=>output};
  const deferred=[];
  attachComparison(root,1,()=>new Promise((resolve,reject)=>deferred.push({resolve,reject})),String);
  const click=compare=>root.onclick({target:{closest:()=>({dataset:{compare}})}});
  async function answer(cmd,h) { const done=click(cmd); deferred.pop().resolve(h); await done; }
  await answer("pin",host());
  const late=click("again");
  await answer("again",host(3));
  const latest=output.innerHTML;
  deferred.pop().resolve(host(2)); await late;
  assert.match(latest,/변경 · 3/);
  assert.equal(output.innerHTML,latest);
  for(const h of [host(2),host(4,2),{...host(4),hostkey_fingerprint:"new"}]){
    await answer("again",h); assert.match(output.textContent,/보류/);
  }
  const fail=click("again");deferred.pop().reject(Error());await fail;
  assert.match(output.textContent,/확인 불가/);
  root.isConnected=false;
  await answer("again",host(5)); assert.equal(output.innerHTML,latest);
});
