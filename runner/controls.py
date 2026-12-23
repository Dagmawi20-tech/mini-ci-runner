"""Serialize cancellation, completion and idempotent retry in SQLite."""

import re
from fastapi import HTTPException, Request
from .database import connect
from .jobs import get_job
from .lifecycle import Status, transition


def install_controls(app, cfg):
    @app.post("/api/jobs/{job_id}/{action}")
    def control(job_id: int, action: str, request: Request):
        if action not in ("cancel", "retry"):
            raise HTTPException(404)
        if (
            request.headers.get("origin")
            not in (None, str(request.base_url).rstrip("/"))
            or request.headers.get("x-runner-action") != action
        ):
            raise HTTPException(403, "Local action required")
        with connect(cfg.db) as db:
            db.execute("BEGIN IMMEDIATE")
            job = get_job(db, job_id)
            if not job:
                raise HTTPException(404, "Unknown job")
            if action == "cancel":
                if job.status == Status.CANCELLED:
                    return job
                if job.finished_at:
                    raise HTTPException(409, "Already finished")
                if job.status == Status.QUEUED:
                    db.execute(
                        """UPDATE jobs SET status=?,duration_ms=0,
                        finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?""",
                        (transition(job.status, Status.CANCELLED), job_id),
                    )
                else:
                    db.execute(
                        "UPDATE jobs SET cancel_requested=1 WHERE id=?", (job_id,)
                    )
                return get_job(db, job_id)
            if not cfg.enabled:
                raise HTTPException(503, "Runner disabled")
            if not job.finished_at:
                raise HTTPException(409, "Job still active")
            key = request.headers.get("idempotency-key", "")
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", key):
                raise HTTPException(400, "Idempotency-Key required")
            prior = db.execute(
                "SELECT retry_id FROM retry_requests WHERE job_id=? AND request_key=?",
                (job_id, key),
            ).fetchone()
            if prior:
                return get_job(db, prior[0])
            new_id = db.execute(
                "INSERT INTO jobs(commit_sha,retry_of) VALUES(?,?)",
                (job.commit_sha, job_id),
            ).lastrowid
            db.execute(
                "INSERT INTO retry_requests VALUES(?,?,?)", (job_id, key, new_id)
            )
            return get_job(db, new_id)
