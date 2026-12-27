"""Every case: one lock, one wheelhouse, `pipenv verify --artifacts` with and without --strict."""
import concurrent.futures as cf
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = os.getcwd()
sys.path.insert(0, ROOT)
from pipenv.vendor import tomlkit  # noqa: E402

DATA = b"demo wheel"
OTHER = b"other bytes"
ANY = "demo-1.0-py3-none-any.whl"
WIN = "demo-1.0-cp313-cp313-win_amd64.whl"
SD = "demo-1.0.tar.gz"
URL = "https://files.example.com/"


def sha(data=DATA, algo="sha256"):
    return hashlib.new(algo, data).hexdigest()


H = {"sha256": sha()}
HL = [f"sha256:{sha()}"]
IDX = "https://pypi.org/simple"


def whl(name=ANY, hashes=H, **kw):
    out = {"name": name, "url": URL + (name or "")}
    if hashes is not None:
        out["hashes"] = hashes
    out.update(kw)
    return {k: v for k, v in out.items() if v is not None}


def pkg(wheels=None, **kw):
    out = {"name": "demo", "version": "1.0", "index": IDX}
    if wheels is not None:
        out["wheels"] = wheels
    out.update(kw)
    return {k: v for k, v in out.items() if v is not None}


def py(*packages, **top):
    doc = {"lock-version": "1.0", "created-by": "test", "default-groups": ["default"]}
    doc.update(top)
    doc["packages"] = list(packages)
    return "pylock.toml", tomlkit.dumps({k: v for k, v in doc.items() if v is not None})


def pf(default=None, **top):
    lock = {"_meta": {"sources": [{"name": "pypi", "url": IDX, "verify_ssl": True}]}}
    if default is not None:
        lock["default"] = default
    lock.update(top)
    return "Pipfile.lock", json.dumps(lock)


def e(**kw):
    out = {"version": "==1.0", "hashes": HL}
    out.update(kw)
    return {k: v for k, v in out.items() if v is not None}


