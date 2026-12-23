import sqlite3
import time
from .stream import publish
from .config import settings
from .database import initialize, connect
from .executor import execute, CleanupPending
from .leases import acquire, complete, heartbeat, recover, renew
from .lifecycle import Status


def run_once(cfg):
    if not cfg.enabled:
        raise ValueError("Set CI_REPO and CI_BRANCHES first")
    recover(cfg.db)
    claim = acquire(cfg.db)
    if not claim:
        return None
    job, owner, name = claim

    def stopped():
        with connect(cfg.db) as db:
            return not db.execute(
                """SELECT 1 FROM jobs JOIN leases ON id=job_id
                WHERE owner=? AND recovering=0 AND cancel_requested=0""",
                (owner,),
            ).fetchone()

    with heartbeat(cfg.db, owner):
        try:
            result = execute(
                cfg,
                job.commit_sha,
                name=name,
                stopped=stopped,
                allowed=lambda: renew(cfg.db, owner),
                on_log=lambda out, err: publish(cfg.db, job.id, out, err),
            )
        except CleanupPending:
            # Stop renewing. Recovery will retry cleanup before releasing capacity.
            return None
        except Exception as exc:
            result = dict(
                result=Status.FAILED,
                exit_code=None,
                duration_ms=0,
                stderr=f"Runner error ({type(exc).__name__}): {str(exc)[:500]}",
            )
        return complete(cfg.db, job.id, owner, result)


if __name__ == "__main__":
    cfg = settings()
    initialize(cfg.db)
    while True:
        try:
            if not run_once(cfg):
                time.sleep(1)
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            time.sleep(0.25)
