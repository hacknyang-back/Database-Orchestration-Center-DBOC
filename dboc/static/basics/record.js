// The lab produces one complete run. No arbitrary text, HTML, URLs or cross-file references.
const exact = (x, keys) => x && typeof x === "object" && !Array.isArray(x) &&
  Object.keys(x).sort().join(" ") === keys && Object.keys(x).length === keys.split(" ").length;
const number = n => Number.isFinite(n) && n >= 0 && n < 1e9;
const count = x => typeof x==="string" && /^[0-9]{1,10}$/.test(x);
const decimal = x => typeof x==="string" && /^[0-9]{1,10}(?:\.[0-9]{1,4})?$/.test(x);
const optional = f => x => x===null || f(x);
const gtid = x => typeof x==="string" && /^0-101-[1-9]\d{0,9}$/.test(x);
const schema = {
  join: ["AND WHERE",number,count,count,decimal,optional(count),optional(count),optional(decimal),optional(count),optional(count),optional(decimal)],
  lock: ["COMMIT ROLLBACK",count,count,count,x=>x===null || x===1020 || count(x),"read wait conflict end snapshot new"],
  timeout: [count,x=>x===1205,"0 1","0 1",count],
  plan: [x=>[12,100000].includes(x),"c1 c2",x=>x===0||x===1,count,count,"ALL ref range index",x=>x===null||x==="ix_city",count,decimal,number],
  restore: ["dump commit hash load compare app pitr controls",optional(x=>count(x)||number(x)),optional(count),optional(number)],
  replica: [gtid,gtid,gtid,"Yes No","Yes No",optional(count),count,"102","0 1"]
};
function check(ok) {
  if (!ok) throw Error("비교 보류 · 형식, 대상, 순서 또는 회차가 맞지 않습니다. 도구가 생성한 원본을 선택하세요.");
}
export function verify(data) {
  check(exact(data,"engine frames run v") && data.v===1 && typeof data.run==="string" &&
    /^[a-f0-9]{16}$/.test(data.run) && typeof data.engine==="string" && /^11\.8\.\d{1,3}$/.test(data.engine) &&
    Array.isArray(data.frames) && data.frames.length<=32);
  let last=-1, time=0;
  for (const f of data.frames) {
    check(exact(f,"at ms scene values") && typeof f.scene==="string" && Object.hasOwn(schema,f.scene) &&
      Number.isSafeInteger(f.at) && f.at>=time && f.at>=1e12 && f.at<4e12 &&
      Number.isSafeInteger(f.ms) && f.ms>=last && number(f.ms));
    const rules = schema[f.scene];
    check(Array.isArray(f.values) && f.values.length===rules.length && rules.every((r,i)=>
      typeof r==="function" ? r(f.values[i]) : r.split(" ").includes(f.values[i])));
    last=f.ms; time=f.at;
  }
  let i=0;
  const take = scene => {
    const frame=data.frames[i++];
    check(frame?.scene===scene);
    return frame.values;
  };
  const on=take("join"), where=take("join");
  check(on[0]==="AND" && on[1]===3 && where[0]==="WHERE" && where[1]===1);
  check(on.slice(2).join("|")==="1|1|100.00|0|1||0|1|" && where.slice(2).join("|")==="1|1|100.00||||||");
  const [,a,b] = data.frames[i]?.values || [];
  check(a!==b);
  for (const action of ["COMMIT","ROLLBACK"]) {
    const phases=["read","wait","end"];
    if (action==="COMMIT" && data.frames[i+2]?.values[5]==="conflict") phases.splice(2,0,"conflict");
    else if (action==="ROLLBACK") phases.push("snapshot","new");
    for (const phase of phases) {
      const [end,ia,ib,,v,state]=take("lock");
      check(ia===a && ib===b && state===phase && end===(["snapshot","new"].includes(phase)?"COMMIT":action)
        && (v===null)===(phase==="wait") && (v===1020)===(phase==="conflict"));
    }
  }
  check(take("timeout")[0]===b);
  for (const size of [12,100000]) for (const index of [0,1]) for (const city of ["c1","c2"]) {
    const v=take("plan");
    check(v[0]===size && v[1]===city && v[2]===index);
    if (index) check([3,4].every(k=>v[k]===data.frames[i-3].values[k]));
  }
  let elapsed=0;
  for (const step of "dump commit hash load compare app pitr controls".split(" ")) {
    const [name,rows,total,ms]=take("restore");
    const count={dump:12,commit:13,hash:null,load:null,compare:12,app:12,pitr:13,controls:13}[step];
    check(name===step && (rows===null?null:Number(rows))===count);
    check(total===(!count || step==="controls"?null:count===12?"13740000":"13740042"));
    if(["load","compare","app","pitr"].includes(step)) {
      check(ms!==null && ms>=elapsed);
      elapsed=ms;
    } else check(ms===null);
  }
  if (i<data.frames.length) {
    const before=take("replica"), after=take("replica");
    check(before[0]===after[0] && before[0]===before[1] && after[0]===after[1] && after[1]===after[2] &&
      +before[2].split("-")[2]<+before[0].split("-")[2] && before[4]==="No" && after[4]==="Yes" &&
      before[3]==="Yes" && after[3]==="Yes" && before[6]==="1" && after[6]==="2" &&
      before[8]==="0" && after[8]==="1");
  }
  check(i===data.frames.length);
  return data;
}
export async function readFile(file) {
  check(file.size>0 && file.size<=32768);
  const raw=new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer());
  // Generated files contain only simple ASCII tokens and never need escaped or repeated keys.
  check(!raw.includes("\\") && !/[^\x09\x0a\x0d\x20-\x7e]/.test(raw));
  const parsed=JSON.parse(raw);
  check((raw.match(/"[^"]*"\s*:/g)||[]).length===4+4*parsed.frames?.length);
  return verify(parsed);
}
