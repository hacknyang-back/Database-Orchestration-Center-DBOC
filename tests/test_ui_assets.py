"""L0 checks for the shared design files (HSF), the four designs and the run/install scripts (no network, no DB nodes, nothing started)."""
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "dboc" / "static"
HN = STATIC / "hn"
OFFICIAL_CARD_SHA256 = "e9a668d3a5104d7d031f969e379e4f9b2d9908a046cccd787c2098f40b8a394b"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_shared_foundation_files_are_the_released_ones():
    """hn/ is a copy of HackNyang Shared Foundation 1.3.0. The lock file is the package's own; the digests of the three files every page
    loads are written here as well, so that a file and the lock changed together still show."""
    lock = json.loads((HN / "hn-foundation.lock.json").read_text())
    assert lock["version"] == "1.3.0" == (HN / "dist/VERSION").read_text().strip()
    assert lock["commit"] == "750bc0de5e115c7e5000efde52b4ac99fc3c22e4"
    for name, digest in lock["files"].items():
        assert sha(HN / name) == digest, f"shared file changed: {name} (take a new release of the foundation, not an edit)"
    on_disk = {str(p.relative_to(HN)) for p in HN.rglob("*") if p.is_file()}
    assert on_disk == set(lock["files"]) | {"hn-foundation.lock.json", "PROVENANCE.md"}
    for name, start in (("dist/hn-boot.js", "4fd1afdf04ceb9e4"), ("dist/hn-foundation.js", "721aa0e20e2a3ddb"), ("dist/hn-foundation.css", "895527c1ac0ded73")):
        assert lock["files"][name].startswith(start), name


def test_shared_foundation_licences_and_provenance_present():
    for f in ("LICENSE", "NOTICE", "PROVENANCE.md", "fonts/LICENSE.Pretendard.txt", "fonts/LICENSE.JetBrainsMono.txt"):
        assert (HN / f).stat().st_size > 100, f
    assert "SIL OPEN FONT LICENSE" in (HN / "fonts/LICENSE.Pretendard.txt").read_text().upper()
    notice = (ROOT / "NOTICE").read_text()
    assert "Shared Foundation" in notice and "Pretendard" in notice and "JetBrains Mono" in notice and "Apache" in notice


def test_the_licence_and_what_it_does_not_cover():
    """Apache-2.0 for the code; the name and the cat are not under it (BRAND.md), and every part of somebody else is named in NOTICE."""
    for f in (ROOT / "LICENSE", HN / "LICENSE", ROOT / "memory/LICENSE"):
        assert sha(f) == "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30", f
    notice, brand = (ROOT / "NOTICE").read_text(), (ROOT / "BRAND.md").read_text()
    for path in re.findall(r"\b(?:dboc|memory)/[\w./-]*[\w/]", notice) + re.findall(r"^  - `([^`]+)`", brand, re.M):
        assert (ROOT / path).exists(), path
    assert "Lucide" in notice and "ISC License" in (STATIC / "icons.LICENSE.txt").read_text() and "BRAND.md" in notice
    assert all(p in notice.lower() for p in re.findall(r"^([a-z]+)==", (ROOT / "requirements.txt").read_text().lower(), re.M) if p not in ("pip", "setuptools"))
    m = _release_builder()
    assert {"LICENSE", "NOTICE", "BRAND.md", "CLAUDE.md", "memory/*"} <= set(m.INCLUDE)


def test_the_checksums_leave_out_only_the_log_of_the_gate(monkeypatch):
    """The gate writes the test and review lines into memory/LOG.md last: with it in SHA256SUMS every release would fail its own check, or change after its test."""
    m = _release_builder()
    monkeypatch.setattr(m, "content", lambda p: b"x")
    assert [x.split("  ")[1] for x in m.sums(["README.md", "memory/LOG.md", "memory/gate.sh"]).splitlines()] == ["README.md", "memory/gate.sh"]


def test_dboc_brand_file_only_sets_brand_slots():
    css = re.sub(r"/\*.*?\*/", "", (STATIC / "dboc.brand.css").read_text(), flags=re.S)
    names = set(re.findall(r"(--[a-z0-9-]+)\s*:", css))
    assert names == {"--hn-brand", "--hn-brand-strong", "--hn-brand-soft", "--hn-brand-text", "--hn-brand-ring"}


