"""Worker ownership and crash recovery. Only expired leases may be reclaimed."""

from contextlib import contextmanager
import re
import sqlite3
import subprocess
import threading
import uuid

from .database import connect
from .jobs import claim_next, finish_job, get_job
from .lifecycle import Status

TTL = 30
MAX_ACTIVE = 2


def acquire(path):
    owner = uuid.uuid4().hex
    name = "mini-ci-" + owner
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT count(*) FROM leases").fetchone()[0] >= MAX_ACTIVE:
            return None
        job = claim_next(db)
        if job is None:
            return None
        db.execute(
            "INSERT INTO leases(job_id,owner,container,heartbeat) VALUES(?,?,?,unixepoch())",
            (job.id, owner, name),
        )
        return job, owner, name


def renew(path, owner):
    with connect(path) as db:
        return (
            db.execute(
                "UPDATE leases SET heartbeat=unixepoch() WHERE owner=? AND recovering=0",
                (owner,),
            ).rowcount
            == 1
        )


@contextmanager
def heartbeat(path, owner):
    stop = threading.Event()

    def beat():
        while not stop.wait(3):
            try:
                if not renew(path, owner):
                    return
            except sqlite3.OperationalError:
                continue

    thread = threading.Thread(target=beat, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def remove_orphan(name):
    if not re.fullmatch("mini-ci-[a-f0-9]{32}", name):
        raise ValueError("Invalid runner container ID")
    proc = subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=10)
    if proc.returncode and b"No such container" not in proc.stderr:
        raise RuntimeError("Docker cleanup unavailable")


def complete(path, job_id, owner, result):
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute(
            "DELETE FROM leases WHERE job_id=? AND owner=? AND recovering=0",
            (job_id, owner),
        ).rowcount:
            return get_job(db, job_id)
        if get_job(db, job_id).cancel_requested:
            result.update(result=Status.CANCELLED, exit_code=None)
        return finish_job(db, job_id, **result)


def recover(path):
    """Fence a stale owner before calling Docker, never hold a write lock over I/O."""
    with connect(path) as db:
        row = db.execute(
            """UPDATE leases SET recovering=1,heartbeat=unixepoch()
        WHERE job_id=(SELECT job_id FROM leases WHERE heartbeat<unixepoch()-?
        ORDER BY heartbeat LIMIT 1) RETURNING *""",
            (TTL,),
        ).fetchone()
    if not row:
        return False
    try:
        remove_orphan(row["container"])
    except (OSError, subprocess.TimeoutExpired, RuntimeError):
        return False  # Retry after the recovery lease expires.
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        job_id = row["job_id"]
        if not db.execute(
            "DELETE FROM leases WHERE job_id=? AND recovering=1", (job_id,)
        ).rowcount:
            return False
        logs = db.execute(
            "SELECT stdout,stderr FROM live_logs WHERE job_id=?", (job_id,)
        ).fetchone()
        out, err = logs or ("", "")
        finish_job(
            db,
            job_id,
            Status.CANCELLED if get_job(db, job_id).cancel_requested else Status.FAILED,
            exit_code=None,
            duration_ms=0,
            stdout=out,
            stderr=("Worker heartbeat expired.\n" + err)
            .encode()[:65536]
            .decode(errors="ignore"),
        )
    return True
