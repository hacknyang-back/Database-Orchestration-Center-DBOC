#!/usr/bin/env python3
"""Build the public release tree from the development repository (standard library only).

    python3 -I scripts/make_release.py digest              # product digest of HEAD (what security-trust.json pins)
    python3 -I scripts/make_release.py build <public-checkout>  # replace the checkout's files with HEAD's allowlisted files

The public repository holds a curated copy: runtime source, static UI, installer, public docs, anonymised tests and
screenshots. Development records (phase reports, design notes, browser automation that targets the lab, local data)
stay private. Files are taken from the committed HEAD (`git show HEAD:<path>`), never from the working tree, so the
release is exactly a commit. Before anything is written the copy is checked for leaks (lab addresses, home paths,
private keys, credential assignments, database files); one hit stops the build.

Product digest: SHA-256 over the sorted "sha256  path" lines of the product files (code, static UI except the trust
record, scripts, deploy unit, requirements, VERSION). Docs, screenshots and the trust record are not part of it, so the
record can name the digest of the code it describes without describing itself."""
import hashlib
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INCLUDE = [
    ".gitignore", "README.md", "CHANGELOG.md", "VERSION", "LICENSE", "NOTICE", "BRAND.md", "requirements.txt", "deploy/dboc.service",
    "dboc/*.py", "dboc/mariadb/*.py", "dboc/proxysql/*.py", "dboc/assets/*.gpg",
    "dboc/static/*", "dboc/static/brand/*", "dboc/static/hn/**", "dboc/static/skins/*", "dboc/static/trust/**", "dboc/static/basics/**",
    "docs/INSTALL.md", "docs/QUICKSTART.md", "docs/GALLERY.md", "docs/RELEASE.md", "docs/SECURITY_AND_TRUST.md",
    "docs/VERIFICATION.md", "docs/TO_VERIFY.md", "docs/LESSONS.md", "docs/ROADMAP.md", "docs/DEVLOG.md", "docs/evidence/*/*",
    # 1.0.1 real-node captures (addresses masked) and 1.1 captures from an isolated synthetic-data Controller. The
    # development captures in docs/screenshots/hads show lab addresses and stay private.
    "docs/screenshots/*.webp", "docs/screenshots/v1.1/*.webp", "docs/screenshots/v1.3/*.webp",
    "scripts/install-controller.sh", "scripts/run-dboc.sh", "scripts/controller_backup.py", "scripts/build_trust_report.py",
    "scripts/make_release.py", "scripts/brand_crop.py", "docs/brand/*",
    "scripts/bench.py", "scripts/real_nodes.py", "scripts/basics_sql.py", "scripts/basics_examples.py", "scripts/order_lab.py", "docs/RULES.md", "docs/DB_BASICS.md",
    "tests/*.py", "tests/*.mjs", "tests/basics_facts.json", "tests/stories/*.json",
    "CLAUDE.md", "memory/*",        # the memory set of the HackNyang Dev Kit; memory/private/ is not in Git
]
UNSUMMED = ("memory/LOG.md",)       # the publishing gate writes the test and review lines after everything else is final
PRODUCT = ["VERSION", "requirements.txt", "deploy/*", "dboc/**", "scripts/*"]
NOT_PRODUCT = ["dboc/static/trust/**"]
_KEY = rb"[\w.-]*(?:password|passwd|secret|token|api[_-]?key|private[_-]?key)[\w.-]*"
# private addresses, but for the ones that examples and the thrown-away servers of scripts/ use: 10.0.0.x, 10.77.0.x
_PRIVATE = rb"(?<![\d.])(?!10\.(?:0|77)\.0\.)(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?![\d.]*\d)"
LEAKS = [(_PRIVATE, "lab IPv4 address"), (rb"/home/[a-z_][\w-]*/", "home directory path"),
         (rb"-----BEGIN [A-Z ]*PRIVATE KEY-----\s*\n[A-Za-z0-9+/=]{40}", "private key"), (rb"SQLite format 3\x00", "SQLite database"),
         (rb"-----BEGIN [A-Z ]*PRIVATE KEY-----", "private key header"),
         # quoted literal after a key that names a secret, prefixes and JSON keys included (db_password, "api-key": ...);
         # f-strings with placeholders and expressions do not match (the closing quote must follow the value)
         # plain / b / r literals keep every character (braces included); only f-strings may hold {placeholders}
         (rb"(?i)['\"]?" + _KEY + rb"['\"]?\s*[=:]\s*(?:[br]{0,2}['\"][^'\"\s]{8,}['\"]|(?:f[r]?|rf)['\"][^'\"\s{}]{8,}['\"])",
          "credential assignment"),
         # unquoted env / ini assignment on its own line (DB_PASSWORD=..., export API_TOKEN=...)
         (rb"(?im)^\s*(?:export\s+)?" + _KEY + rb"\s*=\s*[^\s'\"$(){}\[\],;]{8,}\s*$", "credential assignment"),
         (rb"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[A-Z0-9]{16}|xox[abpr]-[A-Za-z0-9-]{10,})", "access token"),
         (rb"[A-Za-z0-9._%+-]+@(?!example\.(?:com|org|net)\b|anthropic\.com\b|proxysql\.com\b|mariadb\.org\b)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[a-z]{2,}\b", "personal e-mail address")]