LOOK = {"data-hn-prefix": "dboc", "data-hn-theme-key": "dboc_theme", "data-hn-design": "classic",
        "data-hn-skins": "/static/hn/dist/skins/{}.css?v=1.3.0 /static/skins/{}.css"}


def test_the_pages_open_in_classic_and_keep_the_saved_brightness():
    """Classic is the design closest to 1.2.x. The brightness stays under the key 1.x used (dboc_theme). The two tags of the console must say
    the same, or the first paint and the page would not agree."""
    for page, tags in (("index.html", 2), ("trust.html", 1)):
        found = re.findall(r"<script[^>]*data-hn-prefix[^>]*>", (STATIC / page).read_text())
        assert len(found) == tags, page
        for tag in found:
            assert {k: v for k, v in re.findall(r'(data-hn-[a-z-]+)="([^"]*)"', tag)} == LOOK, page
    assert 'localStorage.setItem("dboc_theme", t)' in (STATIC / "trust-public.js").read_text()


def test_a_design_is_loaded_only_by_those_who_chose_it():
    """클래식 and 엠버 need no file of their own; 아레나 and 한 화면 are one shared and one DBOC file each, named nowhere in the page itself."""
    assert sorted(p.name for p in (STATIC / "skins").iterdir()) == ["arena.css", "dense.css"]
    for page in ("index.html", "trust.html"):
        assert not re.search(r'<link[^>]*skins', (STATIC / page).read_text()), page
    for name in ("arena", "dense"):
        css = re.sub(r"/\*.*?\*/", "", (STATIC / f"skins/{name}.css").read_text(), flags=re.S)
        assert len(css) < 6000 and f':root[data-skin="{name}"]' in css and "url(" not in css and "@import" not in css
        assert css.count("{") == css.count("}")
        assert not re.search(r"--hn-(ok|warn|err|info)(-[a-z]+)?\s*:", css), "a state means the same in every design"
    assert "data-skin=\"arena\"" not in (STATIC / "app.css").read_text()


def test_the_menu_holds_every_page_and_the_frame_is_the_shared_one():
    js = (STATIC / "app.js").read_text()
    nav = js[js.index("const NAV = ["):js.index("\n];", js.index("const NAV = ["))]
    pages = re.findall(r'\["(\w+)", "[^"]+"\]', nav)
    table = js[js.index("const routes = {"):js.index("\n};", js.index("const routes = {"))]
    routes = set(re.findall(r"(\w+): (?:view\w+|explorer|\(v)", table))
    assert len(pages) == len(set(pages)) and set(pages) == routes - {"hosts"}, "a server's page is reached from 서버"
    icons = js[js.index("const ICON = {"):js.index("\n};", js.index("const ICON = {"))]
    assert all(f"\n  {p}: " in icons for p in pages)
    assert "HN.createShell(" in js and "main: $(\"#page\")" in js
    assert '<main id="page"><div id="view"' in (STATIC / "index.html").read_text(), "the frame needs an element that stays; route() replaces #view"


def test_official_card_unchanged():
    assert sha(STATIC / "brand/dboc-maestro-banner.webp") == OFFICIAL_CARD_SHA256


CSS_ORDER = ["hn/dist/hn-fonts.css", "hn/dist/hn-foundation.css", "/static/dboc.brand.css", "/static/app.css"]


def test_index_load_order_and_csp_rules():
    html = (STATIC / "index.html").read_text()
    pos = [html.index(x) for x in CSS_ORDER]
    assert pos == sorted(pos), "load order: fonts → foundation → brand → product CSS"
    assert html.index("hn/dist/hn-boot.js") < pos[0] < html.index("hn/dist/hn-foundation.js") < html.index("/static/app.js")
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html), "inline <script> is blocked by the CSP"
    for f in ("index.html", "trust.html", "app.js", "explorer.js", "proxy.js", "basics.js", "trust.js", "trust-public.js"):
        assert not re.search(r"""\sstyle\s*=\s*["'`$]""", (STATIC / f).read_text()), f"style= attribute in {f} (CSP style-src 'self')"
    for ref in re.findall(r'(?:href|src)="/static/([^"?]+)"', html):
        assert (STATIC / ref).is_file(), ref


