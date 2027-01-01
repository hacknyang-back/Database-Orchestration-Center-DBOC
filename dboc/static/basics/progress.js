// v1.5 has no course records. Keep its preferences and every unrelated key intact.
export const units = Array.from({ length: 17 }, (_, i) =>
  (i < 7 ? "T" : "S") + String(i < 7 ? i+1 : i-6).padStart(2, "0"));
export const ids = [...units, "final"];
export const ranks = [
  ["DB 입문", 0], ["데이터 모델러", 3], ["SQL 실습생", 7],
  ["SQL 분석가", 10], ["DB 운영자", 13], ["DB 관리자", 17], ["마에스트로 최종 수료", 18]
];

export function progress(records) {
  const next = ids.find(id => !records[id]?.done);
  const through = next ? ids.indexOf(next) : ids.length;
  const badges = ranks.filter(([,n]) => n <= through);
  return {
    next, badges, rank: badges.at(-1)[0],
    completed: units.filter(id => records[id]?.done),
    review: ids.filter(id => records[id]?.phase === "review")
  };
}

export const prefix = "dboc.basics.v1.";
export const fresh = (seed = Math.floor(Math.random()*1000000)) => ({
  v: 1, seed, phase: "predict", done: false, prediction: "", step: 0, answers: [], speech: ""
});

export function valid(s, id) {
  const short = (v,n) => typeof v === "string" && v.length <= n;
  return s?.v === 1 && Number.isSafeInteger(s.seed) && s.seed >= 0 && s.seed < 1e9 &&
    ["predict","observe","exam","review","explain","complete"].includes(s.phase) &&
    typeof s.done === "boolean" && (s.phase !== "complete" || s.done) &&
    (!s.done || (short(s.lastSpeech,800) && s.lastSpeech.trim().length > 0)) &&
    short(s.prediction,10) && Number.isInteger(s.step) && s.step >= 0 && s.step < 20 &&
    Array.isArray(s.answers) && s.answers.length <= (id === "final" ? 8 : 5) &&
    s.answers.every(x => x === null || short(x,200)) && short(s.speech,800);
}

// A bad or unavailable slot never becomes permission to replace it. Keep unsaved
// changes in memory across navigation. Compare the original again inside a tab lock.
export function notebook(storage) {
  const records = {}, issues = {}, raw = {}, dirty = new Set();
  function read(id) {
    if (dirty.has(id)) return;
    try {
      const text = storage().getItem(prefix+id);
      if (text === null) delete records[id];
      else {
        const value = JSON.parse(text);
        if (!valid(value,id)) throw Error();
        records[id] = value;
      }
      raw[id] = text;
      delete issues[id];
    } catch {
      issues[id] = "기록을 읽지 못했습니다. 원본은 보존하고 이 탭에서만 이어갑니다.";
      delete raw[id];
    }
  }
  ids.forEach(read);
  async function locked(fn) {
    if (!globalThis.navigator?.locks) return fn();
    // Firefox reports exceptions thrown directly out of the Web Locks callback
    // even when the returned promise is handled. Propagate after releasing it.
    const failure = await navigator.locks.request(prefix, () => {
      try { fn(); }
      catch (err) { return err; }
    });
    if (failure) throw failure;
  }
  async function save(id, data) {
    records[id] = data;
    dirty.add(id);
    if (!(id in raw)) {
      // Permission can return mid-session. A nonempty unread slot is never replaced.
      try {
        if (storage().getItem(prefix+id) !== null) return;
        raw[id] = null;
      } catch { return; }
    }
    const text = JSON.stringify(data);
    try {
      await locked(() => {
        if (records[id] !== data) return;  // a more recent keystroke is already queued
        const store = storage();
        if (store.getItem(prefix+id) !== raw[id]) {
          issues[id] = "다른 탭의 변경을 보존했습니다. 이 탭의 변경은 저장되지 않았습니다. 새로고침해 최신 기록을 확인하세요.";
          return;
        }
        store.setItem(prefix+id, text);
        raw[id] = text;
        dirty.delete(id);
        delete issues[id];
      });
    } catch {
      issues[id] = "저장 실패 · 이 탭에만 남습니다. 브라우저 저장 권한과 여유 공간을 확인한 뒤 다시 저장하세요.";
    }
  }
  async function erase(unit) {
    if (unit!==undefined && !ids.includes(unit)) throw Error("unknown unit");
    await locked(() => {
      const store = storage();
      for (const id of unit?[unit]:ids) {
        store.removeItem(prefix+id);
        dirty.delete(id);
        read(id);
      }
    });
  }
  return { records, issues, save, erase, read, dirty };
}
