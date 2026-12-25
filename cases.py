"""What a user gets when the lock write refuses two versions of one package on a local index; one line per case."""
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


def newer(proj, url):
    """cleaf 2.0 and nleaf need cdep 2.0; the dev group is locked to cdep 1.0."""
    index = proj.parent / "simple"
    add_to_index(index, "cleaf", "2.0", requires=["cdep>=2"])
    add_to_index(index, "nleaf", "1.0", requires=["cdep>=2"])
    add_to_index(index, "cdep", "2.0")
    for name in ("cleaf", "cdep", "nleaf"):
        page = index / name / "index.html"
        links = "".join(f'<a href="{w.name}#sha256={hashlib.sha256(w.read_bytes()).hexdigest()}">{w.name}</a>' for w in page.parent.glob("*.whl"))
        page.write_text(f"<html><body>{links}</body></html>")
    for cache in ("cache", "pipcache"):
        shutil.rmtree(proj.parent / cache, ignore_errors=True)


def pin_by_hand(proj, url):
    p = proj / "Pipfile"
    p.write_text(p.read_text().replace('cleaf = "==1.0"', 'cleaf = "==2.0"'))


def add_by_hand(proj, url):
    p = proj / "Pipfile"
    p.write_text(p.read_text().replace('aleaf = "*"', 'aleaf = "*"\nnleaf = "*"'))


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
        if callable(command):
            command(proj, url)
            continue
        res = run(command)
        codes.append(str(res.returncode))
        said += res.stdout + res.stderr
    out = ["exit=" + ",".join(codes)]
    out.append("Pipfile=" + ("none" if not pipfile.exists() else "same" if pipfile.read_bytes() == first else "changed"))
    out.append(names(proj))
    out.append("cleaf,cdep=" + "/".join(",".join(f"{n}{v}" for n, v in sorted(set(re.findall(r'"?(cleaf|cdep|nleaf)"?(?:: \{| = |"\n)[^}]*?"?version"?(?::| =) "=*([0-9.]+)"', p.read_text(), re.S)))) for p in [*sorted(proj.glob("Pipfile.lock")), *sorted(proj.glob("pylock*.toml"))]))
    told = [l for l in said.splitlines() if "Conflicting entries" in l]
    out.append("told=" + (told[0].replace("Error generating pylock.toml: ", "") if told else "-"))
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


DEVPIN = BODY.replace('cleaf = "*"', 'cleaf = "==1.0"').replace('dleaf = "*"', 'dleaf = "*"\ncdep = "*"')
def switch(fmt):
    def edit(proj, url):
        p = proj / "Pipfile"
        p.write_text(p.read_text().replace('lock_format = "pipfile"', f'lock_format = "{fmt}"'))
    return edit


def drop_a(proj, url):
    p = proj / "Pipfile"
    p.write_text(p.read_text().replace('aleaf = "*"\n', ""))


CASES = []
for f in ("both", "pylock"):
    kw = {"fmt": "pipfile", "body": DEVPIN, "before": newer}
    start = [["install", "cleaf==2.0"], switch(f)]
    U = ["uninstall", "aleaf"]
    CASES += [
        (f"{f}: a lock with the conflict, uninstall aleaf", [*start, U], kw),
        (f"{f}: a lock with the conflict, uninstall aleaf, then lock", [*start, U, ["lock"]], kw),
        (f"{f}: a lock with the conflict, uninstall aleaf, delete it by hand, then lock", [*start, U, drop_a, ["lock"]], kw),
        (f"{f}: a lock with the conflict, uninstall aleaf, lock, uninstall aleaf", [*start, U, ["lock"], U], kw),
        (f"{f}: a lock with the conflict, uninstall --all-dev", [*start, ["uninstall", "--all-dev"]], kw),
        (f"{f}: a lock with the conflict, lock", [*start, ["lock"]], kw),
        (f"{f}: a lock with the conflict, install", [*start, ["install"]], kw),
        (f"{f}: a lock with the conflict, update", [*start, ["update"]], kw),
    ]
with ThreadPoolExecutor(max_workers=8) as pool:
    for line in pool.map(lambda c: case(c[0], c[1], **c[2]), CASES):
        print(line, flush=True)
