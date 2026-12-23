"""SQLite storage for a single local repository."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    commit_sha TEXT NOT NULL CHECK (
        length(commit_sha) = 40 AND commit_sha NOT GLOB '*[^0-9a-f]*'
    ),
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'passed', 'failed', 'timed_out', 'cancelled')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    started_at TEXT,
    finished_at TEXT,
    duration_ms INTEGER CHECK (duration_ms >= 0),
    exit_code INTEGER,
    stdout TEXT NOT NULL DEFAULT '',
    stderr TEXT NOT NULL DEFAULT '',
    retry_of INTEGER REFERENCES jobs(id),
    cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK(cancel_requested IN (0,1)),
    CHECK (status='cancelled' OR (status = 'queued') = (started_at IS NULL)),
    CHECK ((status IN ('queued', 'running')) = (finished_at IS NULL)),
    CHECK ((finished_at IS NULL) = (duration_ms IS NULL)),
    CHECK (finished_at IS NOT NULL OR
           (exit_code IS NULL AND stdout = '' AND stderr = '')),
    CHECK (status != 'passed' OR exit_code IS 0),
    CHECK (status != 'failed' OR exit_code IS NOT 0)
) STRICT;

CREATE TABLE IF NOT EXISTS retry_requests (
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    request_key TEXT NOT NULL, retry_id INTEGER UNIQUE NOT NULL REFERENCES jobs(id),
    PRIMARY KEY(job_id,request_key)
) STRICT;

CREATE TABLE IF NOT EXISTS deliveries (
    delivery_id TEXT PRIMARY KEY,
    payload_hash TEXT UNIQUE NOT NULL,
    job_id INTEGER UNIQUE NOT NULL REFERENCES jobs(id)
) STRICT;

CREATE TABLE IF NOT EXISTS leases (
    job_id INTEGER PRIMARY KEY REFERENCES jobs(id),
    owner TEXT UNIQUE NOT NULL, container TEXT UNIQUE NOT NULL,
    heartbeat INTEGER NOT NULL, recovering INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE TABLE IF NOT EXISTS live_logs (
    job_id INTEGER PRIMARY KEY REFERENCES jobs(id),
    stdout TEXT NOT NULL, stderr TEXT NOT NULL
) STRICT;
CREATE TRIGGER IF NOT EXISTS clear_logs AFTER UPDATE OF finished_at ON jobs
WHEN NEW.finished_at IS NOT NULL BEGIN
    DELETE FROM live_logs WHERE job_id=NEW.id;
END;
CREATE INDEX IF NOT EXISTS jobs_queue ON jobs(id) WHERE status = 'queued';
"""


@contextmanager
def connect(path: Path):
    """Commit successful writes, roll back exceptions, and always close."""
    db = sqlite3.connect(path, timeout=10)
    db.execute("PRAGMA foreign_keys=ON")
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def initialize(path: Path) -> None:
    with connect(path) as db:
        # SQLite cannot widen an existing CHECK constraint in place.
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("BEGIN IMMEDIATE")
        fields = {r[1] for r in db.execute("PRAGMA table_info(jobs)")}
        if fields and "retry_of" not in fields:
            triggers = db.execute(
                "SELECT sql FROM sqlite_master WHERE type='trigger' AND tbl_name='jobs'"
            ).fetchall()
            db.execute(
                _SCHEMA.split(";")[0].replace("EXISTS jobs (", "EXISTS jobs_new (")
            )
            db.execute(
                "INSERT INTO jobs_new (id,commit_sha,status,created_at,started_at,finished_at,duration_ms,exit_code,stdout,stderr) SELECT * FROM jobs"
            )
            db.execute("DROP TABLE jobs")
            db.execute("ALTER TABLE jobs_new RENAME TO jobs")
            for row in triggers:
                db.execute(row[0])
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("Invalid database references")
        db.commit()
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(_SCHEMA)
