"""Run directly with Python + Playwright. No controller, network or real user profile."""
import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "dboc/static"
HOME = "https://course.invalid/"
BASE = HOME + "#/basics"
PREFIX = "dboc.basics.v1."
UNITS = [u["id"] for p in json.loads((STATIC / "basics/index.json").read_text())["parts"] for u in p["units"]]
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
MOCK = {"/api/setup": {"needs_setup": False}, "/api/me": {"username": "student", "role": "viewer"},
        "/api/overview": {"hosts": {}, "active_jobs": [], "collector": {"sql": None, "os": None}, "now": 0}}


def setup(browser):
    ctx = browser.new_context(service_workers="block", viewport={"width": 1280, "height": 850})
    ctx.set_default_timeout(6000)
    errors, requests = [], []

    def local(route):
        r = route.request
        path = urlsplit(r.url).path
        requests.append(path)
        if r.url.startswith(HOME) and r.method == "GET":
            if path in MOCK:
                return route.fulfill(json=MOCK[path])
            file = STATIC / ("index.html" if path == "/" else path.removeprefix("/static/"))
            if STATIC in file.resolve().parents and file.is_file():
                return route.fulfill(path=file, headers={"Content-Security-Policy": CSP})
        errors.append((r.method, r.url))
        route.abort()

    ctx.route("**/*", local)
    ctx.on("page", lambda page: page.on("pageerror", lambda err: errors.append(err.stack or str(err))))
    ctx.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    return ctx, requests, errors


def phase(p, value):
    p.locator(f'[data-phase="{value}"]').wait_for()


def action(p, name):
    p.locator(f'[data-do="{name}"]').click()


def record(p, unit):
    return p.evaluate("key=>JSON.parse(localStorage.getItem(key))", PREFIX+unit)


def saved(p, unit, value):
    p.wait_for_function("([key,v])=>JSON.parse(localStorage.getItem(key))?.phase===v", arg=[PREFIX+unit, value])


def observe(p):
    phase(p, "predict")
    field = p.locator("[data-predict]")
    field.fill("0")
    field.press("Enter")
    phase(p, "observe")
    while p.locator('[data-do="next"]').count():
        action(p, "next")
    action(p, "back")
    action(p, "next")
    action(p, "start")
    phase(p, "exam")


def solve(p, unit, wrong=False):
    # Drive the public form. The numerical oracle is checked separately in the node suite.
    saved(p, unit, "exam")
    answers = p.evaluate("""async ([id, seed]) => {
        const {questions} = await import('/static/basics/exam.js');
        const data = {};
        if (id==='final') for (const file of ['T05','T06'])
          Object.assign(data,(await (await fetch('/static/basics/results/'+file+'.json')).json()).examples);
        return questions(id,seed,data).map(q => q.answer);
    }""", [unit, record(p, unit)["seed"]])
    assert len(answers) == (8 if unit == "final" else 5)
    for i, answer in enumerate(answers):
        options = p.locator(f'[data-answer="{i}"]')
        if options.count() == 1:
            options.fill("9999999" if wrong and i == 0 else answer)
        else:
            for option in options.all():
                if (option.input_value() == answer) != (wrong and i == 0):
                    option.check()
                    break
    p.locator(".m-course [type=submit]").click()
    phase(p, "review" if wrong else "explain")


def full(p):
    p.goto(BASE)
    p.locator("[data-rank]").wait_for()
    assert p.locator("[data-rank]").inner_text() == "DB 입문"
    p.locator('.b-units a[href="#/basics/T01"]').click()
    for i, unit in enumerate(UNITS + ["final"]):
        phase(p, "predict")
        assert p.url.endswith("/"+unit) and not record(p,unit)
        if i == 0:
            p.locator(".b-ans summary").first.press("Enter")
            phase(p,"review")
            saved(p,unit,"review")
            p.reload()
            phase(p, "review")
            action(p,"retry")
        observe(p)
        if i in (0,17):
            solve(p, unit, True)
            assert ("4 / 5" if i == 0 else "7 / 8") in p.locator(".m-course").inner_text()
            old = p.locator(".m-results").inner_text()
            action(p, "retry")
            action(p, "reveal")
            phase(p, "review")
            assert p.locator(".m-results").inner_text() != old
            action(p, "retry")
        if i == 3:
            p.locator('input[data-answer][inputmode]').first.fill("777")
            p.wait_for_function("key=>JSON.parse(localStorage.getItem(key)).answers.includes('777')", arg=PREFIX+unit)
            p.reload()
            phase(p,"exam")
            assert p.locator('input[data-answer][inputmode]').first.input_value()=="777"
        solve(p, unit)
        assert not record(p,unit)["done"]
        p.locator("[data-speech]").fill("연습 결과와 조건을 대조한 자동 시험입니다. <b>태그</b>")
        p.locator('.m-course input[type=checkbox]').check()
        p.locator(".m-course [type=submit]").click()
        phase(p, "complete")
        saved(p, unit, "complete")
        assert record(p,unit)["done"]
        title = p.locator(".m-course h3").first.inner_text()
        print(unit, title, flush=True)
        rank = {2:"데이터 모델러",6:"SQL 실습생",9:"SQL 분석가",12:"DB 운영자",16:"DB 관리자",17:"마에스트로 최종 수료"}
        if i in rank:
            assert title.startswith(rank[i])
        p.locator(".m-course a.primary").click()
    p.locator(".m-ranks .earned").last.wait_for()
    assert p.locator(".earned").count()==7
    p.reload()
    p.locator(".earned").last.wait_for()
    assert p.locator(".earned").count()==7
    p.goto(BASE+"/S10")
    phase(p,"complete")
    action(p,"retry")
    action(p,"reveal")
    saved(p,"S10","review")
    assert record(p,"S10")["done"] and record(p,"S10")["lastSpeech"].endswith("</b>")
    assert not p.locator(".m-course details p b").count()
    p.goto(BASE)
    p.locator(".earned").last.wait_for()
    assert p.locator(".earned").count()==7
    assert "복습 대상 · S10" in p.locator(".m-course").inner_text()