def test_versioned_index_covers_the_design_files(monkeypatch, tmp_path):
    import shutil
    from dboc import app
    html = app._versioned_index()
    for n in ("hn/dist/hn-boot.js", "hn/dist/hn-foundation.js", "hn/dist/hn-foundation.css", "hn/dist/hn-fonts.css", "dboc.brand.css", "app.css", "app.js"):
        assert re.search(rf'"/static/{re.escape(n)}\?v=[0-9a-f]{{12}}"', html), n
    # the files of a chosen design are asked for by the browser itself: their address changes with their content too
    seen = set(re.findall(r'/static/skins/\{\}\.css\?v=([0-9a-f]{12})"', html))
    assert len(seen) == 1 and html.count("/static/skins/{}.css?v=") == 2
    shutil.copytree(STATIC, tmp_path / "static", ignore=shutil.ignore_patterns("fonts"))
    monkeypatch.setattr(app, "STATIC", tmp_path / "static")
    monkeypatch.setattr(app, "_INDEX_CACHE", {})
    with open(tmp_path / "static/skins/dense.css", "a") as f:
        f.write("/* changed */")
    assert not seen & set(re.findall(r'/static/skins/\{\}\.css\?v=([0-9a-f]{12})"', app._versioned_index()))


def test_scripts_parse():
    for s in ("run-dboc.sh", "install-controller.sh"):
        subprocess.run(["bash", "-n", str(ROOT / "scripts" / s)], check=True)


def _run(args, env_extra, tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("DBOC_")}
    env.update({"DBOC_RUN_ENV": str(tmp_path / "run.env"), "HOME": str(tmp_path)}, **env_extra)
    return subprocess.run(["bash", str(ROOT / "scripts/run-dboc.sh"), *args], env=env, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=60)


def test_run_script_requires_controller_ip_and_rejects_loopback(tmp_path):
    r = _run(["check"], {"DBOC_DATA_DIR": str(tmp_path / "d"), "DBOC_PORT": "18999"}, tmp_path)
    assert r.returncode != 0 and "config" in r.stderr
    r = _run(["config", "127.0.0.1"], {}, tmp_path)
    assert r.returncode != 0 and not (tmp_path / "run.env").exists()
    r = _run(["config", "192.0.2.10"], {}, tmp_path)
    assert r.returncode == 0 and (tmp_path / "run.env").read_text().count("DBOC_CONTROLLER_IP=192.0.2.10") == 1
    assert oct((tmp_path / "run.env").stat().st_mode & 0o777) == "0o600"


def test_run_script_refuses_data_without_master_key(tmp_path):
    data = tmp_path / "d"; data.mkdir()
    (data / "dboc.sqlite3").write_bytes(b"")
    r = _run(["check"], {"DBOC_DATA_DIR": str(data), "DBOC_MASTER_KEY": str(tmp_path / "missing.key"),
                         "DBOC_CONTROLLER_IP": "192.0.2.10", "DBOC_PORT": "18999"}, tmp_path)
    assert r.returncode != 0 and "마스터 키" in r.stderr
    assert not (tmp_path / "missing.key").exists()


def test_installer_refuses_checkout_with_dev_data_before_changes():
    src = (ROOT / "scripts/install-controller.sh").read_text()
    guard, apt = src.index("--allow-dev-data) allow_dev=1"), src.index("apt-get update")
    assert src.index('$repo/var/dboc.sqlite3') < apt and src.index('ss -Hltn "sport = :$port"') < apt and guard < apt


def test_script_python_helpers_do_not_import_from_caller_directory():
    """Inline Python run by the shell scripts (the installer as root) must not put the caller's working directory or
    PYTHON* environment on sys.path: -I, or -E -s where the trusted release directory is the working directory."""
    call = re.compile(r'(?:/usr/bin/python3|python3|"\$PY"|"\$release/\.venv/bin/python"|\.venv/bin/python)\s+(-\S*(?:\s+\S+){0,3})')
    for name in ("install-controller.sh", "run-dboc.sh"):
        text = (ROOT / "scripts" / name).read_text()
        found = 0
        for line in text.splitlines():
            if line.lstrip().startswith(("#", "echo", "[[", "die")) or "'python3 -m venv" in line:
                continue
            for m in call.finditer(line):
                flags = m.group(1).split()
                if flags[0] == "-W" and "-m dboc.main" in line:      # the server itself: started after cd into the checkout
                    continue
                found += 1
                assert "-I" in flags or ("-E" in flags and "-s" in flags), f"{name}: {line.strip()}"
        assert found >= 4, name


