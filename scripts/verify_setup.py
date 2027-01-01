"""Check local development prerequisites without changing project data."""
import importlib.metadata
import pathlib
import re
import sqlite3
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]

def main():
    checks = []
    checks.append(("Python 3.11+", sys.version_info >= (3, 11), "Install Python 3.11 or newer."))
    requirements = (ROOT / "backend/requirements-test.txt").read_text().splitlines()
    runtime = (ROOT / "backend/requirements.txt").read_text().splitlines()
    missing = []
    for line in runtime + requirements:
        if not line.strip() or line.lstrip().startswith(("#", "-")):
            continue
        match = re.match(r"^([A-Za-z0-9_-]+)", line.strip())
        if not match:
            continue
        name = match.group(1)
        try:
            importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            missing.append(name)
    checks.append(("Python packages", not missing, "Run pip install -r requirements.txt. Missing: " + ", ".join(missing)))
    try:
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE setup_check (id INTEGER PRIMARY KEY)")
        db_ok = True
    except sqlite3.Error:
        db_ok = False
    checks.append(("SQLite", db_ok, "Install Python with SQLite support."))
    checks.append(("Frontend files", all((ROOT / "frontend" / f).is_file() for f in ("index.html", "discover.html")), "Restore the frontend directory."))
    checks.append(("Test configuration", (ROOT / "pytest.ini").is_file() and (ROOT / "backend/tests").is_dir(), "Restore pytest.ini and backend/tests."))
    for name, ok, help_text in checks:
        print(f"{'PASS' if ok else 'FAIL'} {name}" + ("" if ok else f": {help_text}"))
    return 0 if all(ok for _, ok, _ in checks) else 1

if __name__ == "__main__":
    raise SystemExit(main())
