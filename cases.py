"""Real ``pipenv uninstall`` commands on a local index; one line per case."""
import hashlib, json, os, re, shutil, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from tests.integration.package_fixtures import add_to_index  # noqa: E402


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


FORMAT = '[pipenv]\nlock_format = "{}"\n\n'
BODY = """[packages]
aleaf = "*"
bleaf = "*"
cleaf = "*"

[dev-packages]
dleaf = "*"

[docs]
eleaf = "*"
"""
FOREIGN = 'lock-version = "1.0"\ncreated-by = "other"\n\n[[packages]]\nname = "bleaf"\nversion = "1.0"\n'


def names(proj):
    """What each lock file holds, by group."""
    out = []
    lock = proj / "Pipfile.lock"
    if lock.exists():
        try:
            data = json.loads(lock.read_text())
            out.append("Pipfile.lock[" + ";".join(f"{k}:{','.join(sorted(v))}" for k, v in sorted(data.items()) if k != "_meta") + "]")
        except ValueError:
            out.append("Pipfile.lock[broken]")
    for path in sorted(proj.glob("pylock*.toml")):
        found = re.findall(r'^name = "([a-z]+)"', path.read_text(), re.M)
        out.append(f"{path.name}[{','.join(sorted(found))}{' broken' if 'not a lock' in path.read_text() else ''}]")
    return " ".join(out) or "none"


def case(name, commands, *, fmt="pipfile", before=None, body=BODY, setup=("install", "--dev"), final=("install", "--deploy")):
    work = Path(tempfile.mkdtemp(prefix="case-"))
    index, proj = work / "simple", work / "proj"
    proj.mkdir()
    for leaf in ("aleaf", "bleaf", "cleaf", "dleaf", "eleaf", "gleaf", "cdep"):
        add_to_index(index, leaf, "1.0", requires=(["cdep"] if leaf == "cleaf" else ()))
    for page in index.glob("*/index.html"):
        links = "".join(f'<a href="{w.name}#sha256={hashlib.sha256(w.read_bytes()).hexdigest()}">{w.name}</a>' for w in page.parent.glob("*.whl"))
        page.write_text(f"<html><body>{links}</body></html>")
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(index)))
    Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    environ = {**os.environ, "PIPENV_VENV_IN_PROJECT": "1", "PIPENV_NOSPIN": "1", "CI": "1",
               "PIPENV_IGNORE_VIRTUALENVS": "1", "PIPENV_CACHE_DIR": str(work / "cache"),
               "PIP_CACHE_DIR": str(work / "pipcache"), "NO_COLOR": "1", "COLUMNS": "200"}
    environ.pop("VIRTUAL_ENV", None)

    def run(args):
        return subprocess.run([sys.executable, "-m", "pipenv", *args], cwd=proj, text=True,
                              capture_output=True, env=environ, timeout=400)

    pipfile = proj / "Pipfile"
    pipfile.write_text(f'[[source]]\nurl = "{url}"\nverify_ssl = false\nname = "local"\n\n' + FORMAT.format(fmt) + body)
    done = run(setup)
    if done.returncode:
        return f"{name}\tSETUP FAILED {done.stderr[-300:]!r}"
    if before:
        before(proj, url)
    first = pipfile.read_bytes() if pipfile.exists() else None
    codes, said = [], ""
    for command in commands:
        res = run(command)
        codes.append(str(res.returncode))
        said += res.stdout + res.stderr
    out = ["exit=" + ",".join(codes)]
    out.append("Pipfile=" + ("none" if not pipfile.exists() else "same" if pipfile.read_bytes() == first else "changed"))
    out.append(names(proj))
    out.append("says=" + ",".join(w for w in ("Traceback", "out of date", "Error loading pylock", "Cannot read the lockfile", "Restoring", "ResolutionFailure") if w in said))
    out.append(f"verify={run(['verify']).returncode}")
    shutil.rmtree(proj / ".venv", ignore_errors=True)  # a fresh environment
    res = run(final)
    site = next((proj / ".venv").glob("lib/python*/site-packages"), None)
    got = sorted(p.stem for p in site.glob("*.py") if "leaf" in p.stem or p.stem == "cdep") if site else []
    out.append(f"then_fresh_{'_'.join(final)}={res.returncode} installs=[{','.join(got)}]")
    server.shutdown()
    shutil.rmtree(work, ignore_errors=True)
    return f"{name}\t" + " ".join(out)


