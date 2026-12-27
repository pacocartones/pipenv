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
                f'<a href="/{parts[0]}/{parts[1]}/{w.name}#sha256={hashlib.sha256(w.read_bytes()).hexdigest()}"'
                + (' data-yanked="bad"' if (w.parent / (w.name + ".yanked")).exists() else "") + f'>{w.name}</a>'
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
        if self.command != "HEAD":
            self.wfile.write(body)

    do_HEAD = do_GET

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
        if r.returncode and "Traceback" not in text and r.returncode != 2:
            note += " " + text[-200:]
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



PURE = {"PIPENV_RESOLVER": "pure-python"}
UV = {"PIPENV_RESOLVER": "uv", "UV_NO_CACHE": "1", "UV_HTTP_RETRIES": "0"}


def fresh(p, name="cache2"):
    p.env["PIPENV_CACHE_DIR"] = str(p.base / name)  # the pure-Python resolver keeps the index page


def git_repo(p, name):
    build_tools(p); repo = p.base / name; repo.mkdir()
    def commit(needs):
        (repo / "setup.py").write_text(f"from setuptools import setup\nsetup(name='{name}', version='0.1', py_modules=[], install_requires={needs!r})\n")
        for args in (["init", "-q", "-b", "main"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    return repo, commit


def both(p, args=(), section="default"):
    return f"before: {p.lock(section)}; " + p.uninstall("goneleaf", args=args, section=section)


@case("a Pipfile entry for Windows only, lock made without the marker, nothing newer")
def _(p):
    std(p); p.add("winleaf", "1.0", "windep"); p.add("windep", "1.0")
    p.pipfile(['keptleaf = "*"', 'goneleaf = "*"', 'winleaf = "*"']); p.run("lock")
    p.pipfile(['keptleaf = "*"', 'goneleaf = "*"', """winleaf = {version = "*", sys_platform = "== 'win32'"}"""])
    return both(p)


@case("a Pipfile entry for Windows only, lock made without the marker, newer keptleaf")
def _(p):
    std(p); p.add("winleaf", "1.0", "windep"); p.add("windep", "1.0")
    p.pipfile(['keptleaf = "*"', 'goneleaf = "*"', 'winleaf = "*"']); p.run("lock"); p.add("keptleaf", "2.0")
    p.pipfile(['keptleaf = "*"', 'goneleaf = "*"', """winleaf = {version = "*", sys_platform = "== 'win32'"}"""])
    return both(p)


def windows_lock(p):
    std(p); p.add("keptleaf", "1.1", "shareddep", "colorama; sys_platform == 'win32'"); p.add("colorama", "1.0")
    p.pipfile(['keptleaf = "*"', 'goneleaf = "*"', 'colorama = "*"']); p.run("lock")
    p.pipfile(['keptleaf = "*"', 'goneleaf = "*"'])


@case("a lock made on Windows, the dependency is for Windows, nothing newer")
def _(p):
    windows_lock(p)
    return both(p)


@case("a lock made on Windows, the dependency is for Windows, newer keptleaf")
def _(p):
    windows_lock(p); p.add("keptleaf", "2.0", "shareddep")
    return both(p)


for label, env in (("pip", {}), ("pure-python", PURE), ("uv", UV)):
    def _(p):
        std(p, middle=True); p.run("install"); p.add("keptleaf", "2.0"); p.add("middep", "2.0", "goneleaf"); fresh(p)
        return both(p) + p.deploy("shareddep")
    case(f"{label}: middle package, the newest one needs the removed package", env=env)(_)

    def _(p):
        std(p); p.run("install"); fresh(p)
        return both(p)
    case(f"{label}: nothing newer", env=env)(_)

    def _(p):
        std(p); p.run("install"); p.add("keptleaf", "2.0"); fresh(p)
        next((p.base / "wheels" / "keptleaf").glob("*1.0*")).unlink()
        return both(p)
    case(f"{label}: the index no longer has the locked version", env=env)(_)

    def _(p):
        std(p); p.run("install"); p.add("keptleaf", "2.0"); fresh(p)
        old = next((p.base / "wheels" / "keptleaf").glob("*1.0*")); Path(str(old) + ".yanked").touch()
        return both(p)
    case(f"{label}: the locked version was yanked", env=env)(_)

    def _(p):
        std(p, middle=True); p.add("middep", "2.0b1", "shareddep", "betadep"); p.add("betadep", "1.0")
        p.run("install", "--pre"); p.add("keptleaf", "2.0"); fresh(p)
        return both(p)
    case(f"{label}: locked with --pre, uninstall without it", env=env)(_)

    def _(p):
        std(p); p.add("keptleaf", "1.0", "other[x]"); p.add("other", "1.0", "shareddep; extra == 'x'", extras=["x"])
        p.run("install"); p.add("keptleaf", "2.0"); p.add("other", "2.0", extras=["x"]); fresh(p)
        return both(p)
    case(f"{label}: an extra asked for by the locked version", env=env)(_)

    def _(p):
        std(p); p.pipfile(['shareddep = "*"'], dev=['keptleaf = "*"', 'goneleaf = "*"'])
        p.add("keptleaf", "1.0", "shareddep", "devdep"); p.add("devdep", "1.0")
        p.run("install", "--dev"); p.add("keptleaf", "2.0"); p.add("shareddep", "2.0"); fresh(p)
        return both(p, args=("--dev",), section="develop") + "; default: " + p.lock()
    case(f"{label}: --dev, a dependency shared with [packages]", env=env)(_)

    def _(p):
        std(p); repo, commit = git_repo(p, "demo"); commit(["shareddep"])
        p.pipfile([f'demo = {{git = "file://{repo}", ref = "main"}}', 'goneleaf = "*"', 'keptleaf = "*"'])
        p.run("install"); commit([]); p.add("keptleaf", "2.0"); fresh(p)
        return re.sub(r"[0-9a-f]{40}", "<sha>", both(p))
    case(f"{label}: a Git package whose branch moved on", env=env)(_)

    def _(p):
        std(p); p.run("install"); p.pipfile(['keptleaf = "*"', 'goneleaf = "*"', 'newleaf = "*"'])
        p.add("newleaf", "1.0", "shareddep>=2"); p.add("shareddep", "2.0"); p.add("keptleaf", "2.0"); fresh(p)
        return both(p)
    case(f"{label}: a Pipfile line added by hand that the lock cannot satisfy", env=env)(_)

    def _(p):
        std(p); p.pipfile(['keptleaf = "*"', 'goneleaf = "*"'], dev=['keptleaf = "*"', 'goneleaf = "*"'])
        p.run("install", "--dev"); p.add("keptleaf", "2.0"); fresh(p)
        return both(p, args=("--categories", "packages dev-packages")) + "; develop: " + p.lock("develop")
    case(f"{label}: two categories in one command", env=env)(_)

    def _(p):
        std(p); p.add("devleaf", "1.0", "devdep"); p.add("devdep", "1.0"); out = []
        p.pipfile(['keptleaf = "*"', 'goneleaf = "*"'], dev=['devleaf = "*"', 'shareddep = "*"'])
        p.run("lock"); out.append(p.lock() + " | " + p.lock("develop"))
        p.add("keptleaf", "2.0"); p.add("shareddep", "2.0"); p.add("devleaf", "2.0"); fresh(p)
        for args in (("upgrade", "keptleaf"), ("update", "--dev"), ("lock",)):
            r = p.run(*args, ok=False)
            out.append(f"{args[0]} exit {r.returncode}: {p.lock()} | {p.lock('develop')}")
        return "; ".join(out)
    case(f"{label}: lock, upgrade, update --dev, lock", env=env)(_)

    def _(p):
        std(p); p.run("install"); pip, lock = (p.dir / "Pipfile").read_text(), (p.dir / "Pipfile.lock").read_text()
        shutil.rmtree(p.base / "wheels"); fresh(p)
        r = p.run("uninstall", "goneleaf", ok=False)
        same = pip == (p.dir / "Pipfile").read_text() and lock == (p.dir / "Pipfile.lock").read_text()
        return f"exit {'0' if not r.returncode else 'not 0'}; files {'unchanged' if same else 'CHANGED'}"
    case(f"{label}: the index is gone", env=env)(_)


@case("resolver in the parent process", env={"PIPENV_RESOLVER_PARENT_PYTHON": "1"})
def _(p):
    std(p); p.run("install"); p.add("keptleaf", "2.0")
    return both(p)


@case("a Pipfile entry with the URL of a wheel")
def _(p):
    std(p); p.add("demo", "1.0", "keptleaf")
    url = f"http://127.0.0.1:{server.server_port}/{p.key}/demo/" + next((p.base / "wheels" / "demo").glob("*.whl")).name
    p.pipfile([f'demo = {{file = "{url}"}}', 'goneleaf = "*"']); p.run("install"); p.add("keptleaf", "2.0")
    return both(p)


@case("--all leaves both files")
def _(p):
    std(p); p.run("install"); p.add("keptleaf", "2.0"); r = p.run("uninstall", "--all", ok=False)
    return f"exit {r.returncode}; lock: {p.lock()}"


@case("--skip-lock")
def _(p):
    std(p); p.run("install"); p.add("keptleaf", "2.0")
    return p.uninstall("goneleaf", args=("--skip-lock",))


@case("a project with pyproject.toml and no Pipfile")
def _(p):
    std(p); (p.dir / "Pipfile").unlink()
    (p.dir / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "1"\ndependencies = ["keptleaf", "goneleaf"]\n')
    r = p.run("uninstall", "goneleaf", ok=False); text = " ".join((r.stdout + r.stderr).split())
    return f"exit {r.returncode}; {sorted(x.name for x in p.dir.iterdir() if x.name != '.venv')}; {text[-160:]}"


for kind, dev in (("direct", ['lib = "*"', 'goneleaf = "*"']), ("through plugin", ['plugin = "*"', 'goneleaf = "*"'])):
    def _(p, dev=dev):
        std(p); repo, commit = git_repo(p, "lib"); commit(["needed"]); p.add("needed", "1.0")
        p.add("lib", "1.0", "needed"); p.add("plugin", "1.0", "lib")
        p.pipfile([f'lib = {{git = "file://{repo}", ref = "main"}}'], dev=dev); p.run("install", "--dev"); p.add("lib", "2.0")
        out = both(p, args=("--dev",), section="develop") + "; default: " + p.lock()
        shutil.rmtree(p.dir / ".venv")
        r = p.run("sync", "--dev", ok=False); i = p.run("run", "python", "-c", "import needed", ok=False)
        return out + f"; fresh sync --dev exit {r.returncode}, needed module {'MISSING' if i.returncode else 'imports'}"
    case(f"group: [packages] takes lib from Git, dev has it {kind} from the index, newer lib", env={})(_)


def run(item):
    name, fn = item
    try:
        return name, fn()
    except Exception as exc:  # a broken setup must be visible, not silent
        return name, f"CASE ERROR {type(exc).__name__}: {str(exc)[:700]}"


with ThreadPoolExecutor(4) as pool:
    for name, result in pool.map(run, [c for c in CASES.items() if c[0].startswith("group: ")]):
        line = f"{name}\t{result}".replace(str(ROOT), "<tmp>").replace(str(server.server_port), "<port>")
        print(line, flush=True)
