"""Playwright against this checkout's HTTPS Controller. Always disposable, never takes a target URL."""
import argparse
import base64
import hashlib
from cryptography import x509
from cryptography.hazmat.primitives import serialization
import json
import os
import secrets
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import contextmanager, ExitStack
from pathlib import Path

import maestro_browser as course
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def controller(code, data, port, cred):
    env = {k: v for k,v in os.environ.items() if not k.startswith("DBOC_")}
    env.update(DBOC_DATA_DIR=str(data/"state"), DBOC_MASTER_KEY=str(data/"key"),
               DBOC_LISTEN="127.0.0.1", DBOC_PORT=str(port), DBOC_CONTROLLER_IP="127.0.0.1")
    home = f"https://127.0.0.1:{port}/"
    with (data/"run.log").open("ab") as log:
        proc = subprocess.Popen([sys.executable, "-m", "dboc.main"], cwd=code, env=env,
                                stdout=log, stderr=subprocess.STDOUT)
        try:
            for _ in range(300):
                if proc.poll() is not None:
                    raise RuntimeError("startup failed")
                cert = data/"state/tls/cert.pem"
                try:
                    ctx = ssl.create_default_context(cafile=str(cert))
                    with urllib.request.urlopen(home+"api/setup", context=ctx, timeout=2) as r:
                        setup = json.load(r)["needs_setup"]
                    break
                except (OSError, ValueError):
                    time.sleep(.1)
            else:
                raise TimeoutError("startup")
            spki=x509.load_pem_x509_certificate(cert.read_bytes()).public_key().public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
            proc.data=data
            proc.pin=base64.b64encode(hashlib.sha256(spki).digest()).decode()
            yield home, proc, setup, cred
        finally:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
            assert proc.returncode in (0, -signal.SIGTERM)


def fresh(stack, code=ROOT):
    d = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="maestro-")))
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        port = s.getsockname()[1]
    cred = dict(username="learner", password=secrets.token_urlsafe(24)+"!Aa8")
    return stack.enter_context(controller(code,d,port,cred))


def session(browser, server, errors):
    home, proc, setup, cred = server
    # The certificate is generated and verified above. This disposable context visits only this origin.
    ctx = browser.new_context(ignore_https_errors=True, service_workers="block", viewport={"width":1366,"height":768})
    ctx.set_default_timeout(12000)
    ctx.on("page", lambda p:p.on("pageerror", lambda err:errors.append(str(err))))
    ctx.on("response", lambda r: errors.append([r.status,r.url]) if r.status >= 400 else None)
    for path in (["setup","login"] if setup else ["login"]):
        assert proc.poll() is None
        response = ctx.request.post(home+"api/"+path, data=cred, headers={"X-DBOC":"1"})
        assert response.ok, (path,response.status)
    course.HOME, course.BASE = home, home+"#/basics"
    return ctx


def timing(p, cold):
    def stamp():
        return time.perf_counter_ns()/1e6
    t = stamp()
    p.goto(course.BASE, wait_until="domcontentloaded") if cold else p.evaluate("location.hash='/basics'")
    p.locator(".b-units").first.wait_for()
    first = stamp()
    p.locator('.b-units a[href="#/basics/S05"]').evaluate("a=>a.click()")
    p.locator(".b-seg button").first.wait_for(state="attached")
    opened = stamp()
    p.locator(".b-seg button").nth(1).evaluate("x=>x.click()")
    p.evaluate("document.body.offsetHeight")
    observed = stamp()
    p.evaluate("location.hash='/basics/S07'")
    p.locator(".b-duo").first.wait_for(state="attached")
    switched = stamp()
    p.evaluate("location.hash='/basics/S05'")
    p.locator(".b-seg button").first.wait_for(state="attached")
    return dict(home=first-t, open=opened-first, observe=observed-opened, switch=switched-observed, back=stamp()-switched)


