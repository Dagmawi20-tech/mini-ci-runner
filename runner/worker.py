import time
from .stream import publish
from .config import settings
from .database import initialize, connect
from .executor import execute
from .jobs import claim_next, finish_job
from .lifecycle import Status


def run_once(cfg):
    if not cfg.enabled:
        raise ValueError("Set CI_REPO and CI_BRANCHES first")
    with connect(cfg.db) as db:
        job = claim_next(db)
    if not job:
        return None
    try:
        result = execute(
            cfg,
            job.commit_sha,
            on_log=lambda out, err: publish(cfg.db, job.id, out, err),
        )
    except Exception as exc:
        result = dict(
            result=Status.FAILED,
            exit_code=None,
            duration_ms=0,
            stderr=f"Runner error ({type(exc).__name__}): {str(exc)[:500]}",
        )
    with connect(cfg.db) as db:
        return finish_job(db, job.id, **result)


if __name__ == "__main__":
    cfg = settings()
    initialize(cfg.db)
    while True:
        if not run_once(cfg):
            time.sleep(1)