def test_views_only_touch_their_own_container():
    """route() gives every navigation a fresh #view element. A view that finishes late must not reach the page now on
    screen: a document-wide $("#approve") from one job's view would bind its handler to another job's button."""
    js = (STATIC / "app.js").read_text()
    views = list(re.finditer(r"^(?:async )?function (view\w+)\(v[^)]*\) \{\n(.*?)^\}", js, re.S | re.M))
    assert len(views) >= 14, [m.group(1) for m in views]
    for m in views:
        loose = re.findall(r'\$\$?\("[^"]*"\)', m.group(2))
        assert not loose, f"{m.group(1)}: document-wide lookup {loose[:3]} (pass v as the second argument)"
        assert "document.querySelector" not in m.group(2) and "document.getElementById" not in m.group(2), m.group(1)
    assert "timers.push(setInterval(" not in js, "start view timers with tick(v, fn, ms) so they stop with their container"
    assert "prev.replaceWith(v)" in js
    assert not re.search(r"proxyMod\((?!v, )", js), "every proxyMod call passes its view container first"
    for name in ("proxy.js", "explorer.js", "basics.js"):
        mod = (STATIC / name).read_text()
        assert not re.search(r"document\.(querySelector|querySelectorAll|getElementById)\(", mod), name


def test_cards_are_not_size_contained():
    """`container-type: inline-size` on .tile removed the intrinsic width of the shrink-to-fit access-layer card
    (a.tile.proxytile, display:inline-block) and collapsed it to a 36px sliver. Cards size themselves from their content."""
    css = (STATIC / "app.css").read_text()
    assert not re.search(r"container-type\s*:\s*(inline-)?size", css), "size containment on a card collapses shrink-to-fit boxes"
    assert not re.search(r"@container", css)
    m = re.search(r"\.proxytile\s*\{([^}]*)\}", css)
    assert m and re.search(r"\bwidth\s*:", m.group(1)), ".proxytile needs an explicit width rule"


