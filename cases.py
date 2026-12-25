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
        (proj / "requirements.txt").write_text(f"-i {url}\n{fresh}\n")
        shutil.rmtree(index / "bleaf")
        res = run(command)
        return (f"{name}\texit={res.returncode} Pipfile={'left' if pf.exists() else 'none'} "
                f"lock={'left' if lk.exists() else 'none'} traceback={'Traceback' in res.stderr + res.stdout}")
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
                   "INJECTED read", "INJECTED failure", "INJECTED lock read", "Permission denied", "KeyboardInterrupt", "Aborted", "ResolutionFailure") if w in said))
    if pys:
        out.append("pylock=" + ("same" if [p.read_bytes() for p in pys] == py0 else "changed"))
    text = pf.read_text() if pf.exists() else ""
    out.append(f"link={pf.is_symlink()} crlf={chr(13) in text}")
    out.append("lines=" + "|".join(l.replace(" ", "") for l in text.splitlines() if l[1:5] == "leaf" or l.startswith("[")))
    out.append("edit=" + ("kept" if "# saved" in text else "none"))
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
for cmd in ("upgrade",):
    CASES += [
        (f"{cmd} pin, ok", [cmd, "aleaf==2.0"], {"pipfile": PINA}),
        (f"{cmd} new package, ok", [cmd, "gleaf"], {}),
        (f"{cmd} two that move together, ok", [cmd, "gleaf==2.0", "hleaf==2.0"], {"pipfile": TWO}),
        (f"{cmd} name only, ok", [cmd, "aleaf"], {}),
        (f"{cmd} --lock-only, ok", [cmd, "aleaf==2.0", "--lock-only"], {}),
        (f"{cmd} no arguments, ok", [cmd], {}),
        (f"{cmd} no version", [cmd, A9], {"pipfile": PINA}),
        (f"{cmd} no version, new package", [cmd, "gleaf==9.9"], {}),
        (f"{cmd} no version, --dev", [cmd, "dleaf==9.9", "--dev"], {}),
        (f"{cmd} one of two, no version", [cmd, "bleaf==1.0", A9], {}),
        (f"{cmd} no version, second category", [cmd, "gleaf==9.9", "--categories", "docs packages"], {}),
        (f"{cmd} no version, --lock-only", [cmd, A9, "--lock-only"], {"pipfile": PINA}),
        (f"{cmd} no version, --lock-only --index", [cmd, A9, "--lock-only", *IDX], {"pipfile": PINA}),
        (f"{cmd} no version, no lock before", [cmd, A9], {"pipfile": PINA, "lock": False}),
        (f"{cmd} no version, both", [cmd, A9], {"pipfile": BOTH, "http": True}),
        (f"{cmd} no version, pylock", [cmd, A9], {"pipfile": ONLY, "http": True}),
        (f"{cmd} no version, 2>&1 | head -1", [cmd, A9], {"pipfile": PINA, "pipe": "2>&1 | head -1"}),
        (f"{cmd} ok, 2>&1 | head -1", [cmd, "aleaf==2.0"], {"pipfile": PINA, "pipe": "2>&1 | head -1"}),
        (f"{cmd} another package gone from the index", [cmd, "aleaf==2.0"], {"pipfile": PINA, "gone": ["bleaf"]}),
        (f"{cmd} Ctrl-C while it resolves", [cmd, "aleaf==2.0"], {"pipfile": PINA, "hang": "bleaf", "interrupt": True}),
        (f"{cmd} full disk", [cmd, "aleaf==2.0"], {"pipfile": PINA, "full": True}),
        (f"{cmd} one of two that only move together", [cmd, "hleaf==2.0"], {"pipfile": TWO}),
        (f"{cmd} one after the other", [cmd, "hleaf==2.0"], {"pipfile": TWO, "then": [[cmd, "gleaf==2.0"]]}),
        (f"{cmd} bad argument", [cmd, "aleaf==2.0", "b b=="], {"pipfile": PINA}),
        (f"{cmd} symlinked Pipfile, no version", [cmd, A9], {"pipfile": PINA, "before": link}),
        (f"{cmd} CRLF Pipfile, no version", [cmd, A9], {"pipfile": PINA, "before": crlf}),
        (f"{cmd} edited Pipfile, no arguments, no version", [cmd], {"pipfile": PINA.replace("==1.0", "==1.0"), "before": edited, "gone": ["bleaf"]}),
        (f"{cmd} no arguments, the Pipfile is saved meanwhile, fails", [cmd], {"pipfile": PINA, "before": edited, "gone": ["bleaf"], "inject": EDIT}),
        (f"{cmd} no version, the Pipfile is saved meanwhile", [cmd, A9], {"pipfile": PINA, "inject": EDIT}),
        (f"{cmd} --lock-only no version, the Pipfile is saved meanwhile", [cmd, A9, "--lock-only"], {"pipfile": PINA, "inject": EDIT}),
        (f"{cmd} name only, the Pipfile is saved meanwhile, fails", [cmd, "aleaf"], {"pipfile": PINA, "gone": ["bleaf"], "inject": EDIT}),
        (f"{cmd} -e of a folder that is not there", [cmd, "-e", "./nothing"], {"pipfile": PINA}),
        (f"r165 {cmd} --lock-only no version, no lock before", [cmd, A9, "--lock-only"], {"pipfile": PINA, "lock": False}),
        (f"r165 {cmd} --lock-only no version, no Pipfile before", [cmd, A9, "--lock-only"], {"fresh": "aleaf"}),
        (f"r165 {cmd} no arguments, no lock before, fails", [cmd], {"pipfile": PINA, "lock": False, "gone": ["bleaf"]}),
        (f"r165 {cmd} both, pin, pylock.toml not written", [cmd, "aleaf==2.0"], {"pipfile": PINB, "http": True, "inject": NOPYLOCK}),
        (f"r165e {cmd} both, pin, the line after the write fails", [cmd, "aleaf==2.0"], {"pipfile": PINB, "http": True, "inject": NOPRINT}),
        (f"r165e {cmd} both, pin, ok", [cmd, "aleaf==2.0"], {"pipfile": PINB, "http": True}),
        (f"r165 {cmd} both, --lock-only, pylock.toml not written", [cmd, "aleaf", "--lock-only"], {"pipfile": PINB, "http": True, "before": edited, "inject": NOPYLOCK}),
        (f"r165 {cmd} both, no arguments, pylock.toml not written", [cmd], {"pipfile": PINB, "http": True, "before": edited, "inject": NOPYLOCK}),
        (f"{cmd} no Pipfile before, no version", [cmd, A9], {"fresh": "aleaf"}),
        (f"{cmd} no Pipfile before, ok", [cmd, "aleaf==2.0"], {"fresh": "aleaf"}),
    ]