GOOD = {ANY: DATA}
NONE = {}
OK2 = pkg([whl()])
C = [
    # --- Pipfile.lock
    ("P01 good wheel", pf({"demo": e()}), GOOD),
    ("P02 no file", pf({"demo": e()}), NONE),
    ("P03 wrong bytes", pf({"demo": e()}), {ANY: OTHER}),
    ("P04 no hashes key", pf({"demo": e(hashes=None)}), GOOD),
    ("P05 hashes []", pf({"demo": e(hashes=[])}), GOOD),
    ("P07 only the sdist is there", pf({"demo": e()}), {SD: DATA}),
    ("P08 only a Windows wheel is there", pf({"demo": e()}), {WIN: DATA}),
    ("P09 file that is no distribution", pf({"demo": e()}), {"notes.txt": DATA}),
    ("P10 sdist and good wheel", pf({"demo": e(hashes=HL + [f"sha256:{sha(OTHER)}"])}), {ANY: DATA, SD: OTHER}),
    ("P11 no version", pf({"demo": e(version=None)}), GOOD),
    ("P12 version *, no hashes", pf({"demo": {"version": "*"}}), GOOD),
    ("P13 git, full commit", pf({"demo": {"git": "https://example.com/d.git", "ref": "a" * 40}}), NONE),
    ("P14 git, branch", pf({"demo": {"git": "https://example.com/d.git", "ref": "main"}}), NONE),
    ("P15 path", pf({"demo": {"path": "./demo"}}), NONE),
    ("P16 editable", pf({"demo": {"path": ".", "editable": True}}), NONE),
    ("P18 marker not evaluable", pf({"demo": e(markers="nonsense ==")}), NONE),
    ("P26 other spelling of the name", pf({"De_Mo.X": e()}), {"de_mo_x-1.0-py3-none-any.whl": DATA}),
    ("P27 md5 only", pf({"demo": e(hashes=[f"md5:{sha(DATA, 'md5')}"])}), GOOD),
    ("P28 two packages, one absent", pf({"demo": e(), "gone": e(hashes=[f"sha256:{sha(OTHER)}"])}), GOOD),
    # --- pylock.toml
    ("T01 good wheel", py(OK2), GOOD),
    ("T02 no file", py(OK2), NONE),
    ("T03 wrong bytes", py(OK2), {ANY: OTHER}),
    ("T04 no hashes key", py(pkg([whl(hashes=None)])), GOOD),
    ("T05 hashes {}", py(pkg([whl(hashes={})])), GOOD),
    ("T06 md5 only", py(pkg([whl(hashes={"md5": sha(DATA, "md5")})])), GOOD),
    ("T07 sha256 and wrong sha512", py(pkg([whl(hashes={**H, "sha512": sha(OTHER, "sha512")})])), GOOD),
    ("T08 sdist only", py(pkg(sdist=whl(SD))), {SD: DATA}),
    ("T09 no wheels, no sdist", py(pkg()), NONE),
    ("T10 no version", py(pkg([whl()], version=None)), GOOD),
    ("T11 wheel absent, sdist without hashes", py(pkg([whl()], sdist=whl(SD, None))), NONE),
    ("T14 wheel absent, Windows wheel without hashes", py(pkg([whl(), whl(WIN, None)])), NONE),
    ("T15 no name, good wheel", py(pkg([whl(None, url=URL + ANY)])), GOOD),
    ("T16 no name, only the sdist is there", py(pkg([whl(None, url=URL + ANY)], sdist={"url": URL + SD, "hashes": {"sha256": sha(OTHER)}})), {SD: OTHER}),
    ("T17 no name, only the Windows wheel is there", py(pkg([whl(None, url=URL + ANY), whl(None, {"sha256": sha(OTHER)}, url=URL + WIN)])), {WIN: OTHER}),
    ("T18 no name, good bytes, wrong file name", py(pkg([whl(None, url=URL + ANY)])), {"demo-1.0-py2.py3-none-any.whl": DATA}),
    ("T19 no name, one wheel wrong", py(pkg([whl(None, url=URL + ANY), whl(None, {"sha256": sha(OTHER)}, url=URL + WIN)])), {ANY: DATA, WIN: b"bad"}),
    ("T20 Windows wheel named, good wheel not, none there", py(pkg([whl(None, url=URL + ANY), whl(WIN)])), NONE),
    ("T21 no name, path", py(pkg([{"path": "wheels/" + ANY, "hashes": H}])), GOOD),
    ("T22 no name, escaped URL", py(pkg([{"url": URL + "demo-1.0%2Bcpu-py3-none-any.whl", "hashes": H}], version="1.0+cpu")), {"demo-1.0+cpu-py3-none-any.whl": DATA}),
    ("T25 entry 1.0.0, wheel 1.0", py(pkg([whl()], version="1.0.0")), GOOD),
    ("T26 Windows wheels only", py(pkg([whl(WIN)])), NONE),
    ("T27 git, full commit", py(pkg(index=None, vcs={"type": "git", "url": "https://example.com/d.git", "commit-id": "a" * 40})), NONE),
    ("T28 git, branch", py(pkg(index=None, vcs={"type": "git", "url": "https://example.com/d.git", "commit-id": "main"})), NONE),
    ("T29 directory", py(pkg(index=None, version=None, directory={"path": "demo"})), NONE),
    ("T30 directory, editable", py(pkg(index=None, version=None, directory={"path": "demo", "editable": True})), NONE),
    ("T34 marker not evaluable", py(pkg([whl()], marker="nonsense ==")), NONE),
    ("T36 extra asked", py(pkg([whl()], marker="'x' in extras"), extras=["x"]), NONE, "--extras", "x"),
    ("T40 only a dev package, --all-groups", py(pkg([whl()], marker="'dev' in dependency_groups"), **{"dependency-groups": ["dev"]}), NONE, "--all-groups"),
    ("T49 wrong size", py(pkg([whl(size=1)])), GOOD),
    ("T50 good wheel absent, md5 on a second one", py(pkg([whl(), whl("demo-1.0-py2.py3-none-any.whl", {"md5": "ab"})])), NONE),
    ("T52 wheelhouse has an unlocked wheel", py(OK2), {ANY: DATA, "new-1.0-py3-none-any.whl": OTHER}),
]


def run(args, cwd, strict):
    env = {**os.environ, "PYTHONPATH": ROOT, "PIPENV_NOSPIN": "1", "COLUMNS": "400", "NO_COLOR": "1",
           "PIPENV_IGNORE_VIRTUALENVS": "1", "WORKON_HOME": str(Path(cwd) / "venvs")}
    r = subprocess.run([sys.executable, "-m", "pipenv", "verify", *args, *(["--strict"] if strict else [])],
                       cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
    lines = [x.strip() for x in (r.stderr + r.stdout).splitlines() if x.strip()]
    if any("Traceback" in x for x in lines):
        lines = ["TRACEBACK", lines[-1]]
    return f"exit {r.returncode}: " + " / ".join(lines)


def one(case):
    name, (lock_name, text), files, *extra = case
    with tempfile.TemporaryDirectory() as tmp:
        lock, house = Path(tmp, lock_name), Path(tmp, "wheels")
        lock.write_text(text, encoding="utf-8")
        house.mkdir()
        for file, data in files.items():
            (house / file).write_bytes(data)
        args = ["--artifacts", str(house), "--lockfile", str(lock), *extra]
        return [(name, run(args, tmp, False)), (name + " --strict", run(args, tmp, True))]


jobs = [lambda c=c: one(c) for c in C]
with cf.ThreadPoolExecutor(8) as pool:
    for rows in pool.map(lambda job: job(), jobs):
        for case, result in rows:
            print(f"{case}\t{result}")
