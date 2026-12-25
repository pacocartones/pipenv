"""Real ``pipenv`` commands on a local index; one line per case."""
import hashlib, json, os, shutil, signal, subprocess, sys, tempfile, time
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


HEAD = """[[source]]
url = "{url}"
verify_ssl = true
name = "local"

"""
BASE = """# a comment
[packages]
aleaf = "*"
bleaf = "*"
cleaf = "*"

[dev-packages]
dleaf = "*"

[docs]
eleaf = "*"
fleaf = "*"
"""


def case(name, command, *, gone=(), pipfile=BASE, before=None, env=None, lock=True, hang=None, interrupt=False, http=False, down=False, full=False, then=(), edit=None, fresh=None, inject=None, pipe=None):
    work = Path(tempfile.mkdtemp(prefix="case-"))
    index, proj = work / "simple", work / "proj"
    proj.mkdir()
    for leaf in ("aleaf", "bleaf", "cleaf", "dleaf", "eleaf", "fleaf"):
        add_to_index(index, leaf, "1.0", requires=(["cdep"] if leaf == "cleaf" else ()))
    add_to_index(index, "cdep", "1.0")
    add_to_index(index, "aleaf", "2.0")
    # hleaf 2.0 needs gleaf 2.0, and gleaf 1.0 needs hleaf 1.0: they move together.
    add_to_index(index, "gleaf", "1.0", requires=["hleaf<2"])
    add_to_index(index, "gleaf", "2.0", requires=["hleaf>=2"])
    add_to_index(index, "hleaf", "1.0")
    add_to_index(index, "hleaf", "2.0")
    environ = {**os.environ, "PIPENV_VENV_IN_PROJECT": "1", "PIPENV_NOSPIN": "1", "CI": "1",
               "PIPENV_IGNORE_VIRTUALENVS": "1", "PIPENV_CACHE_DIR": str(work / "cache"),
               "PIP_CACHE_DIR": str(work / "pipcache"), "NO_COLOR": "1", "COLUMNS": "200"}
    environ.pop("VIRTUAL_ENV", None)

    def run(args, **extra):
        return subprocess.run([sys.executable, "-m", "pipenv", *args], cwd=proj, text=True,
                              capture_output=True, env={**environ, **extra}, timeout=400)

    pf, lk = proj / "Pipfile", proj / "Pipfile.lock"
    url, server = index.as_uri(), None
    if http:  # pylock.toml needs the Simple API of an HTTP index, with hashes
        for page in index.glob("*/index.html"):
            links = "".join(f'<a href="{w.name}#sha256={hashlib.sha256(w.read_bytes()).hexdigest()}">{w.name}</a>' for w in page.parent.glob("*.whl"))
            page.write_text(f"<html><body>{links}</body></html>")
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(index)))
        Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}"
    if full:  # a small disk of its own for the project
        subprocess.run(["sudo", "mount", "-t", "tmpfs", "-o", f"size=256k,uid={os.getuid()}", "tmpfs", str(proj)], check=True)
        environ.pop("PIPENV_VENV_IN_PROJECT")
        environ["WORKON_HOME"] = str(work / "venvs")
    head = HEAD.format(url=url)
    pf.write_text((head.replace("= true", "= false") if http else head) + pipfile)
    setup = run(["install", "--dev"])
    if setup.returncode:
        return f"{name}\tSETUP FAILED {setup.stderr[-300:]!r}"
    # The extra category is locked by install; put it in the environment too.
    run(["sync", "--categories", "docs"])
    if before:
        before(proj)
    if not lock:
        lk.unlink()
    if fresh:
        pf.unlink()
        lk.unlink()
        if fresh != "nothing":
            (proj / "requirements.txt").write_text(f"-i {url}\n{fresh}\n")
        shutil.rmtree(index / "bleaf")
        res = run(command)
        return (f"{name}\texit={res.returncode} Pipfile={'left' if pf.exists() else 'none'} "
                f"lock={'left' if lk.exists() else 'none'} unusable={'can' + chr(39) + 't be installed' in res.stderr + res.stdout} traceback={'Traceback' in res.stderr + res.stdout}")
    pf0, lk0 = pf.read_bytes(), lk.read_bytes() if lk.exists() else None
    pys = sorted(proj.glob("pylock*.toml"))
    py0 = [p.read_bytes() for p in pys]
    for leaf in gone:
        shutil.rmtree(index / leaf)
    if down:
        server.shutdown()
        server.server_close()
    if full:
        filler = os.open(proj / "filler", os.O_WRONLY | os.O_CREAT)
        try:
            while True:
                os.write(filler, b"x" * 4096)
        except OSError:
            pass
        finally:
            try:
                os.close(filler)
            except OSError:
                pass
    if hang:  # an index page that never answers
        page = index / hang / "index.html"
        page.unlink()
        os.mkfifo(page)
    if interrupt:  # Ctrl-C while the resolver waits for that page
        log = open(work / "log", "w+")
        proc = subprocess.Popen([sys.executable, "-m", "pipenv", *command], cwd=proj, env=environ,
                                stdout=log, stderr=log, text=True, start_new_session=True)
        time.sleep(15)
        waiting = proc.poll() is None
        os.killpg(proc.pid, signal.SIGINT)
        proc.wait(60)
        log.seek(0)
        res = subprocess.CompletedProcess(command, proc.returncode, log.read(), "")
        if not waiting:
            return f"{name}\tNOT WAITING {res.stdout[-300:]!r}"
    else:
        if edit:  # somebody saves the Pipfile while the resolver works
            def save():
                time.sleep(6)
                with open(pf, "a") as f:
                    f.write(edit)
            Thread(target=save).start()
        if inject:  # the real command line, with one fault put in
            code = INJECT + inject + "\nsys.argv = ['pipenv', *sys.argv[1:]]\ncli()\n"
            res = subprocess.run([sys.executable, "-c", code, *command], cwd=proj, text=True,
                                 capture_output=True, env=environ, timeout=400)
        elif pipe:  # what a shell user types
            line = f"{sys.executable} -m pipenv {' '.join(command)} {pipe}"
            res = subprocess.run(["bash", "-c", line + "; exit ${PIPESTATUS[0]}"], cwd=proj, text=True,
                                 capture_output=True, env=environ, timeout=400)
        else:
            res = run(command, **(env or {}))
        for path in (pf, lk):
            if path.exists():
                path.chmod(0o644)
        said = res.stdout + res.stderr
        codes = [res.returncode] + [run(c).returncode for c in then]
    if hang:
        page.unlink()
        add_to_index(index, hang, "1.0")
    lk1 = lk.read_bytes() if lk.exists() else None
    out = [f"exit={res.returncode}"]
    if then:
        out = ["exits=" + ",".join(map(str, codes))]
    if edit:
        out.append("edit=" + ("kept" if edit.strip() in pf.read_text() else "LOST"))
    out.append("traceback" if "Traceback" in res.stderr + res.stdout else "no-traceback")
    out.append("Pipfile=" + ("gone" if not pf.exists() else "same" if pf.read_bytes() == pf0 else "changed"))
    out.append("lock=" + ("same" if lk1 == lk0 else "created" if lk0 is None else
                          "removed" if lk1 is None else "changed"))
    if not (hang or interrupt):
        out.append("says=" + ",".join(w for w in ("Restoring the", "Could not restore the Pipfile", "Could not restore /",
                   "edited while pipenv was running", "INJECTED read", "INJECTED failure", "INJECTED lock read", "Permission denied", "Conflicting entries", "Run pipenv lock to resolve", "KeyboardInterrupt", "Aborted", "ResolutionFailure") if w in said))
    warned = [l for l in (res.stdout + res.stderr).splitlines() if "was edited while" in l]
    out.append("warning=" + (warned[0].replace(" ", "_") if warned else "none"))
    if pys:
        out.append("pylock=" + ("same" if [p.read_bytes() for p in pys] == py0 else "changed"))
    import re
    for path in pys:
        out.append("inPylock=" + ",".join(sorted({n + "==" + v for n, v in re.findall(r'name = "(c[a-z]+)"\nversion = "([0-9.]+)"', path.read_text())})))
    out.append("message=" + ("conflict" if "Conflicting entries" in said else "none"))
    text = pf.read_text() if pf.exists() else ""
    out.append(f"link={pf.is_symlink()} crlf={chr(13) in text}")
    out.append("lines=" + "|".join(l.replace(" ", "") for l in text.splitlines() if l[1:5] == "leaf" or l.startswith("[")))
    out.append("saved=" + ("yes" if "# saved" in text else "no"))
    out.append("inPipfile=" + ",".join(x for x in "abcdefgh" if f"{x}leaf" in text))
    if lk1:
        data = json.loads(lk1)
        out.append("inLock=" + ",".join(sorted({k + (v[k].get("version", "") if isinstance(v[k], dict) else "(text " + str(v[k]) + ")") for s, v in data.items() if s != "_meta" for k in v})))
    out.append(f"verify={run(['verify']).returncode}")
    site = next((proj / ".venv").glob("lib/python*/site-packages"), None)
    if site:
        out.append("env=" + ",".join(sorted(p.stem for p in site.glob("*.py") if "leaf" in p.stem or p.stem == "cdep")))
    if full:
        out.append("Pipfile bytes=" + str(len(text)))
        subprocess.run(["sudo", "umount", "-l", str(proj)], check=True)
        return f"{name}\t" + " ".join(out)
    if down:
        return f"{name}\t" + " ".join(out)
    # What the user does next: a deploy, once the index is back.
    for leaf in gone:
        add_to_index(index, leaf, "1.0", requires=(["cdep"] if leaf == "cleaf" else ()))
    out.append(f"deploy={run(['install', '--deploy']).returncode}")
    shutil.rmtree(work, ignore_errors=True)
    return f"{name}\t" + " ".join(out)