def nolock(proj, url):
    for path in (proj / "Pipfile.lock", *proj.glob("pylock*.toml")):
        path.unlink(missing_ok=True)


def add_g(proj, url):
    p = proj / "Pipfile"
    p.write_text(p.read_text().replace('bleaf = "*"', 'bleaf = "*"\ngleaf = "*"'))


def drop_a(proj, url):
    p = proj / "Pipfile"
    p.write_text(p.read_text().replace('aleaf = "*"\n', ""))


def foreign(proj, url):
    (proj / "pylock.toml").write_text(FOREIGN)


def only_foreign(proj, url):
    nolock(proj, url)
    foreign(proj, url)


def broken(proj, url):
    (proj / "pylock.toml").write_text("not a lock")


def only_broken(proj, url):
    nolock(proj, url)
    broken(proj, url)


def broken_json(proj, url):
    (proj / "Pipfile.lock").write_text("{")


def hashless(proj, url):
    p = proj / "pylock.toml"
    p.write_text(re.sub(r"(?ms)^\[tool\.pipenv\]\n.*?(?=^\[|\Z)", "", p.read_text()))


def nolock_bad(proj, url):
    nolock(proj, url)
    p = proj / "Pipfile"
    p.write_text(p.read_text().replace('bleaf = "*"', 'bleaf = "==9.9"'))


def requirements(proj, url):
    nolock(proj, url)
    (proj / "Pipfile").unlink()
    (proj / "requirements.txt").write_text(f"-i {url}\naleaf\nbleaf\n")


def diverged(proj, url):
    old = (proj / "Pipfile.lock").read_text()
    add_g(proj, url)
    done = subprocess.run([sys.executable, "-m", "pipenv", "lock"], cwd=proj, capture_output=True,
                          env={**os.environ, "PIPENV_VENV_IN_PROJECT": "1", "PIPENV_IGNORE_VIRTUALENVS": "1"})
    assert done.returncode == 0
    (proj / "Pipfile.lock").write_text(old)


def drifted(proj, url):
    """cleaf 2.0 needs nothing; the lock keeps cleaf 1.0, which needs cdep."""
    index = proj.parent / "simple"
    add_to_index(index, "cleaf", "2.0")
    page = index / "cleaf" / "index.html"
    links = "".join(f'<a href="{w.name}#sha256={hashlib.sha256(w.read_bytes()).hexdigest()}">{w.name}</a>' for w in page.parent.glob("*.whl"))
    page.write_text(f"<html><body>{links}</body></html>")
    for cache in ("cache", "pipcache"):
        shutil.rmtree(proj.parent / cache, ignore_errors=True)


def lost_pipfile(proj, url):
    (proj / "Pipfile").unlink()
    (proj / "requirements.txt").write_text(f"-i {url}\naleaf\nbleaf\ngleaf\n")


def hashless_edit(proj, url):
    hashless(proj, url)
    add_g(proj, url)


def older(proj, url):
    """pylock.toml is the old one, Pipfile.lock was locked again without it."""
    old = (proj / "pylock.toml").read_text()
    add_g(proj, url)
    done = subprocess.run([sys.executable, "-m", "pipenv", "lock"], cwd=proj, capture_output=True,
                          env={**os.environ, "PIPENV_VENV_IN_PROJECT": "1", "PIPENV_IGNORE_VIRTUALENVS": "1"})
    assert done.returncode == 0
    (proj / "pylock.toml").write_text(old)


def meta(value):
    def edit(proj, url):
        path = proj / "Pipfile.lock"
        data = json.loads(path.read_text())
        data.pop("_meta")
        if value != "absent":
            data["_meta"] = value
        path.write_text(json.dumps(data))
    return edit


A = [["uninstall", "aleaf"]]
NOTHING = [["--version"]]
CASES = []
for f in ("pipfile", "both", "pylock"):
    CASES += [
        (f"{f}: a good lock, uninstall aleaf", A, {"fmt": f}),
        (f"{f}: no lock, uninstall aleaf", A, {"fmt": f, "before": nolock}),
        (f"{f}: no lock, uninstall --all, then install", [["uninstall", "--all"]], {"fmt": f, "before": nolock, "final": ("install",)}),
        (f"{f}: gleaf added by hand, not locked, uninstall aleaf", A, {"fmt": f, "before": add_g}),
        (f"{f}: aleaf deleted by hand, then uninstall aleaf", A, {"fmt": f, "before": drop_a}),
        (f"{f}: only an unreadable pylock.toml, uninstall aleaf", A, {"fmt": f, "before": only_broken}),
        (f"{f}: only another tool's pylock.toml, uninstall aleaf", A, {"fmt": f, "before": only_foreign}),
    ]
