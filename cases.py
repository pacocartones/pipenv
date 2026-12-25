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
