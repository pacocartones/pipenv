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
            wheel = next(page.parent.glob("*.whl"))
            digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
            page.write_text(f'<html><body><a href="{wheel.name}#sha256={digest}">{wheel.name}</a></body></html>')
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
        out.append("inLock=" + ",".join(sorted({k + v[k].get("version", "") for s, v in data.items() if s != "_meta" for k in v})))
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

NODEV = BASE.replace('[dev-packages]\ndleaf = "*"\n\n', "")
EMPTY = BASE.replace('dleaf = "*"\n', "")
def drop(proj):
    p = proj / "Pipfile"
    p.write_text(p.read_text().replace('[dev-packages]\ndleaf = "*"\n\n', ""))
AD = ["uninstall", "--all-dev"]
def broken(proj):
    (proj / "Pipfile.lock").unlink()
    (proj / "pylock.toml").write_text("not a lock")
def incomplete(proj):
    p = proj / "Pipfile.lock"
    data = json.loads(p.read_text())
    del data["develop"]
    p.write_text(json.dumps(data))
PY = """lock-version = "1.0"
created-by = "other"

[[packages]]
name = "bleaf"
version = "1.0"
"""
def stale(proj):
    (proj / "pylock.toml").write_text(PY)
def stale_drop(proj):
    drop(proj)
    stale(proj)
def nopackages(proj):
    (proj / "Pipfile.lock").unlink()
    (proj / "pylock.toml").write_text('lock-version = "1.0"\ncreated-by = "other"\n')
CASES = [
    ("--all-dev, ok", AD, {}),
    ("--all-dev, empty section", AD, {"pipfile": EMPTY}),
    ("--all-dev, no section", AD, {"pipfile": NODEV}),
    ("--all-dev, no section, no lock", AD, {"pipfile": NODEV, "lock": False}),
    ("--all-dev, no section, pylock", AD, {"pipfile": '[pipenv]\nlock_format = "pylock"\n\n' + NODEV, "http": True}),
    ("--all-dev, no section, both", AD, {"pipfile": '[pipenv]\nlock_format = "both"\n\n' + NODEV, "http": True}),
    ("--all-dev, section dropped by hand, dev still in the lock", AD, {"before": drop}),
    ("--all-dev and a package, no section", ["uninstall", "aleaf", "--all-dev"], {"pipfile": NODEV}),
    ("--all-dev and a package that does not resolve, no section", ["uninstall", "aleaf", "--all-dev"], {"pipfile": NODEV, "gone": ["bleaf"]}),
    ("--all-dev --all, no section", ["uninstall", "--all-dev", "--all"], {"pipfile": NODEV}),
    ("--all-dev twice, no section", AD, {"pipfile": NODEV, "then": [AD]}),
    ("--dev and a package, no section", ["uninstall", "aleaf", "--dev"], {"pipfile": NODEV}),
    ("--all-dev, no section, 2>&1 | head -1", AD, {"pipfile": NODEV, "pipe": "2>&1 | head -1"}),
    ("a package, ok", ["uninstall", "aleaf"], {}),
    ("--all-dev, no Pipfile", AD, {"fresh": "aleaf"}),
    ("--all-dev and a package, section dropped by hand", ["uninstall", "aleaf", "--all-dev"], {"before": drop}),
    ("--all-dev, section dropped by hand, both", AD, {"pipfile": BOTH, "http": True, "before": drop}),
    ("r165 --all-dev, no section, only an unreadable pylock.toml", AD, {"pipfile": NODEV, "before": broken}),
    ("r165 --all-dev, empty section, only an unreadable pylock.toml", AD, {"pipfile": EMPTY, "before": broken}),
    ("r165 --all-dev, no section, lock without develop", AD, {"pipfile": NODEV, "before": incomplete}),
    ("r165 --all-dev, section dropped by hand, pylock", AD, {"pipfile": ONLY, "http": True, "before": drop}),
    ("r165 --all-dev, with a section, another pylock.toml beside the lock", AD, {"before": stale}),
    ("r165 --all-dev, section dropped by hand, another pylock.toml beside the lock", AD, {"before": stale_drop}),
    ("r165 --all-dev, no section, only a pylock.toml without packages", AD, {"pipfile": NODEV, "before": nopackages}),
    ("r165 --all-dev, empty section, only a pylock.toml without packages", AD, {"pipfile": EMPTY, "before": nopackages}),
    ("r165 a package, no section", ["uninstall", "aleaf"], {"pipfile": NODEV}),
]
INJECT = ""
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

F = "pipenv/routines/uninstall.py"
RET = "            if not any([packages, editable_packages, all]):\n                return\n"
mutants("tests/unit/test_uninstall_rollback.py", [
    ("none (control)", F, "def do_purge(", "def do_purge("),
    ("goes on instead of returning", F, RET, ""),
    ("always returns", F, RET, "            return\n"),
    ("returns with --all", F, "if not any([packages, editable_packages, all]):", "if not any([packages, editable_packages]):"),
    ("forgets editables", F, "if not any([packages, editable_packages, all]):", "if not any([packages, all]):"),
    ("adds the section", "pipenv/utils/pipfile.py", "            del p[category]\n            p[category] = {}\n            self.write_toml(p)\n            return True\n        return False", "            del p[category]\n        p[category] = {}\n        self.write_toml(p)\n        return True"),
    ("keeps all_dev", F, "            all_dev = False\n", ""),
    ("no Pipfile check", F, "        if not project.pipfile.exists:\n            raise exceptions.PipfileNotFound\n", ""),
    ("no look at the lock", F, ' is None and not (\n            project.lockfile.load_primary(repair=False).get("develop")\n        ):', " is None:"),
    ("look at the lock with content", F, "project.lockfile.load_primary(repair=False)", "project.lockfile.content"),
    ("look at the lock with the repair", F, "load_primary(repair=False)", "load_primary()"),
    ("empty section too", F, '.get("dev-packages") is None and not (', '.get("dev-packages") in (None, {}) and not ('),
    ("old reset_category", "pipenv/utils/pipfile.py", "        if category in p:\n            del", "        if category:\n            del"),
])