def fit(p):
    overflow = p.evaluate("""() => ['html','#page','#view','.m-course'].flatMap(sel=>{
        const el=document.querySelector(sel);
        return el && el.scrollWidth>el.clientWidth+1 ? [[sel,el.scrollWidth,el.clientWidth]] : [];
    })""")
    if overflow:
        print(p.evaluate("""() => {
          const v=document.querySelector('#view');
          return [document.documentElement.style.zoom,...[...v.querySelectorAll('*')].filter(e=>e.getBoundingClientRect().right>v.getBoundingClientRect().right+1 && !e.parentElement.closest('.tablewrap,pre')).slice(0,20).map(e=>[e.tagName,e.className,e.clientWidth,e.scrollWidth,e.textContent.slice(0,50)])];
        }"""))
    assert not overflow, (p.url, p.viewport_size,overflow)


def matrix(p):
    p.goto(BASE)
    visits = 0
    for design in ["classic","ember","arena","dense"]:
        for theme in ["light","dark"]:
            p.evaluate("""([d,t])=>{localStorage.setItem("dboc.design",d); localStorage.setItem("dboc_theme",t)}""",[design,theme])
            p.reload()
            p.locator("[data-rank]").wait_for()
            assert p.evaluate("()=>[document.documentElement.dataset.skin||document.documentElement.dataset.design,document.documentElement.dataset.theme]")==[design,theme]
            for width in [320,390,768,1440]:
                p.set_viewport_size({"width":width,"height":850})
                fit(p)
                visits+=1
            p.locator('a[href="#/basics/S05"]').first.click()
            phase(p,"predict")
            for zoom in [1,1.25,1.5,1.75,2]:
                p.evaluate("z=>document.documentElement.style.zoom=z",zoom)
                for width in ([320,390,768,1440] if zoom == 1 else [1280]):
                    p.set_viewport_size({"width":width,"height":850})
                    fit(p)
                    visits+=1
            p.evaluate("()=>document.documentElement.style.zoom=1")
            p.goto(BASE)
            p.locator("[data-rank]").wait_for()
    print("layout checks",visits,flush=True)