def scenes(p,out, recording):
    p.goto(course.BASE)
    p.locator("[data-rank]").wait_for()
    def save(kind):
        with p.expect_download() as d:
            p.locator(f'[data-sheet="{kind}"]').click()
        path=out/(kind+".html")
        d.value.save_as(path)
        return path
    student=save("student")
    markup=student.read_text()
    assert all(word not in markup for word in ["learner","강사","정답","<script","href","src=","1020","비밀번호"])
    sheet=p.context.new_page()
    sheet.goto(student.as_uri())
    assert sheet.locator("section").count()==8
    sheet.emulate_media(media="print")
    sheet.pdf(path=out/"student.pdf",prefer_css_page_size=True)
    sheet.close()
    p.locator("[data-mode]").click()
    assert "강사" in save("teacher").read_text()
    assert not p.locator(".hn-side").is_visible()
    assert "learner" not in p.locator("body").inner_text()
    p.goto(course.BASE+"/S10")
    course.phase(p,"predict")
    p.locator("[data-scene]").click()
    dlg=p.locator("dialog.scene")
    dlg.wait_for()
    select=dlg.locator("select")
    dlg.locator("input").first.fill("직접 입력한 근거")
    dlg.locator('[data-sc="next"]').click()
    assert dlg.locator("article button").count()==3
    dlg.locator("article button").first.click()
    p.keyboard.press("r")
    assert dlg.locator("aside").is_visible()
    p.keyboard.press("ArrowLeft")
    assert not dlg.locator("aside").count()
    dlg.locator("summary").click()
    inp=dlg.locator("[type=file]")
    inp.set_input_files(dict(name="bad.json",mimeType="application/json",buffer=b'{"v":1}'))
    dlg.get_by_text("비교 보류",exact=False).wait_for()
    inp.set_input_files(recording)
    dlg.get_by_text("새 회차를",exact=False).wait_for()
    dlg.locator("summary").click()
    for topic,n in dict(keys=3,join=2,lock=10,plan=8,replica=2,cut=9,galera=3,restore=8,incident=6).items():
        select.select_option(topic)
        for step in range(n):
            nxt=dlg.locator('[data-sc="next"]')
            assert nxt.is_enabled(), (topic, step, dlg.inner_text())
            nxt.click()
            if topic=="join":
                dlg.locator('[data-k="1"]').first.click()
                assert "취소" in dlg.locator("article").inner_text()
            dlg.locator('[data-sc="reveal"]').click()
            assert dlg.locator("aside").is_visible()
            if step==0 and topic in ("join","replica","lock"):
                p.screenshot(path=out/(topic+".png"))
            assert "undefined" not in dlg.inner_text()
        assert not nxt.is_enabled()
        for w,h in [(320,740),(1920,1080),(1366,768)]:
            p.set_viewport_size(dict(width=w,height=h))
            assert dlg.evaluate("x=>x.scrollWidth<=x.clientWidth+1"), (topic,w)
    p.keyboard.press("Escape")
    dlg.wait_for(state="detached")
    p.locator("[data-mode]").click()
    p.goto(course.BASE+"/lab")
    p.locator(".b-files").wait_for()
    for a in p.locator(".b-files a[download]").all():
        name=a.get_attribute("download")
        orig=course.STATIC/"basics/sql"/name
        assert name==Path(name).name and orig.is_file()
        with p.expect_download() as f:
            a.click()
        f.value.save_as(out/name)
        assert orig.read_bytes()==(out/name).read_bytes()
    assert len(list(out.glob("*.sql")))==5
    p.goto(course.HOME+"#/inventory")
    p.locator("#view h1").wait_for()
    assert "서버" in p.locator("#view h1").inner_text()
    p.goto(course.HOME+"#/topology")
    p.get_by_text("규칙 검증",exact=True).wait_for()
    p.goto(course.HOME+"#/explore")
    p.locator(".x-card").first.wait_for()
    assert p.locator(".x-card").count()==11
    p.goto(course.HOME+"#/academy")
    p.locator(".x-missions").wait_for()
    print("scenes OK",flush=True)


def process_stat(pid):
    folder=Path("/proc")/str(pid)
    raw=(folder/"stat").read_text().rsplit(")",1)[1].split()
    sockets=0
    fds=list((folder/"fd").iterdir())
    for f in fds:
        try:
            sockets+=os.readlink(f).startswith("socket:")
        except OSError:
            pass
    return {"rssKiB":int(raw[21])*os.sysconf("SC_PAGE_SIZE")//1024, "fds":len(fds), "sockets":sockets,
            "cpu":(int(raw[11])+int(raw[12]))/os.sysconf("SC_CLK_TCK")}


