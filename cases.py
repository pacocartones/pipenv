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
L = "pipenv/utils/lockfile.py"
R = "            restore_project_files(project, pipfile_snapshot, lock_snapshots)\n        raise\n\n\ndef do_install("
mutants("tests/unit/test_upgrade_rollback.py", [
    ("none (control)", I, "@contextmanager\n", "@contextmanager\n"),
    ("except Exception", I, "    except BaseException as error:\n        if isinstance", "    except Exception as error:\n        if isinstance"),
    ("undoes a failed lock write", I, "        if isinstance(error, SystemExit) and isinstance(error.__context__, PylockError):\n            raise\n", ""),
    ("keeps the files on any error over a PylockError", I, "isinstance(error, SystemExit) and ", ""),
    ("keeps the files on any exit", I, " and isinstance(error.__context__, PylockError)", ""),
    ("no lock snapshots", I, "            if not project.lockfile.written:\n", "            if True:\n"),
    ("a foreign lock is put back", I, "            if not project.lockfile.written:\n", "            if False:\n"),
    ("keeps a lock that it created", I, R, R.replace("lock_snapshots)", "{p: c for p, c in lock_snapshots.items() if c})", 1)),
    ("the lock write is not noted", L, "        self.written = True\n", ""),
    ("no warning", I, "            _LOGGER.warning(\n                \"The Pipfile was edited", "            _LOGGER.debug(\n                \"The Pipfile was edited"),
    ("restores over an edit", I, "        if edited:\n", "        if False:\n"),
    ("puts the lock back beside an edit", I, "            project.pipfile.keeps_edit = True\n", "            project.pipfile.keeps_edit = True\n            restore_project_files(project, project.pipfile.snapshot(), lock_snapshots)\n"),
    ("a failed look stops the rollback", I, "        with suppress(OSError):\n            edited", "        with suppress(ZeroDivisionError):\n            edited"),
    ("install restores over a kept edit", I, "restore_pipfile and project.pipfile.keeps_edit is not True", "restore_pipfile"),
    ("own writes are not known", P, "            if known:\n                self._known_content = self._read_bytes()\n", "            pass\n"),
    ("a half write is not known", P, "        finally:\n            # A write", "        except ZeroDivisionError:\n            raise\n        else:\n            # A write"),
    ("an edit before the write is taken as known", P, "known = is_pipfile and not self.edited_since_snapshot()", "known = is_pipfile"),
    ("an unchanged Pipfile is written", P, "            if self._read_bytes() == content:\n                return\n", "            pass\n"),
    ("update guards always", U, "        if changes_pipfile and not outdated\n        else nullcontext()\n", ""),
    ("update forgets editables", U, "(packages or editable) and (sel.index", "packages and (sel.index"),
    ("update forgets --index", U, "(sel.index or not policy.lock_only)", "(not policy.lock_only)"),
    ("update restores for --index alone", U, "(packages or editable) and (sel.index or not policy.lock_only)", "sel.index or ((packages or editable) and not policy.lock_only)"),
    ("update forgets --lock-only", U, " and (sel.index or not policy.lock_only)", ""),
    ("upgrade guards always", C, " if changes_pipfile else nullcontext():", ":"),
    ("upgrade forgets --index", C, "state.index or (named", "(named"),
    ("upgrade forgets editables", C, "installstate.packages or installstate.editables", "installstate.packages"),
    ("upgrade forgets --lock-only", C, "(named and not installstate.lock_only)", "named"),
    ("the last sync is guarded", U, "                )\n\n    if not outdated:\n", "                )\n                do_sync(project, sync_ctx)\n\n    if not outdated and not changes_pipfile:\n"),
    ("update: snapshot after the setup", U, "    changes_pipfile = (packages", "    ensure_project(project)\n    changes_pipfile = (packages"),
    ("upgrade: snapshot after the setup", C, "    named = installstate.packages", "    ensure_project(state.project)\n    named = installstate.packages"),
])
