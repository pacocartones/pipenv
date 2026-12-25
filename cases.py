import os, subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent
print("probe\tstarted", flush=True)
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
            res = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", test], cwd=ROOT, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPYCACHEPREFIX": "/tmp/none" + str(len(name))+name[:3].replace(" ","_")}, text=True, capture_output=True, timeout=200)
        finally:
            file.write_text(text)
        failed = sorted({l.split("::")[1].split(" - ")[0] for l in res.stdout.splitlines() if l.startswith("FAILED")})
        print(f"mutant: {name}\texit={res.returncode} failed={','.join(failed)}", flush=True)

U, C, I = "pipenv/routines/update.py", "pipenv/cli/command.py", "pipenv/routines/install.py"
P = "pipenv/utils/pipfile.py"
SNAP = "    lock_snapshots = snapshot_locks(project)\n    try:\n        yield"
mutants("tests/unit/test_upgrade_rollback.py", [
    ("none (control)", I, "@contextmanager\n", "@contextmanager\n"),
    ("except Exception", I, "    except BaseException:\n        edited", "    except Exception:\n        edited"),
    ("no lock snapshots", I, SNAP, SNAP.replace("snapshot_locks(project)", "{}")),
    ("keeps a lock that it created", I, SNAP, SNAP.replace("snapshot_locks(project)", "{p: c for p, c in snapshot_locks(project).items() if c}")),
    ("restores over an edit", I, "        if edited:\n", "        if False:\n"),
    ("never restores", I, "        if edited:\n", "        if True:\n"),
    ("a failed look stops the rollback", I, "        with suppress(OSError):\n            edited", "        with suppress(ZeroDivisionError):\n            edited"),
    ("install restores over a kept edit", I, "restore_pipfile and project.pipfile.keeps_edit is not True", "restore_pipfile"),
    ("own writes are not known", P, "            if known:\n                self._known_content = self._read_bytes()\n", "            pass\n"),
    ("a half write is not known", P, "        finally:\n            # A write", "        except ZeroDivisionError:\n            raise\n        else:\n            # A write"),
    ("an edit before the write is taken as known", P, "known = is_pipfile and not self.edited_since_snapshot()", "known = is_pipfile"),
    ("the last sync is guarded", U, "                )\n\n    if not outdated:\n        # Finally", "                )\n                do_sync(project, sync_ctx)\n\n    if not outdated and not packages:\n        # Finally"),
    ("update: snapshot after the setup", U, "    with restore_files_on_failure(project):\n", "    ensure_project(project)\n    with restore_files_on_failure(project):\n"),
    ("upgrade: snapshot after the setup", C, "    with restore_files_on_failure(state.project):\n", "    ensure_project(state.project)\n    with restore_files_on_failure(state.project):\n"),
])