# ---- Security & Trust: one public record drives the 제품 소개 screen, the pre-login page /trust and docs/SECURITY_AND_TRUST.md ----
def _trust_builder():
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_trust_report", ROOT / "scripts" / "build_trust_report.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_trust_record_valid_and_report_in_sync():
    r = subprocess.run(["python3", "-I", str(ROOT / "scripts" / "build_trust_report.py"), "--check"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr


def test_trust_record_never_claims_unrun_checks():
    import copy
    b = _trust_builder()
    d = b.load()
    assert b.validate(d) == []
    assert [c["area"] for c in d["checks"]] == [a for _, _, a in b.AREAS]
    # every area that claims a result names its date, versioned tools, checked commit and public evidence files
    for c in d["checks"]:
        if c["status"] in b.RAN:
            assert c["date"] and all(t.get("version") for t in c["tools"]) and c["commit"], c["id"]
            assert c["evidence"] and all((ROOT / x["doc"]).is_file() for x in c["evidence"]), c["id"]
    # accepted risk is not a pass: the stage may not read PASS while any area carries it
    if any(c["status"] == "ACCEPTED RISK" for c in d["checks"]):
        assert d["stage"]["status"] != "PASS"
    bad = copy.deepcopy(d)
    bad["checks"][0].pop("date")
    assert any("needs the date" in e for e in b.validate(bad))
    bad = copy.deepcopy(d)
    bad["checks"][2] = dict(bad["checks"][2], status="NOT TESTED")
    assert any("must not carry a check date" in e for e in b.validate(bad))
    bad = copy.deepcopy(d)
    bad["checks"][3]["evidence"] = [{"doc": "docs/PHASE1_REPORT.md"}]          # private development report
    assert any("not in the public release" in e or "does not exist" in e for e in b.validate(bad))
    bad = copy.deepcopy(d)
    bad["product_checks"][0]["evidence"] = []
    assert any("public evidence" in e for e in b.validate(bad))
    bad = copy.deepcopy(d)
    bad["checks"][1]["status"] = "OK"
    assert any("unknown status" in e for e in b.validate(bad))
    bad = copy.deepcopy(d)
    bad["findings"][0]["fixed_in"] = ""
    assert any("commit of the fix" in e for e in b.validate(bad))


def test_trust_record_has_nothing_internal():
    raw = (STATIC / "trust" / "security-trust.json").read_text()
    b = _trust_builder()
    for rx, what in b.FORBIDDEN:
        assert not re.search(rx, raw), what
    for x in ("guru", "dboc-db0", "ui-verify", "scratchpad", "/tmp/"):
        assert x not in raw, x


def test_trust_public_page_is_static_and_csp_safe():
    html = (STATIC / "trust.html").read_text()
    pos = [html.index(x) for x in CSS_ORDER]
    assert pos == sorted(pos)
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html)
    for ref in re.findall(r'(?:href|src)="/static/([^"?]+)"', html):
        assert (STATIC / ref).is_file(), ref
    pub = (STATIC / "trust-public.js").read_text() + (STATIC / "trust.js").read_text()
    assert "/api/" not in pub, "the public summary must not call the API"
    assert 'credentials: "omit"' in (STATIC / "trust.js").read_text()
    assert "document.querySelector" not in (STATIC / "trust.js").read_text(), "trust.js works inside the root it is given"
    from dboc.app import _versioned_index
    served = _versioned_index("trust.html")
    assert re.search(r'"/static/trust-public\.js\?v=[0-9a-f]{12}"', served)
    assert "/trust" in (ROOT / "dboc" / "app.py").read_text()


def test_roadmap_page_removed_and_moved_to_the_documents():
    js, html = (STATIC / "app.js").read_text(), (STATIC / "index.html").read_text()
    assert "viewRoadmap" not in js and "#/roadmap" not in html and "향후 기능" not in js + html
    assert 'location.replace("#/about")' in js, "old #/roadmap links land on 제품 소개"
    readme = (ROOT / "README.md").read_text()
    road = (ROOT / "docs/ROADMAP.md").read_text()
    assert road.index("## 완료") < road.index("## 계획 (미구현)") < road.index("## 보류")
    assert "Architecture Explorer 애니메이션 전수 감수" in road                    # deferred, not claimed as verified
    for doc in ("docs/SECURITY_AND_TRUST.md", "docs/ROADMAP.md", "docs/DEVLOG.md", "docs/LESSONS.md", "CHANGELOG.md"):
        assert f"]({doc})" in readme and (ROOT / doc).exists(), doc


def test_installers_replace_the_seeded_pip_before_installing_requirements():
    """python3 -m venv on Ubuntu 22.04 seeds pip 22.0.2 (published advisories in archive and index handling). Both
    scripts must install the pinned pip on its own before `pip install -r requirements.txt`, and the pin must exist."""
    req = (ROOT / "requirements.txt").read_text()
    assert re.search(r"^pip==\d+(\.\d+)+$", req, re.M) and re.search(r"^setuptools==\d+(\.\d+)+$", req, re.M)
    for name in ("install-controller.sh", "run-dboc.sh"):
        text = (ROOT / "scripts" / name).read_text()
        venv = text.index("-m venv")
        pin = text.index("grep -m1 -E '^pip==[0-9.]+$'")
        first, rest = text.index('install "$', venv), text.index("install -r", venv)
        assert pin < first < rest, name


def _release_builder():
    import importlib.util
    spec = importlib.util.spec_from_file_location("make_release", ROOT / "scripts" / "make_release.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_release_leak_patterns_catch_prefixed_json_and_env_secrets_but_not_code():
    m = _release_builder()

    def labels(text: bytes) -> set:
        return {label for rx, label in m.LEAKS if re.search(rx, text)}
    for leak in (b'{"db_password": "Hunter2-long"}', b"API_KEY='abcd1234efgh'", b"DB_PASSWORD=hunter2hunter2\n",
                 b"export GITHUB_TOKEN=ghp_abcdefghijkl\n", b'admin_secret = "s3cr3t-value"',
                 b'{"password": "ab{cd}ef-1234"}', b"token = r'x{y}z-12345'", b'api_key = f"static-key-1234"'):
        assert "credential assignment" in labels(leak), leak
    assert "private key header" in labels(b"-----BEGIN OPENSSH PRIVATE KEY-----\n")
    for code in (b"password=password,", b'token = f"traffic-{ctx.job_id}"', b"secrets: SecretStore,",
                 b"token = secrets.token_urlsafe(32)\n", b"password: str = Field(max_length=256)"):
        assert "credential assignment" not in labels(code), code


def test_a_release_names_a_promised_file_that_is_missing(monkeypatch):
    m = _release_builder()
    everything = m.git("ls-files") + "\nCHANGELOG.md\ndocs/TO_VERIFY.md"
    monkeypatch.setattr(m, "git", lambda *a: everything)
    assert "CHANGELOG.md" in m.release_files()
    monkeypatch.setattr(m, "git", lambda *a: "\n".join(p for p in everything.splitlines() if p != "CHANGELOG.md"))
    with pytest.raises(SystemExit, match="CHANGELOG.md"):
        m.release_files()


def test_release_build_refuses_to_remove_paths_outside_the_checkout(tmp_path, monkeypatch):
    m = _release_builder()
    target = tmp_path / "pub"
    (target / ".git").mkdir(parents=True)
    outside = tmp_path / "victim.txt"
    outside.write_text("keep")
    (target / "link").symlink_to(tmp_path, target_is_directory=True)
    monkeypatch.setattr(m, "git", lambda *a: "")
    monkeypatch.setattr(m, "release_files", lambda: [])
    monkeypatch.setattr(m, "leaks", lambda files: [])

    class Done:
        stdout = b"link/victim.txt\0"
    monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: Done())
    with pytest.raises(SystemExit, match="symlink"):
        m.build(target)
    assert outside.read_text() == "keep"


def test_release_build_never_writes_through_a_symlinked_folder(tmp_path, monkeypatch):
    m = _release_builder()
    target = tmp_path / "pub"
    (target / ".git").mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (target / "docs").symlink_to(elsewhere, target_is_directory=True)     # committed symlink in a cloned checkout
    monkeypatch.setattr(m, "git", lambda *a: "")
    monkeypatch.setattr(m, "release_files", lambda: ["docs/INSTALL.md"])
    monkeypatch.setattr(m, "leaks", lambda files: [])
    monkeypatch.setattr(m, "content", lambda p: b"x")

    class Listed:
        stdout = b""
    monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: Listed())
    with pytest.raises(SystemExit, match="symlink"):
        m.build(target)
    assert not any(elsewhere.iterdir())
    (target / "docs").unlink()
    (target / "SHA256SUMS").symlink_to(tmp_path / "victim")                # the checksum file is guarded too
    monkeypatch.setattr(m, "release_files", lambda: [])
    with pytest.raises(SystemExit, match="symlink"):
        m.build(target)
    assert not (tmp_path / "victim").exists()