LEAK_ALLOW = {  # reviewed matches that are not leaks: (path pattern, regex label)
    ("tests/*", "credential assignment"), ("tests/*", "private key header"),  # synthetic test values (key bodies still checked)
    ("scripts/make_release.py", "lab IPv4 address"), ("scripts/make_release.py", "home directory path"),
    ("scripts/make_release.py", "private key"), ("scripts/make_release.py", "SQLite database"),
    ("scripts/make_release.py", "personal e-mail address"), ("scripts/build_trust_report.py", "private key"),
    ("scripts/build_trust_report.py", "home directory path"),
    ("scripts/make_release.py", "private key header"), ("scripts/build_trust_report.py", "private key header"),
    ("dboc/static/app.js", "private key header"),    # placeholder text of the key import field (no key body)
    ("scripts/bench.py", "credential assignment"), ("scripts/real_nodes.py", "credential assignment"),    # synthetic passwords of servers that are thrown away
    ("dboc/assets/*.gpg", "personal e-mail address"),    # user IDs in the public signing keys of MariaDB
}


def git(*args, binary=False):
    r = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, check=True)
    return r.stdout if binary else r.stdout.decode()


def glob_rx(pattern):
    """Path glob: `*` stays inside one folder, `**` crosses folders."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + r"\Z")


def match(path, patterns):
    return any(glob_rx(p).match(path) for p in patterns)


def release_files():
    files = [p for p in git("ls-files").splitlines() if match(p, INCLUDE) and "__pycache__" not in p]
    if gone := [p for p in INCLUDE if "*" not in p and p not in files]:
        sys.exit("not committed: " + ", ".join(gone))
    return sorted(files)


def content(path):
    return git("show", f"HEAD:{path}", binary=True)


def sha(b):
    return hashlib.sha256(b).hexdigest()


def sums(files):
    return "".join(f"{sha(content(p))}  {p}\n" for p in files if p not in UNSUMMED)


def product_digest(files=None):
    files = files or release_files()
    lines = [f"{sha(content(p))}  {p}\n" for p in files if match(p, PRODUCT) and not match(p, NOT_PRODUCT)]
    return sha("".join(lines).encode()), len(lines)


def leaks(files):
    hits = []
    for p in files:
        b = content(p)
        for rx, label in LEAKS:
            if re.search(rx, b) and not any(match(p, [a]) and label == l for a, l in LEAK_ALLOW):
                hits.append(f"{p}: {label}")
    return hits


def _inside(target: Path, p: str, what: str, link_ok: bool = False) -> Path:
    """target/p, refused unless p is a plain relative path and no existing folder on the way is a symlink (a cloned
    checkout can hold committed symlinks; writing or removing through one would leave the tree). The file itself may be
    a symlink only when link_ok (removing a stale tracked link removes the link, never its target)."""
    rel = Path(p)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        sys.exit(f"refusing to {what} {p!r}: not a plain relative path")
    cur = target
    for i, part in enumerate(rel.parts):
        cur = cur / part
        if cur.is_symlink() and not (link_ok and i == len(rel.parts) - 1):
            sys.exit(f"refusing to {what} {p!r}: {cur.relative_to(target)} is a symlink")
    if not cur.parent.resolve().is_relative_to(target.resolve()):
        sys.exit(f"refusing to {what} {p!r}: outside {target.resolve()}")
    return cur


def build(target: Path):
    if not (target / ".git").is_dir():
        sys.exit(f"{target} is not a git checkout")
    if git("status", "--porcelain", "--untracked-files=no").strip():
        sys.exit("development tree has uncommitted changes to tracked files: commit first (the release is HEAD)")
    files = release_files()
    hits = leaks(files)
    if hits:
        sys.exit("leak check failed:\n  " + "\n  ".join(hits))
    old = subprocess.run(["git", "-C", str(target), "ls-files", "-z"], capture_output=True, check=True).stdout.split(b"\0")
    keep = set(files)
    for raw in old:
        p = raw.decode("utf-8", "surrogateescape")
        if not p or p in keep or p == "SHA256SUMS":
            continue
        _inside(target, p, "remove", link_ok=True).unlink(missing_ok=True)
    for p in files:
        b = content(p)
        dst = _inside(target, p, "write")              # checked before mkdir: no folder is created through a symlink
        dst.parent.mkdir(parents=True, exist_ok=True)
        _inside(target, p, "write").write_bytes(b)
        if p.endswith(".sh"):
            dst.chmod(0o755)
    _inside(target, "SHA256SUMS", "write").write_text(sums(files))
    for d in sorted({x.parent for x in target.rglob("*") if x.is_file()} | set(target.rglob("*")), key=lambda x: -len(x.parts)):
        if d.is_dir() and d.name != ".git" and ".git" not in d.parts and not any(d.iterdir()):
            d.rmdir()
    digest, n = product_digest(files)
    print(f"release tree: {len(files)} files from {git('rev-parse', 'HEAD').strip()[:12]}; product digest {digest} ({n} files)")


if __name__ == "__main__":
    if sys.argv[1:2] == ["digest"]:
        d, n = product_digest()
        print(f"{d} {n}")
    elif sys.argv[1:2] == ["build"] and len(sys.argv) == 3:
        build(Path(sys.argv[2]).resolve())
    elif sys.argv[1:2] == ["check"]:
        files = release_files()
        hits = leaks(files)
        print(f"{len(files)} release files, leak hits: {len(hits)}", *hits, sep="\n  ")
        sys.exit(1 if hits else 0)
    else:
        sys.exit(__doc__)