class Meter:
    def __init__(self,p,server):
        self.p=p
        self.proc=server[1]
        self.cdp=p.context.new_cdp_session(p)
        self.browser=p.context.browser.new_browser_cdp_session()
        self.count=0
        self.failed=[]
        p.on("request", self.request)
        p.on("requestfailed", lambda req:self.failed.append([req.url.split("?",1)[0],req.failure]))
        self.cdp.send("Performance.enable")

    def request(self,_):
        self.count+=1

    def sample(self,gc=False):
        if gc:
            self.cdp.send("HeapProfiler.collectGarbage")
        processes={}
        for proc in self.browser.send("SystemInfo.getProcessInfo")["processInfo"]:
            try:
                processes[proc["type"]+str(proc["id"])]=process_stat(proc["id"])
            except FileNotFoundError:
                continue
        measures={x["name"]:x["value"] for x in self.cdp.send("Performance.getMetrics")["metrics"]}
        return dict(server=process_stat(self.proc.pid),browser=processes,requests=self.count,failed=self.failed.copy(),
                    heap=measures["JSHeapUsedSize"],nodes=measures["Nodes"],listeners=measures["JSEventListeners"],
                    dom=self.p.evaluate("document.getElementsByTagName('*').length"),
                    disk=sum(f.stat().st_size for f in self.proc.data.rglob("*") if f.is_file()))


def soak(p,server,args,errors):
    m=Meter(p,server)
    p.goto(course.BASE)
    p.locator("[data-rank]").wait_for()
    start=time.monotonic()
    count=0
    def record(stage):
        stats=m.sample(stage=="gc")
        print(json.dumps(dict(stage=stage,seconds=round(time.monotonic()-start,2),trips=count,**stats)),flush=True)
        assert not m.failed and not errors,(m.failed,errors)
    record("gc")
    while time.monotonic()-start<3600 or count<100:
        unit=course.UNITS[count%17]
        p.goto(course.BASE+"/"+unit)
        course.phase(p,"predict")
        p.locator("[data-predict]").fill(str(count))
        p.wait_for_function("([k,n])=>JSON.parse(localStorage.getItem(k))?.prediction===n",
                            arg=[course.PREFIX+unit,str(count)])
        p.locator("[data-scene]").click()
        scene=p.locator("dialog.scene")
        scene.wait_for()
        p.keyboard.press("ArrowRight")
        p.keyboard.press("r")
        scene.locator("aside").wait_for()
        p.wait_for_timeout(2000)
        p.keyboard.press("Escape")
        scene.wait_for(state="detached")
        if count%10==0:
            # The Controller polls every 10s. Synchronise the deliberate reload
            # with completion, so navigation does not abort an in-flight poll.
            p.wait_for_event("requestfinished", predicate=lambda r:r.url==server[0]+"api/overview",
                             timeout=16000)
            p.reload()
            course.phase(p,"predict")
            assert p.locator("[data-predict]").input_value()==str(count)
        p.goto(course.BASE)
        p.locator("[data-rank]").wait_for()
        count+=1
        record(unit)
        p.wait_for_timeout(max(0,(start+count*30-time.monotonic())*1000))
    record("end")
    p.wait_for_timeout(30000)
    record("gc")
    assert count>=100


def progress_check(p):
    # Selective removal must preserve every other slot, including unreadable data.
    p.goto(course.BASE+"/T01")
    course.phase(p,"predict")
    p.locator("[data-predict]").fill("2")
    course.saved(p,"T01","predict")
    p.evaluate("prefix=>localStorage.setItem(prefix+'T02','{')",course.PREFIX)
    p.goto(course.BASE)
    p.locator(".m-course summary").click()
    p.locator("[data-erase-range]").select_option("T01")
    p.once("dialog",lambda d:d.accept())
    p.locator("[data-erase]").click()
    p.wait_for_function("k=>!localStorage.getItem(k)",arg=course.PREFIX+"T01")
    assert p.evaluate("k=>localStorage.getItem(k)",course.PREFIX+"T02")=="{"
    p.reload()
    p.locator("[data-rank]").wait_for()
    p.locator("[data-mode]").click()
    p.goto(course.BASE+"/T01")
    course.phase(p,"predict")
    p.locator("[data-predict]").fill("789")
    p.locator("[data-mode]").click()
    p.locator("[data-mode]").click()
    assert not p.locator("[data-predict]").input_value()
    assert "learner" not in p.locator("body").inner_text()
    p.locator("[data-mode]").click()
    # A failed mode write used to bring the account bar back on the next
    # route, despite the unit still saying that the demo was active.
    p.evaluate("""() => {
        const set=Storage.prototype.setItem;
        Storage.prototype.setItem=function(k,v){
            if(k==='dboc.basics.demo') throw new DOMException('full','QuotaExceededError');
            return set.call(this,k,v);
        }
    }""")
    p.locator("[data-mode]").click()
    assert "시연 전환 보류" in p.locator("[data-mode]").inner_text()
    print("selective erase & fresh demo OK",flush=True)