with ThreadPoolExecutor(max_workers=8) as pool:
    for line in pool.map(lambda c: case(c[0], c[1], **c[2]), CASES):
        print(line, flush=True)

# Mutants of the fix: the unit tests must notice each one.
def mutants(test, items):
    for name, path, old, new in items:
        file = ROOT / path
        text = file.read_text()
        if text.count(old) != 1:
            print(f"mutant: {name}\tnot applicable here ({text.count(old)})", flush=True)
            continue
        file.write_text(text.replace(old, new))
        try:
            res = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", test], cwd=ROOT, text=True, capture_output=True, timeout=200)
        finally:
            file.write_text(text)
        failed = sorted({l.split("::")[1].split("[")[0].split(" ")[0] for l in res.stdout.splitlines() if l.startswith("FAILED")})
        print(f"mutant: {name}\texit={res.returncode} failed={','.join(failed)}", flush=True)

U, C, I = "pipenv/routines/update.py", "pipenv/cli/command.py", "pipenv/routines/install.py"
mutants("tests/unit/test_upgrade_rollback.py", [
    ("none (control)", I, "@contextmanager\n", "@contextmanager\n"),
    ("except Exception", I, "    except BaseException:\n        restore_project_files", "    except Exception:\n        restore_project_files"),
    ("update guards always", U, "        if changes_pipfile and not outdated\n        else nullcontext()\n", ""),
    ("update forgets editables", U, "(packages or editable) and (sel.index", "packages and (sel.index"),
    ("update forgets --index", U, "(sel.index or not policy.lock_only)", "(not policy.lock_only)"),
    ("update restores for --index alone", U, "(packages or editable) and (sel.index or not policy.lock_only)", "sel.index or ((packages or editable) and not policy.lock_only)"),
    ("no lock snapshots", I, "    lock_snapshots = snapshot_locks(project)\n    try:\n        yield", "    lock_snapshots = {}\n    try:\n        yield"),
    ("keeps a lock that it created", I, "    lock_snapshots = snapshot_locks(project)\n    try:\n        yield", "    lock_snapshots = {p: c for p, c in snapshot_locks(project).items() if c}\n    try:\n        yield"),
    ("update forgets --lock-only", U, " and (sel.index or not policy.lock_only)", ""),
    ("upgrade guards always", C, " if changes_pipfile else nullcontext():", ":"),
    ("upgrade forgets --index", C, "state.index or (named", "(named"),
    ("upgrade forgets editables", C, "installstate.packages or installstate.editables", "installstate.packages"),
    ("upgrade forgets --lock-only", C, "(named and not installstate.lock_only)", "named"),
    ("update guards the last sync", U, "                )\n\n    if not outdated:\n", "                )\n                do_sync(project, sync_ctx)\n\n    if not outdated and not changes_pipfile:\n"),
    ("update: snapshot after the setup", U, "    changes_pipfile = (packages", "    ensure_project(project)\n    changes_pipfile = (packages"),
    ("upgrade: snapshot after the setup", C, "    named = installstate.packages", "    ensure_project(state.project)\n    named = installstate.packages"),
])