def pylock_setup(fmt):
    return f'[pipenv]\nlock_format = "{fmt}"\n\n' + BASE


BOTH, ONLY = pylock_setup("both"), pylock_setup("pylock")
def link(proj):
    (proj / "Pipfile").rename(proj / "real.Pipfile")
    (proj / "Pipfile").symlink_to("real.Pipfile")


def crlf(proj):
    p = proj / "Pipfile"
    p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))


def newer(proj):
    """cleaf 2.0 appears, needs cdep 2.0, and the dev group is locked to cdep 1.0."""
    index = proj.parent / "simple"
    add_to_index(index, "cleaf", "2.0", requires=["cdep>=2"])
    add_to_index(index, "cdep", "2.0")
    for name in ("cleaf", "cdep"):
        page = index / name / "index.html"
        links = "".join(f'<a href="{w.name}#sha256={hashlib.sha256(w.read_bytes()).hexdigest()}">{w.name}</a>' for w in page.parent.glob("*.whl"))
        page.write_text(f"<html><body>{links}</body></html>")
    for cache in ("cache", "pipcache"):
        shutil.rmtree(proj.parent / cache, ignore_errors=True)
def dev_pin(fmt):
    return pylock_setup(fmt).replace('cleaf = "*"', 'cleaf = "==1.0"').replace('dleaf = "*"', 'dleaf = "*"\ncdep = "*"')