def test_unregister_ui_shows_the_impact_and_needs_the_typed_name():
    """Server, cluster and access layer share one panel: impact from the API, name typed in a form (no prompt()/confirm()),
    nothing sent until the exact name matches, all text escaped, rendered inside the calling view."""
    js, px = (STATIC / "app.js").read_text(), (STATIC / "proxy.js").read_text()
    body = js[js.index("async function openUnregister"):js.index("\n}\n", js.index("async function openUnregister"))]
    assert "forget-impact" in body and "/forget" in body and 'method: "POST"' in body
    assert "prompt(" not in body and "confirm(" not in body and "style=" not in body
    assert "input.value !== imp.name" in body and "blocked" in body and "disabled" in body
    assert "관리 모드가 자동으로 복원" not in body, "that wording comes from the server impact (limits), not hard-coded twice"
    interpolations = re.findall(r"\$\{([^}]+)\}", body)
    for x in interpolations:                                      # every value interpolated into HTML goes through esc()
        assert x.strip().startswith(("esc(", "unregList(", "blocked ?", "imp.blockers.map", "imp.remote.map", "imp.limits.map",
                                     "r.count", "x ", "b ", "kind", "id", "lbl")), x     # kind/id build the API path; lbl is a constant label used in a toast (textContent)
    assert 'method: "DELETE"' not in js, "the old unconfirmed DELETE /api/hosts/{id} is gone"
    assert "prompt(" not in js[js.index("data-forget"):js.index("data-forget") + 600]
    assert 'openUnregister(v, $("#unreg-slot", v), "hosts"' in js
    assert '"clusters", b.dataset.forget' in js
    assert "unregister: (slot, kind, id, done) => openUnregister(v," in js
    assert 'H.unregister(v.querySelector("#unreg-slot"), "proxies"' in px
    for fn in ("openUnregister",):
        assert "document.querySelector" not in body and "document.getElementById" not in body


def test_the_cluster_screen_shows_the_next_action_of_a_replication_alert():
    js = (STATIC / "app.js").read_text()
    panel = js[js.index("function replPanel("):js.index("function replPanel(") + 6000]
    line = next(l for l in panel.splitlines() if "alerts.map(" in l)
    assert "a.action" in line


