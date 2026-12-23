"""Fixed local fixtures. Demo IDs identify file contents, not Git commits."""

from hashlib import sha256
from pathlib import Path
from .jobs import create_job


def fixtures():
    root = Path(__file__).resolve().parent.parent / "demo"
    source = (root / "calculator.py").read_text()
    test = (root / "test_calculator.py").read_text()
    return {
        sha256((code + test).encode()).hexdigest()[:40]: {
            "calculator.py": code,
            "test_calculator.py": test,
        }
        for code in (source.replace("return a + b", "return a - b"), source)
    }


def seed(db):
    db.execute("BEGIN IMMEDIATE")
    if not db.execute("SELECT 1 FROM jobs LIMIT 1").fetchone():
        for sha in fixtures():
            create_job(db, sha)


def materialize(sha, root):
    for name, body in fixtures()[sha].items():
        (root / name).write_text(body)