SORT = "[pipenv]\nsort_pipfile = true\n\n" + BASE
SAME = BASE.replace('dleaf = "*"', 'dleaf = "*"\naleaf = "*"')

INJECT = """
import os, sys
from pathlib import Path
from pipenv.cli import cli
import pipenv.routines.update as u
from pipenv.utils.pipfile import Pipfile as P
"""
FAIL = "def bad(*a, **k): raise RuntimeError('INJECTED failure')\nu.venv_resolve_deps = bad\n"
EDIT = """
def bad(*a, **k):
    with open('Pipfile', 'a') as f:
        f.write('# saved')
    raise RuntimeError('INJECTED failure')
u.venv_resolve_deps = bad
import pipenv.utils.resolver
pipenv.utils.resolver.venv_resolve_deps = bad
"""
EDIT1 = """
import pipenv.utils.project as up
real = up.ensure_project
def ensure(*a, **k):
    real(*a, **k)
    with open('Pipfile', 'a') as f:
        f.write('\\n# saved early')
up.ensure_project = ensure
u.ensure_project = ensure
"""
RELOCK = """
def bad(*a, **k):
    text = open('Pipfile.lock').read().replace('"==1.0"', '"==1.0" ')
    open('Pipfile.lock', 'w').write(text)
    raise RuntimeError('INJECTED failure')
u.venv_resolve_deps = bad
"""
SYNC2 = """
real, seen = u.do_sync, []
def second(*a, **k):
    seen.append(1)
    if len(seen) == 2:
        raise RuntimeError('INJECTED failure')
    return real(*a, **k)
u.do_sync = second
"""
PINA = BASE.replace('aleaf = "*"', 'aleaf = "==1.0"')
MOVE = PINA + 'gleaf = "*"\nhleaf = "*"\n'
TWO = """# a comment
[packages]
gleaf = "==1.0"
hleaf = "==1.0"

[dev-packages]
dleaf = "*"
"""
def edited(proj):
    p = proj / "Pipfile"
    p.write_text(p.read_text().replace('"==1.0"', '"==2.0"', 1))
A9 = "aleaf==9.9"
NOPYLOCK = """
import pipenv.utils.lockfile as L
from pipenv.utils.pylock import PylockError
def bad(*a, **k): raise PylockError('INJECTED failure')
L.PylockFile.from_lockfile = bad
"""
NOPRINT = """
import pipenv.utils.lockfile as L
real = L.err.print
def bad(*a, **k):
    if a and str(a[0]).startswith('Generated pylock'): raise SystemExit(1)
    return real(*a, **k)
L.err.print = bad
"""
PINB = pylock_setup("both").replace('aleaf = "*"', 'aleaf = "==1.0"')
IDX = ["--index", "https://example.org/simple"]
CASES = []
for cmd in ("upgrade", "update", "install"):
    for fmt in ("both", "pylock"):
        CASES += [
            (f"r165j {cmd} {fmt}, a dev pin overlaps", [cmd, "cleaf==2.0"], {"pipfile": dev_pin(fmt), "http": True, "before": newer}),
            (f"r165j {cmd} {fmt}, a dev pin overlaps, then lock", [cmd, "cleaf==2.0"], {"pipfile": dev_pin(fmt), "http": True, "before": newer, "then": [["lock"]]}),
        ]
CASES += [("r165j upgrade default format, a dev pin overlaps", ["upgrade", "cleaf==2.0"], {"pipfile": dev_pin("pipfile"), "http": True, "before": newer})]
def broken(proj):
    (proj / "pylock.toml").write_text('<<<<<<< HEAD\nlock-version = "1.0"\n')
CASES += [(f"r165m {cmd} creates the Pipfile, pylock.toml is unusable", [cmd, "aleaf==2.0"], {"fresh": "nothing", "before": broken}) for cmd in ("update", "upgrade")]
with ThreadPoolExecutor(max_workers=8) as pool:
    for line in pool.map(lambda c: case(c[0], c[1], **c[2]), CASES):
        print(line, flush=True)