def host_check(p,server):
    # Synthetic collector records in the temporary Controller only. No monitor
    # secret or SSH credential, so neither collector can target these hosts.
    import sqlite3
    from contextlib import closing
    home,proc,_,_=server
    with closing(sqlite3.connect(proc.data/"state/dboc.sqlite3")) as db:
        def write(i,wait):
            ts=time.time()
            obs={"server_id":i,"gtid_domain_id":0,"row_lock_waits":wait,"read_only":"ON",
                 "sql_ok":True,"role":"replica"}
            db.execute("UPDATE services SET observed_at=?,observed_json=? WHERE id=?",(ts,json.dumps(obs),i))
            db.execute("REPLACE INTO observations VALUES (?,'mariadb',?,'fixture',?,NULL)",(i,json.dumps(obs),ts))
            db.commit()
        for i in (1,2):
            db.execute("INSERT INTO hosts(id,name,address,ssh_user,hostkey_fingerprint,created_at) VALUES (?,?,?,?,?,?)",
                       (i,"class-"+str(i),"192.0.2."+str(i),"fixture","fixture"+str(i),time.time()))
            db.execute("INSERT INTO services(id,host_id,kind,port,server_id,gtid_domain_id,mode,created_at)"
                       " VALUES (?,?,'mariadb',3306,?,0,'observe',?)",(i,i,i,time.time()))
            write(i,0)
        p.goto(home+"#/hosts/1")
        p.locator("[data-observe] summary").click()
        p.wait_for_function("!!document.querySelector('[data-observe]')?.onclick")
        def cmd(name):
            p.locator(f'[data-compare="{name}"]').click()
        cmd("pin")
        p.get_by_text("지금 관측한 기록",exact=False).first.wait_for()
        cmd("again")
        p.locator("[data-observe] output").get_by_text("비교 보류",exact=False).wait_for()
        write(1,7)
        cmd("again")
        p.get_by_text("변경 · 7",exact=True).wait_for()
        held=[]
        p.route("**/api/hosts/1",lambda route:held.append(route))
        cmd("again")
        for _ in range(100):
            if held:
                break
            p.wait_for_timeout(30)
        assert held
        p.goto(home+"#/hosts/2")
        p.get_by_text("class-2",exact=True).first.wait_for()
        held[0].continue_()
        p.wait_for_load_state("networkidle")
        assert not p.locator("[data-observe] output").inner_text()
        assert "class-2" in p.locator("#view h1").inner_text()
        p.unroute("**/api/hosts/1")
    print("Controller with synthetic observations and delayed reply OK",flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["bench","full","soak","scenes","host"])
    parser.add_argument("out", type=Path)
    parser.add_argument("--codes", type=Path, nargs="+", default=[ROOT])
    parser.add_argument("--rounds", type=int, default=20)
    parser.add_argument("--record",type=Path,default=course.STATIC/"basics/order.json")
    args = parser.parse_args()
    args.out.mkdir(exist_ok=False)
    errors = []
    with ExitStack() as stack:
        pw = stack.enter_context(sync_playwright())
        servers=[fresh(stack,code) for code in args.codes]
        pins=",".join(s[1].pin for s in servers)
        browser = pw.chromium.launch(args=["--ignore-certificate-errors-spki-list="+pins])
        stack.callback(browser.close)
        if args.command == "bench":
            pages = []
            for i,code in enumerate(args.codes):
                server = servers[i]
                ctx = session(browser,server,errors)
                p=ctx.new_page()
                pages.append((server,p,Meter(p,server)))
            for n in range(args.rounds+1):
                for i in (range(len(pages)) if n%2 else reversed(range(len(pages)))):
                    server,p,meter = pages[i]
                    course.BASE = server[0]+"#/basics"
                    p.bring_to_front()
                    result = timing(p,n==0)
                    if n in (0,args.rounds):
                        result.update(meter.sample(True))
                        p.wait_for_timeout(2000)
                        result["idle"]=meter.sample()
                    assert not meter.failed,meter.failed
                    print(json.dumps(dict(round=n,code=i,**result)),flush=True)
        else:
            server = servers[0]
            ctx = session(browser,server,errors)
            p = ctx.new_page()
            if args.command=="host":
                host_check(p,server)
            elif args.command == "scenes":
                scenes(p,args.out,args.record)
                progress_check(p)
            elif args.command == "full":
                course.full(p)
            else:
                soak(p,server,args,errors)
        assert not errors, errors


if __name__ == "__main__":
    main()