CASES += [
    ("pipfile: another tool's pylock.toml beside the lock, uninstall aleaf", A, {"before": foreign}),
    ("pipfile: unreadable pylock.toml beside the lock, uninstall aleaf", A, {"before": broken}),
    ("pipfile: unreadable Pipfile.lock, uninstall aleaf", A, {"before": broken_json}),
    ("pylock: a pylock.toml without a hash, uninstall aleaf", A, {"fmt": "pylock", "before": hashless}),
    ("pipfile: a good lock, two packages", [["uninstall", "aleaf", "bleaf"]], {}),
    ("pipfile: a good lock, --dev dleaf", [["uninstall", "--dev", "dleaf"]], {}),
    ("pipfile: a good lock, --categories docs eleaf", [["uninstall", "--categories", "docs", "eleaf"]], {}),
    ("pipfile: a good lock, a package that is not there", [["uninstall", "gleaf"]], {}),
    ("pipfile: a good lock, --all", [["uninstall", "--all"]], {}),
    ("pipfile: a good lock, --all-dev aleaf", [["uninstall", "--all-dev", "aleaf"]], {}),
    ("both: only pylock.toml has the locked gleaf, uninstall aleaf", A, {"fmt": "both", "before": diverged}),
    ("both: another tool's pylock.toml beside the lock, uninstall aleaf", A, {"fmt": "both", "before": foreign}),
    ("both: unreadable pylock.toml beside the lock, uninstall aleaf", A, {"fmt": "both", "before": broken}),
    ("pipfile: a dependency that the newest cleaf no longer has, uninstall aleaf", A, {"before": drifted}),
    ("pipfile: a lock but no Pipfile, requirements.txt has gleaf, uninstall aleaf", A, {"before": lost_pipfile}),
    ("pylock: no hash, gleaf added by hand, --all-dev aleaf", [["uninstall", "--all-dev", "aleaf"]], {"fmt": "pylock", "before": hashless_edit}),
    ("pylock: no hash, --all-dev, then aleaf", [["uninstall", "--all-dev"], *A], {"fmt": "pylock", "before": hashless_edit}),
    ("pipfile: only an unreadable pylock.toml, --all aleaf", [["uninstall", "--all", "aleaf"]], {"before": only_broken}),
    ("pipfile: gleaf added by hand, uninstall aleaf, then lock", [*A, ["lock"]], {"before": add_g}),
    ("pipfile: no lock, --dev dleaf", [["uninstall", "--dev", "dleaf"]], {"before": nolock}),
    ("pipfile: no lock, --all-dev", [["uninstall", "--all-dev"]], {"before": nolock}),
    ("pipfile: no lock, --all-dev aleaf", [["uninstall", "--all-dev", "aleaf"]], {"before": nolock}),
    ("pipfile: no lock, uninstall aleaf, then install", A, {"before": nolock, "final": ("install",)}),
    ("pipfile: no lock, uninstall aleaf, then sync", A, {"before": nolock, "final": ("sync",)}),
    ("pipfile: no lock, aleaf then bleaf", [*A, ["uninstall", "bleaf"]], {"before": nolock}),
    ("pipfile: no lock, bleaf does not resolve, uninstall aleaf", A, {"before": nolock_bad}),
    ("pipfile: no Pipfile, only requirements.txt, uninstall aleaf", A, {"before": requirements}),
    ("both: pylock.toml older than Pipfile.lock, uninstall aleaf", A, {"fmt": "both", "before": older}),
    ("both: another tool's pylock.toml beside the lock, --all-dev", [["uninstall", "--all-dev"]], {"fmt": "both", "before": foreign}),
    ("both: another tool's pylock.toml beside the lock, --all-dev aleaf", [["uninstall", "--all-dev", "aleaf"]], {"fmt": "both", "before": foreign}),
    ("both: unreadable pylock.toml beside the lock, --all-dev", [["uninstall", "--all-dev"]], {"fmt": "both", "before": broken}),
    ("both: a pylock.toml without a hash beside the lock, uninstall aleaf", A, {"fmt": "both", "before": hashless}),
    ("both: another tool's pylock.toml beside the lock, --all", [["uninstall", "--all"]], {"fmt": "both", "before": foreign}),
    ("pipfile: Pipfile.lock without _meta, uninstall aleaf", A, {"before": meta("absent")}),
    ("pipfile: Pipfile.lock without _meta, nothing run", NOTHING, {"before": meta("absent")}),
    ("pipfile: Pipfile.lock with _meta null, uninstall aleaf", A, {"before": meta(None)}),
    ("pipfile: Pipfile.lock without a hash, uninstall aleaf", A, {"before": meta({"sources": []})}),
    ("pipfile: Pipfile.lock without a hash, nothing run", NOTHING, {"before": meta({"sources": []})}),
    ("pipfile: only another tool's pylock.toml, nothing run", NOTHING, {"before": only_foreign}),
    ("pylock: only another tool's pylock.toml, nothing run", NOTHING, {"fmt": "pylock", "before": only_foreign}),
    ("pipfile: only another tool's pylock.toml, uninstall aleaf, then install", A, {"before": only_foreign, "final": ("install",)}),
    ("pipfile: only another tool's pylock.toml, nothing run, then install", NOTHING, {"before": only_foreign, "final": ("install",)}),
    ("pipfile: only another tool's pylock.toml, uninstall aleaf, then sync", A, {"before": only_foreign, "final": ("sync",)}),
    ("pipfile: gleaf added by hand, then uninstall gleaf", [["uninstall", "gleaf"]], {"before": add_g}),
]
with ThreadPoolExecutor(max_workers=8) as pool:
    for line in pool.map(lambda c: case(c[0], c[1], **c[2]), CASES):
        print(line, flush=True)

