"""Job operations. The caller owns the transaction."""

from dataclasses import dataclass
from sqlite3 import Connection, Row

from .lifecycle import Status, transition


@dataclass(frozen=True)
class Job:
    id: int
    commit_sha: str
    status: Status
    created_at: str
    started_at: str | None
    finished_at: str | None
    duration_ms: int | None
    exit_code: int | None
    stdout: str
    stderr: str
    retry_of: int | None = None
    cancel_requested: bool = False


def _job(row: Row) -> Job:
    return Job(
        **{
            **dict(row),
            "cancel_requested": bool(row["cancel_requested"]),
            "status": Status(row["status"]),
        }
    )


def create_job(db: Connection, commit_sha: str) -> Job:
    row = db.execute(
        "INSERT INTO jobs (commit_sha) VALUES (?) RETURNING *", (commit_sha.lower(),)
    ).fetchone()
    return _job(row)


def get_job(db: Connection, job_id: int) -> Job | None:
    row = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return _job(row) if row else None


def recent_jobs(db: Connection, limit: int = 20) -> list[Job]:
    if limit < 1:
        raise ValueError("limit must be positive")
    rows = db.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))
    return [_job(row) for row in rows]


def claim_next(db: Connection) -> Job | None:
    """Select and claim the oldest queued job in one atomic statement."""
    target = transition(Status.QUEUED, Status.RUNNING)
    row = db.execute(
        """
        UPDATE jobs SET status = ?, started_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE id = (SELECT id FROM jobs WHERE status = 'queued' ORDER BY id LIMIT 1)
          AND status = 'queued'
        RETURNING *
        """,
        (target,),
    ).fetchone()
    return _job(row) if row else None


def finish_job(
    db: Connection,
    job_id: int,
    result: Status,
    *,
    duration_ms: int,
    exit_code: int | None,
    stdout: str = "",
    stderr: str = "",
) -> Job:
    target = transition(Status.RUNNING, result)
    row = db.execute(
        """
        UPDATE jobs SET status = ?, finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
            duration_ms = ?, exit_code = ?, stdout = ?, stderr = ?
        WHERE id = ? AND status = 'running'
        RETURNING *
        """,
        (target, duration_ms, exit_code, stdout, stderr, job_id),
    ).fetchone()
    if row is None:
        raise ValueError(f"Job {job_id} does not exist or is not running")
    return _job(row)
