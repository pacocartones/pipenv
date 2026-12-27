"""Real pipenv commands against a local HTTP index: one line per case."""
import hashlib, http.server, json, os, re, shutil, subprocess, sys, tempfile, threading, tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, os.getcwd())
from tests.integration.package_fixtures import write_wheel

ROOT = Path(tempfile.mkdtemp())


class Index(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        parts = self.path.split("?")[0].strip("/").split("/")
        if len(parts) < 2:
            self.send_error(404)
            return
        target = ROOT / parts[0] / "wheels" / parts[1]
        if len(parts) == 3:
            target = target / parts[2]
        if not target.exists():
            self.send_error(404)
            return
        if target.is_dir():
            links = "".join(
                f'<a href="/{parts[0]}/{parts[1]}/{w.name}#sha256={hashlib.sha256(w.read_bytes()).hexdigest()}">{w.name}</a>'
                for w in sorted(target.glob("*.whl")))
            body, kind = f"<html><body>{links}</body></html>".encode(), "text/html"
        else:
            body, kind = target.read_bytes(), "application/octet-stream"
        wanted = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if wanted:
            total, (first, last) = len(body), wanted.groups()
            start = int(first) if first else max(total - int(last), 0)
            stop = min(int(last), total - 1) if first and last else total - 1
            body = body[start:stop + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{stop}/{total}")
        else:
            self.send_response(200)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Index)
threading.Thread(target=server.serve_forever, daemon=True).start()


class P:
    def __init__(self, name, fmt=None, env=None):
        self.key = re.sub(r"\W+", "-", name)
        self.base = ROOT / self.key
        self.dir = self.base / "project"
        self.dir.mkdir(parents=True)
        self.fmt = fmt
        self.env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PIPENV_PIPFILE")}
        self.env.update(PIPENV_VENV_IN_PROJECT="1", PIPENV_IGNORE_VIRTUALENVS="1", PIPENV_NOSPIN="1",
                        PIPENV_CACHE_DIR=str(self.base / "cache"), PIP_DISABLE_PIP_VERSION_CHECK="1",
                        NO_COLOR="1", **(env or {}))

    def add(self, name, version, *requires, extras=()):
        write_wheel(self.base / "wheels" / re.sub(r"[-_.]+", "-", name).lower(), name, version,
                    requires=requires, extras=extras)

    def pipfile(self, packages, dev=(), extra=""):
        text = (f'[[source]]\nurl = "http://127.0.0.1:{server.server_port}/{self.key}"\n'
                'verify_ssl = false\nname = "local"\n\n[packages]\n' + "\n".join(packages)
                + "\n\n[dev-packages]\n" + "\n".join(dev) + "\n" + extra)
        if self.fmt:
            text += f'\n[pipenv]\nlock_format = "{self.fmt}"\n'
        (self.dir / "Pipfile").write_text(text)

    def run(self, *args, ok=True):
        r = subprocess.run([sys.executable, "-m", "pipenv", *args], cwd=self.dir, env=self.env,
                           text=True, capture_output=True, timeout=240)
        if ok and r.returncode:
            raise RuntimeError(f"setup {args}: {(r.stdout + r.stderr)[-600:]!r}")
        return r

    def lock(self, section="default"):
        path = self.dir / "Pipfile.lock"
        if path.exists():
            data = json.loads(path.read_text())[section]
            return " ".join(f"{k}{v.get('version', '')}" for k, v in sorted(data.items())) or "(none)"
        packages = tomllib.loads((self.dir / "pylock.toml").read_text())["packages"]
        return " ".join(sorted(f"{p['name']}=={p.get('version')}" for p in packages)) or "(none)"

    def uninstall(self, *names, args=(), section="default"):
        r = self.run("uninstall", *names, *args, ok=False)
        text = " ".join((r.stdout + r.stderr).split())
        note = " +warning" if "Could not resolve the locked versions" in text else ""
        note += " +traceback" if "Traceback" in text else ""
        if r.returncode == 2:
            note += " " + text[-160:]
        return f"exit {r.returncode}{note}; lock: {self.lock(section)}"

    def deploy(self, module):
        shutil.rmtree(self.dir / ".venv", ignore_errors=True)
        r = self.run("install", "--deploy", ok=False)
        i = self.run("run", "python", "-c", f"import {module}", ok=False)
        return f"; fresh deploy exit {r.returncode}, needed module {'MISSING' if i.returncode else 'imports'}"


def build_tools(p):
    target = p.base / "wheels" / "setuptools"
    subprocess.run([sys.executable, "-m", "pip", "download", "-q", "--no-deps", "-d", str(target), "setuptools"], check=True)


def std(p, middle=False):
    """keptleaf 1.0 needs shareddep, 2.0 does not; goneleaf has its own gonedep."""
    if middle:
        p.add("keptleaf", "1.0", "middep")
        p.add("middep", "1.0", "shareddep")
    else:
        p.add("keptleaf", "1.0", "shareddep")
    for name, *needs in (("shareddep",), ("goneleaf", "gonedep"), ("gonedep",)):
        p.add(name, "1.0", *needs)
    p.pipfile(['keptleaf = "*"', 'goneleaf = "*"'])


CASES = {}


def case(name, **kw):
    def deco(fn):
        CASES[name] = lambda: fn(P(name, **kw))
        return fn
    return deco


@case("locked version needs it, the newest does not")
def _(p):
    std(p); p.run("install"); p.add("keptleaf", "2.0")
    return p.uninstall("goneleaf") + p.deploy("shareddep")


@case("the same, through a middle package")
def _(p):
    std(p, middle=True); p.run("install"); p.add("keptleaf", "2.0")
    return p.uninstall("goneleaf") + p.deploy("shareddep")


@case("nothing newer in the index")
def _(p):
    std(p); p.run("install")
    return p.uninstall("goneleaf") + p.deploy("shareddep")


@case("a newer version that needs the same")
def _(p):
    std(p); p.run("install"); p.add("keptleaf", "2.0", "shareddep")
    return p.uninstall("goneleaf")


@case("Pipfile pins the locked version")
def _(p):
    std(p); p.pipfile(['keptleaf = "==1.0"', 'goneleaf = "*"']); p.run("install"); p.add("keptleaf", "2.0")
    return p.uninstall("goneleaf")


@case("uninstall the needed package itself")
def _(p):
    std(p); p.pipfile(['keptleaf = "*"', 'shareddep = "*"']); p.run("install"); p.add("keptleaf", "2.0")
    return p.uninstall("shareddep")


@case("uninstall the needed package itself, nothing newer")
def _(p):
    std(p); p.pipfile(['keptleaf = "*"', 'shareddep = "*"']); p.run("install")
    return p.uninstall("shareddep")


@case("two packages at once")
def _(p):
    std(p); p.add("otherleaf", "1.0", "otherdep"); p.add("otherdep", "1.0")
    p.pipfile(['keptleaf = "*"', 'goneleaf = "*"', 'otherleaf = "*"']); p.run("install"); p.add("keptleaf", "2.0")
    return p.uninstall("goneleaf", "otherleaf")


@case("the last package")
def _(p):
    std(p); p.pipfile(['goneleaf = "*"']); p.run("install"); p.add("goneleaf", "2.0")
    return p.uninstall("goneleaf")


@case("the removed packages need each other")
def _(p):
    std(p); p.add("goneleaf", "1.1", "gonedep"); p.add("gonedep", "1.1", "goneleaf")
    p.run("install"); p.add("keptleaf", "2.0")
    return p.uninstall("goneleaf")


@case("a package that is not in the Pipfile")
def _(p):
    std(p); p.run("install"); p.add("keptleaf", "2.0")
    return p.uninstall("nosuchleaf")


@case("dev package, --dev")
def _(p):
    std(p); p.pipfile([], dev=['keptleaf = "*"', 'goneleaf = "*"']); p.run("install", "--dev"); p.add("keptleaf", "2.0")
    return p.uninstall("goneleaf", args=("--dev",), section="develop")


@case("custom category")
def _(p):
    std(p); p.pipfile([], extra='\n[docs]\nkeptleaf = "*"\ngoneleaf = "*"\n')
    p.run("install", "--categories", "docs"); p.add("keptleaf", "2.0")
    return p.uninstall("goneleaf", args=("--categories", "docs"), section="docs")


@case("lock_format both", fmt="both")
def _(p):
    std(p); p.run("install"); p.add("keptleaf", "2.0")
    result = p.uninstall("goneleaf")
    (p.dir / "Pipfile.lock").unlink()
    return result + "; pylock: " + p.lock()


@case("lock_format pylock", fmt="pylock")
def _(p):
    std(p); p.run("install"); p.add("keptleaf", "2.0")
    return p.uninstall("goneleaf")


@case("resolver pure-python", env={"PIPENV_RESOLVER": "pure-python"})
def _(p):
    std(p); p.run("install"); p.add("keptleaf", "2.0")
    p.env["PIPENV_CACHE_DIR"] = str(p.base / "cache2")  # this resolver caches the index page
    return p.uninstall("goneleaf")


@case("names with dots and capitals")
def _(p):
    p.add("Kept.Leaf", "1.0", "Shared_Dep"); p.add("Shared_Dep", "1.0")
    p.add("Gone.Leaf", "1.0", "gonedep"); p.add("gonedep", "1.0")
    p.pipfile(['"Kept.Leaf" = "*"', '"Gone.Leaf" = "*"']); p.run("install"); p.add("Kept.Leaf", "2.0")
    return p.uninstall("gone.leaf")


@case("locked but not installed")
def _(p):
    std(p); p.run("lock"); p.add("keptleaf", "2.0")
    return p.uninstall("goneleaf")


@case("the environment has the newest version, the lock the old one")
def _(p):
    std(p); p.run("install"); p.add("keptleaf", "2.0")
    wheel = next((p.base / "wheels" / "keptleaf").glob("*2.0*"))
    p.run("run", "python", "-m", "pip", "install", "-q", "--no-deps", "--no-index", str(wheel))
    return p.uninstall("goneleaf")


@case("needed only on Windows, run on Linux")
def _(p):
    std(p); p.add("keptleaf", "1.1", "shareddep", "windep; sys_platform == 'win32'"); p.add("windep", "1.0")
    p.run("install"); before = p.lock(); p.add("keptleaf", "2.0")
    return "before: " + before + "; " + p.uninstall("goneleaf")


def extra(p):
    p.add("keptleaf", "1.0", "extradep; extra == 'e'", extras=["e"]); p.add("extradep", "1.0")
    p.add("goneleaf", "1.0", "keptleaf[e]")
    p.pipfile(['keptleaf = "*"', 'goneleaf = "*"']); p.run("install")


@case("an extra that only the removed package asked for, nothing newer")
def _(p):
    extra(p)
    return p.uninstall("goneleaf")


@case("an extra that only the removed package asked for, newer keptleaf")
def _(p):
    extra(p); p.add("keptleaf", "2.0", "extradep; extra == 'e'", extras=["e"])
    return p.uninstall("goneleaf")


def startup(p, code):
    std(p); p.run("install"); p.add("keptleaf", "2.0")
    site = next((p.dir / ".venv" / "lib").glob("python*/site-packages"))
    (site / "sitecustomize.py").write_text(code)
    return p.uninstall("goneleaf")


@case("an extra from the Pipfile needs it")
def _(p):
    std(p); p.add("keptleaf", "1.0", "shareddep; extra == 'x'", extras=["x"])
    p.pipfile(['keptleaf = {version = "*", extras = ["x"]}', 'goneleaf = "*"'])
    p.run("install"); p.add("keptleaf", "2.0", extras=["x"])
    return p.uninstall("goneleaf") + p.deploy("shareddep")


@case("--all-dev and a package at once, the dev group has it too")
def _(p):
    std(p); p.pipfile(['keptleaf = "*"', 'goneleaf = "*"'], dev=['shareddep = "*"'])
    p.run("install", "--dev"); p.add("keptleaf", "2.0")
    return p.uninstall("goneleaf", args=("--all-dev",))


@case("two levels, each with a newer version that needs nothing")
def _(p):
    std(p, middle=True); p.run("install"); p.add("keptleaf", "2.0"); p.add("middep", "2.0")
    return p.uninstall("goneleaf") + p.deploy("shareddep")


@case("the index no longer has the locked version")
def _(p):
    std(p); p.run("install"); p.add("keptleaf", "2.0")
    next((p.base / "wheels" / "keptleaf").glob("*1.0*")).unlink()
    return p.uninstall("goneleaf")


@case("the Pipfile was edited by hand and not locked")
def _(p):
    std(p); p.run("install"); p.add("keptleaf", "2.0"); p.pipfile(['keptleaf = "==2.0"', 'goneleaf = "*"'])
    return p.uninstall("goneleaf")


@case("a local editable package stays")
def _(p):
    std(p); build_tools(p); demo = p.dir / "demo"; demo.mkdir()
    (demo / "setup.py").write_text("from setuptools import setup\nsetup(name='demo', version='0.1', py_modules=[])\n")
    p.pipfile(['keptleaf = "*"', 'goneleaf = "*"', 'demo = {path = "./demo", editable = true}'])
    p.run("install"); p.add("keptleaf", "2.0")
    return p.uninstall("goneleaf")


@case("the newest middle package needs the removed one")
def _(p):
    std(p, middle=True); p.run("install"); p.add("keptleaf", "2.0"); p.add("middep", "2.0", "goneleaf")
    return p.uninstall("goneleaf")


@case("the Pipfile has only a local wheel and the removed package")
def _(p):
    std(p); wheel = write_wheel(p.dir, "demo", "1.0", requires=["keptleaf"])
    p.pipfile([f'demo = {{path = "./{wheel.name}"}}', 'goneleaf = "*"'])
    p.run("install"); p.add("keptleaf", "2.0")
    return p.uninstall("goneleaf") + p.deploy("shareddep")


@case("use_default_constraints = false")
def _(p):
    std(p, middle=True)
    p.pipfile(['keptleaf = "*"', 'goneleaf = "*"'], extra="\n[pipenv]\nuse_default_constraints = false\n")
    p.run("install"); p.add("keptleaf", "2.0"); p.add("middep", "2.0")
    return p.uninstall("goneleaf")


@case("a Git package whose branch moved on")
def _(p):
    std(p); build_tools(p); repo = p.base / "repo"; repo.mkdir()
    def commit(needs):
        (repo / "setup.py").write_text(f"from setuptools import setup\nsetup(name='demo', version='0.1', py_modules=[], install_requires={needs!r})\n")
        for args in (["init", "-q", "-b", "main"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    commit(["shareddep"])
    p.pipfile([f'demo = {{git = "file://{repo}", ref = "main"}}', 'goneleaf = "*"']); p.run("install"); commit([])
    return re.sub(r"[0-9a-f]{40}", "<sha>", p.uninstall("goneleaf"))


@case("a dependency from Git whose branch moved on")
def _(p):
    std(p); build_tools(p); repo = p.base / "repo"; repo.mkdir()
    def commit(needs):
        (repo / "setup.py").write_text(f"from setuptools import setup\nsetup(name='helper', version='0.1', py_modules=[], install_requires={needs!r})\n")
        for args in (["init", "-q", "-b", "main"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    commit(["shareddep"])
    p.add("keptleaf", "1.0", f"helper @ git+file://{repo}@main"); p.run("install"); commit([])
    return re.sub(r"[0-9a-f]{40}", "<sha>", p.uninstall("goneleaf"))


@case("only the newest version needs the removed package")
def _(p):
    std(p); p.run("install"); p.add("keptleaf", "2.0", "goneleaf", "shareddep")
    return p.uninstall("goneleaf")


@case("needed on this platform by the newest version only")
def _(p):
    std(p); p.add("keptleaf", "1.1", "shareddep", "colorama; sys_platform == 'win32'"); p.add("colorama", "1.0")
    p.pipfile(['keptleaf = "*"', 'goneleaf = "*"', 'colorama = "*"']); p.run("lock")  # as a lock made on Windows
    p.pipfile(['keptleaf = "*"', 'goneleaf = "*"']); p.add("keptleaf", "2.0", "colorama")
    return p.uninstall("goneleaf")


@case("dev package needs one that [packages] takes from a path")
def _(p):
    std(p); wheel = write_wheel(p.dir, "mylib", "1.0"); p.add("mylib", "1.0"); p.add("plugin", "1.0", "mylib")
    p.pipfile([f'mylib = {{path = "./{wheel.name}"}}'], dev=['plugin = "*"', 'goneleaf = "*"'])
    p.run("install", "--dev")
    return p.uninstall("goneleaf", args=("--dev",), section="develop")


@case("dev package needs one that [packages] takes from Git")
def _(p):
    std(p); build_tools(p); repo = p.base / "repo"; repo.mkdir()
    (repo / "setup.py").write_text("from setuptools import setup\nsetup(name='mylib', version='1.0', py_modules=[])\n")
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    p.add("mylib", "1.0"); p.add("plugin", "1.0", "mylib")
    p.pipfile([f'mylib = {{git = "file://{repo}", ref = "main"}}'], dev=['plugin = "*"', 'goneleaf = "*"'])
    p.run("install", "--dev")
    return p.uninstall("goneleaf", args=("--dev",), section="develop")


@case("dotted names, lock_format pylock", fmt="pylock")
def _(p):
    p.add("Kept.Leaf", "1.0", "Shared.Dep"); p.add("Shared.Dep", "1.0")
    p.add("goneleaf", "1.0", "gonedep"); p.add("gonedep", "1.0")
    p.pipfile(['"Kept.Leaf" = "*"', 'goneleaf = "*"']); p.run("install")
    return p.uninstall("goneleaf")


@case("startup code of the environment prints to stdout")
def _(p):
    return startup(p, "print('hello')\n")


@case("startup code of the environment prints to stderr")
def _(p):
    return startup(p, "import sys; print('hello', file=sys.stderr)\n")


@case("twenty kept packages, all with a newer version")
def _(p):
    names = [f"leaf{i:02}" for i in range(20)]
    for i, name in enumerate(names):
        p.add(name, "1.0", f"dep{i:02}"); p.add(f"dep{i:02}", "1.0")
    p.add("goneleaf", "1.0", "gonedep"); p.add("gonedep", "1.0")
    p.pipfile([f'{name} = "*"' for name in names] + ['goneleaf = "*"']); p.run("install")
    for name in names:
        p.add(name, "2.0")
    result = p.uninstall("goneleaf"); lock = result.split("lock: ")[1].split()
    count = [sum(x.startswith(kind) for x in lock) for kind in ("leaf", "dep", "gone")]
    return f"{result.split(';')[0]}; kept {count[0]}, what they need {count[1]}, gone {count[2]}"


def run(item):
    name, fn = item
    try:
        return name, fn()
    except Exception as exc:  # a broken setup must be visible, not silent
        return name, f"CASE ERROR {type(exc).__name__}: {str(exc)[:700]}"


with ThreadPoolExecutor(4) as pool:
    for name, result in pool.map(run, CASES.items()):
        line = f"{name}\t{result}".replace(str(ROOT), "<tmp>").replace(str(server.server_port), "<port>")
        print(line, flush=True)