# One mutant per line that the fix adds; each runs the unit tests of the area.
SOURCE = ROOT / "pipenv/routines/uninstall.py"
TESTS = ["tests/unit/test_uninstall_rollback.py", "tests/unit/test_uninstall_exit_code.py", "tests/unit/test_lock_sync_uninstall_context_routing.py"]
MUTANTS = [
    ("control", "", ""),
    ("read only for --all-dev", "    if all_dev or not all:\n", "    if all_dev:\n"),
    ("read for --all too", "    if all_dev or not all:\n", "    if True:\n"),
    ("always the primary lock", "if all_dev or lockfile.pylock_is_primary or not lockfile.uses_pylock:", "if True:"),
    ("--all-dev reads the newer pylock too", "if all_dev or lockfile.pylock_is_primary", "if lockfile.pylock_is_primary"),
    ("any pylock.toml, also without a hash", "lockfile.pylock_pipfile_hash is not None", "(lockfile.pylock_pipfile_hash, True)[1]"),
    ("an unreadable pylock.toml stops it", "    except (OSError, PylockError) as exc:\n        err.print(", "    except ZeroDivisionError as exc:\n        err.print("),
    ("a null _meta", 'lockfile_content.get("_meta") or {}', 'lockfile_content.get("_meta", {})'),
    ("a null hash", '(meta.get("hash") or {})', 'meta.get("hash", {})'),
    ("warns without a lock", "    if lockfile_content and (\n", "    if (\n"),
    ("a missing hash is certified", 'stale_hash = recorded or ""', "stale_hash = recorded"),
    ("a missing Pipfile counts as in step", "not project.pipfile.exists or recorded", "project.pipfile.exists and recorded"),
    ("write a lock where there was none", "if package_args and lockfile_content:", "if package_args:"),
    ("--all-dev without a Pipfile", "if all_dev and not project.pipfile.exists:", "if False:"),
]
text = SOURCE.read_text()
if "_reads_pylock" in text:
    for label, old, new in MUTANTS:
        assert not old or text.count(old) == 1, label
        SOURCE.write_text(text.replace(old, new) if old else text)
        done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", *TESTS], cwd=ROOT, text=True, capture_output=True)
        failed = [l for l in done.stdout.splitlines() if l.startswith("FAILED")]
        print(f"mutant: {label}\t" + (failed[0].split(" - ")[0] if failed else "passes" if done.returncode == 0 else f"exit {done.returncode}"), flush=True)
    SOURCE.write_text(text)
else:
    for label, _, _ in MUTANTS:
        print(f"mutant: {label}\tnot on this side")
