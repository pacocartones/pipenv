"""One mutant per new line that decides something; prints which tests notice it."""
import re, shutil, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

U, R, B = "pipenv/routines/uninstall.py", "pipenv/utils/resolver.py", "pipenv/resolver/backends/pure_python.py"
MUTANTS = [
    ("no mutation", U, "", ""),
    ("ignore the version", U, '("version", "ref") if', '("ref",) if'),
    ("ignore the commit", U, '("version", "ref") if', '("version",) if'),
    ("dict guard removed", U, " if isinstance(entry, dict) else ()", ""),
    ("lock and resolver names not normalised", U, "pins[canonicalize_name(name)] = pin", "pins[name] = pin"),
    ("Pipfile name not normalised", U, "locked.get(canonicalize_name(name))", "locked.get(name)"),
    ("Pipfile options dropped from the pin", U, "**(entry if isinstance(entry, dict) else {}), ", ""),
    ("entries not pinned", U, "resolve(_pin_to_lock(packages, locked), ", "resolve(packages, "),
    ("lock not given as constraints", U, ", resolved_default_deps=section)", ")"),
    ("always resolve twice", U, "    if _pins_differ(newest, locked):", "    if True:"),
    ("second result not checked", U, "if pinned is None or _pins_differ(pinned, locked, ignore=direct):", "if pinned is None:"),
    ("second result checked for Pipfile entries too", U, ", ignore=direct)", ")"),
    ("ResolutionFailure not caught", U, "(exceptions.PipenvException, RuntimeError)", "RuntimeError"),
    ("RuntimeError not caught", U, "(exceptions.PipenvException, RuntimeError)", "exceptions.PipenvException"),
    ("fallback drops everything unused", U, "needed |= locked.keys() - named", "pass"),
    ("fallback drops a named package still needed", U, "needed |= locked.keys() - named", "needed = locked.keys() - named"),
    ("newest only: everything goes", U, "pinned.keys() | (needed - named)", "pinned.keys()"),
    ("newest only: named stays", U, "pinned.keys() | (needed - named)", "pinned.keys() | needed"),
    ("compare keys that one side lacks", U, "resolved[name].get(key, value) != value", "resolved[name].get(key) != value"),
    ("fallback name not normalised", U, "named = {canonicalize_name(name) for name in named}", "named = set(named)"),
    ("last comparison not normalised", U, "if canonicalize_name(dep) not in needed", "if dep not in needed"),
    ("cache key without the constraints", R, "    if resolved_default_deps is not None:\n        key_components", "    if False:\n        key_components"),
    ("pip: constraints not for the default category", R, "return self.resolved_default_deps is not None or (", "return ("),
    ("pure-python: constraints not for the default category", B, "        if request.resolved_default_deps is not None:\n            pins", '        if category != "packages" and request.resolved_default_deps is not None:\n            pins'),
]
TESTS = ["tests/unit/test_uninstall_rollback.py", "tests/integration/test_uninstall.py",
         "-k", "test_uninstall_rollback or keeps_what_the_locked"]


def run(mutant):
    name, file, old, new = mutant
    root = Path(tempfile.mkdtemp()) / "repo"
    shutil.copytree(".", root, symlinks=True, ignore=shutil.ignore_patterns(".git", "docs", ".venv"))
    source = (root / file).read_text()
    if old and source.count(old) != 1:
        return name, f"not applicable here ({source.count(old)} matches)"
    if old:
        (root / file).write_text(source.replace(old, new))
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *TESTS], cwd=root,
                       env={**__import__("os").environ, "PYTHONPATH": str(root)}, text=True, capture_output=True)
    failed = sorted(set(re.findall(r"^(?:FAILED|ERROR) \S+::(\S+)", r.stdout, re.M)))
    where = subprocess.run([sys.executable, "-c", "import pipenv; print(pipenv.__file__)"], cwd=root,
                           env={**__import__("os").environ, "PYTHONPATH": str(root)}, text=True, capture_output=True).stdout
    used = "" if str(root) in where else " (WRONG COPY)"
    return name, (f"{len(failed)} fail: " + ", ".join(failed[:4]) if failed else f"SURVIVES, exit {r.returncode}") + used


with ThreadPoolExecutor(4) as pool:
    for name, result in pool.map(run, MUTANTS):
        print(f"{name}\t{result}", flush=True)