def test_a_backup_verified_without_checksums_is_not_shown_as_verified():
    js = (STATIC / "app.js").read_text()
    assert 'loaded: ["warn", "적재만 확인"]' in js and '!vd.checksum_compared ? "loaded" : b.verify_status' in js


def test_a_stopped_job_shows_its_next_action_and_does_not_promise_to_skip_steps():
    js = (STATIC / "app.js").read_text()
    box = js[js.index("실패 또는 중단 원인"):][:900]
    assert "j.result.attention" in box and "attention.why" in box and "attention.action" in box
    assert "완료된 단계는 건너뜁니다" not in js, "a retry makes a new plan from the state as it is now"


def test_advice_is_shown_one_case_per_line():
    """Read during an outage: a wall of text hides the line that says what must not be started."""
    js = (STATIC / "app.js").read_text()
    assert 'const escLines = (v) => esc(v).replace(/\\n/g, "<br>");' in js
    for shown in ("a.action", "j.result.attention.action", "w", "r"):
        assert f"escLines({shown})" in js, shown
    assert "esc(a.action)" not in js and "esc(j.result.attention.action)" not in js


def test_no_text_sends_the_first_replica_to_a_button_that_is_not_there():
    """The cluster screen offers 'Replica 추가' only once the cluster replicates; until then the API is the only way."""
    app = (ROOT / "dboc/static/app.js").read_text()
    for path, old in (("dboc/static/app.js", "Replica를 추가하려면 복제 클러스터로 구축해야 합니다"),
                      ("dboc/static/app.js", "화면의 'Replica 추가'로 만듭니다"),
                      ("dboc/static/explorer.js", "클러스터 화면에서 'Replica 추가' (GTID"),
                      ("dboc/static/arch-data.js", "클러스터 화면에서 Replica 추가(GTID"),
                      ("README.md", "**클러스터 → Replica 추가**를 두 번"),
                      ("docs/QUICKSTART.md", "**클러스터 → Replica 추가**에서 `db-02`")):
        assert old not in (ROOT / path).read_text(), f"{path}: {old}"
    for path in ("dboc/static/app.js", "README.md", "docs/QUICKSTART.md"):
        assert "아직 화면에서 추가할 수 없" in (ROOT / path).read_text(), path
    assert "/api/clusters/${c.id}/replicas" in app and "/api/clusters/{env['CLUSTER']}/replicas" in (ROOT / "docs/QUICKSTART.md").read_text()


def test_a_release_carries_every_file_of_the_screen():
    """A new folder was easy to forget: the design would be missing only for those who installed the release."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("make_release", ROOT / "scripts/make_release.py")
    rel = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rel)
    missing = [p for p in (f.relative_to(ROOT).as_posix() for f in STATIC.rglob("*") if f.is_file()) if not rel.match(p, rel.INCLUDE)]
    assert not missing


def _body(js: str, name: str) -> str:
    start = js.index(f"function {name}(")
    return js[start:js.index("\n}", start)]


def test_every_way_to_another_page_closes_the_phone_menu():
    """The page behind an open drawer is inert: after sign-out and sign-in it was still covered."""
    js = (STATIC / "app.js").read_text()
    assert "SHELL.setImmersive(false)" in js
    for name in ("route", "showLogin"):
        assert "closeFrame();" in _body(js, name), name


def test_trouble_with_a_server_is_said_where_a_phone_and_a_screen_reader_find_it():
    js = (STATIC / "app.js").read_text()
    assert "fleetTarget(trouble || " in js, "the name of the chip is all that a phone shows"
    assert '<span class="hn-sr">서버 ${total}대, ${trouble || calm}</span>' in js and 'pulseBar.setAttribute("aria-live", "polite")' in js


def test_the_path_is_completed_after_the_frame_has_drawn_it():
    js = (STATIC / "app.js").read_text()
    assert js.count('addEventListener("hn:design", paintPlace)') == 1
    assert js.index("HN.createShell(") < js.index('addEventListener("hn:design", paintPlace)') < js.index("async function logout")


def test_a_missing_frame_file_is_told_on_the_page():
    js = _body((STATIC / "app.js").read_text(), "showShell")
    assert js.index("if (!window.HN)") < js.index("HN.setLabels") and "화면의 틀을 받지 못했습니다" in js