def recovery(p):
    p.goto(BASE+"/T01")
    phase(p,"predict")
    peer = p.context.new_page()
    peer.goto(BASE+"/T01")
    phase(peer,"predict")
    p.locator("[data-predict]").fill("3")
    peer.locator('[data-do="load"]').wait_for()
    action(peer,"load")
    assert peer.locator("[data-predict]").input_value()=="3"
    peer.goto(BASE+"/S03")
    phase(peer,"predict")
    peer.locator("[data-predict]").fill("1")
    saved(peer,"S03","predict")
    peer.close()
    p.locator("[data-predict]").press("Enter")
    saved(p,"T01","observe")
    p.locator("[data-mode]").press("Enter")
    phase(p,"predict")
    p.locator(".m-guide summary").press("Space")
    assert p.locator(".m-guide").get_attribute("open") is not None
    observe(p)
    action(p,"reveal")
    phase(p,"review")
    p.reload()
    phase(p,"predict")
    assert p.locator(".m-guide").count()==1
    p.locator("[data-mode]").click()
    phase(p,"observe")
    assert p.locator(".m-guide").count()==0
    assert record(p,"S03")["prediction"]=="1"
    assert record(p,"T01")["prediction"]=="3"

    p.evaluate("""prefix=>{
      localStorage.setItem('dboc_theme','dark');
      localStorage.setItem(prefix+'S04','{');
      localStorage.setItem(prefix+'S05','{"v":99}');
    }""", PREFIX)
    p.goto(BASE+"/S04")
    p.reload()
    phase(p,"predict")
    assert "원본" in p.locator("[data-warning]").inner_text()
    observe(p)
    assert p.evaluate("k=>localStorage.getItem(k)",PREFIX+"S04")=="{"
    p.goto(BASE+"/T02")
    phase(p,"predict")
    p.evaluate("""prefix=>{
        window.originalWrite=Storage.prototype.setItem;
        Storage.prototype.setItem=function(k,v){
          if(k.startsWith(prefix))throw new DOMException('full','QuotaExceededError');
          return window.originalWrite.call(this,k,v);
        }
    }""",PREFIX)
    p.locator("[data-predict]").fill("2")
    p.locator('[data-do="save"]').wait_for()
    assert not record(p,"T02")
    p.evaluate("()=>{Storage.prototype.setItem=window.originalWrite}")
    action(p,"save")
    saved(p,"T02","predict")
    assert record(p,"T02")["prediction"]=="2"
    p.goto(BASE)
    p.locator(".m-course summary").click()
    p.once("dialog",lambda dialog:dialog.dismiss())
    p.locator("[data-erase]").click()
    assert record(p,"T01")
    p.once("dialog",lambda dialog:dialog.accept())
    p.locator("[data-erase]").click()
    p.wait_for_function("k=>!localStorage.getItem(k)",arg=PREFIX+"T01")
    assert p.evaluate("()=>localStorage.getItem('dboc_theme')")=="dark"
    assert p.evaluate("prefix=>Object.keys(localStorage).every(k=>!k.startsWith(prefix))",PREFIX)

    p.add_init_script("""const get=Storage.prototype.getItem;
        Storage.prototype.getItem=function(k) {
          if(k.startsWith('dboc.basics.v1.')) throw new DOMException('denied','SecurityError');
          return get.call(this,k);
        }""")
    p.goto(BASE+"/S01")
    p.reload()
    phase(p,"predict")
    assert "원본" in p.locator("[data-warning]").inner_text()
    observe(p)
    p.goto(BASE)
    p.locator("[data-rank]").wait_for()
    p.goto(BASE+"/S01")
    phase(p,"exam")


def regression(p):
    p.goto(HOME+"#/explore")
    p.locator(".x-card").first.wait_for()
    assert p.locator(".x-card").count()==11
    p.goto(HOME+"#/academy")
    p.locator(".x-missions").wait_for()
    assert p.locator("#gl dt").count()
    p.goto(BASE+"/lab")
    p.locator(".b-files").wait_for()
    assert p.locator(".b-files a[download]").count()>=5
    p.set_viewport_size({"width":320,"height":790})
    for unit in UNITS:
        p.goto(BASE+"/"+unit)
        phase(p,"predict")
        fit(p)
        for btn in p.locator(".b-seg button").all():
            if btn.is_visible():
                btn.press("Enter")
                assert btn.get_attribute("aria-pressed")=="true"
                fit(p)
        if unit == "S05":
            for example, count in [(3,8),(4,10),(5,9),(6,60)]:
                p.locator(".b-block:has([data-pair]) .b-seg button").nth(example-3).press("Enter")
                field = p.locator("[data-pair]")
                assert field.get_attribute("max")==str(count)
                field.press("End")
                trace = p.locator(".m-trace output").inner_text()
                assert f"{count} / {count}줄" in trace
                if example in [4,5]:
                    assert "NULL" in trace
                if example==6:
                    assert "번호 비교 없이" in trace
        p.locator("[data-practice]").press("Enter")
        assert p.locator("[data-phase]").evaluate("el=>el===document.activeElement")
        observe(p)
        fit(p)
        action(p,"reveal")
        fit(p)
    p.goto(BASE+"/S07:wait-1.5")
    p.locator(".b-duo").first.wait_for()
    assert p.locator(".b-duo li").count()==1
    p.goto(BASE+"/S07:wait-4")
    p.locator(".b-duo li:nth-child(4)").wait_for()
    assert "기다리는 중" in p.locator(".b-duo").inner_text()
    p.locator('[data-go="1"]').press("Enter")
    assert "기다리는 중" not in p.locator(".b-duo").inner_text()


def main(engine, checks):
    with sync_playwright() as pw:
        launcher = getattr(pw, engine)
        browser = launcher.launch(executable_path=launcher.executable_path if engine=="webkit" else None)
        print(engine,browser.version,flush=True)
        for check in checks:
            ctx, requests, errors = setup(browser)
            p = ctx.new_page()
            try:
                p.goto(HOME+"#/password")
                p.locator("#view h1").wait_for()
                assert not [x for x in requests if "basics" in x]
                globals()[check](p)
                assert not errors, errors
                print(check, "OK",flush=True)
            except Exception:
                print(p.url, errors, p.locator("#view").inner_text()[:450], flush=True)
                raise
            finally:
                ctx.close()
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("engine", choices=["chromium","firefox","webkit"])
    parser.add_argument("checks",nargs="+",choices=["full","matrix","recovery","regression"])
    args = parser.parse_args()
    main(args.engine,args.checks)
