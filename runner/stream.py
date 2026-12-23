"""Bounded snapshots in SQLite and resumable server-sent log events."""

import asyncio
import json
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from .database import connect
from .jobs import get_job

LIMIT = 65536


def publish(path, job_id, stdout, stderr):
    def cap(text):
        return text.encode()[:LIMIT].decode(errors="ignore")

    with connect(path) as db:
        db.execute(
            """INSERT OR REPLACE INTO live_logs
            SELECT id,?,? FROM jobs WHERE id=? AND status='running'""",
            (cap(stdout), cap(stderr), job_id),
        )


def snapshot(path, job_id):
    with connect(path) as db:
        db.execute("BEGIN")
        job = get_job(db, job_id)
        if not job:
            raise HTTPException(404, "Unknown job")
        row = db.execute(
            "SELECT stdout,stderr FROM live_logs WHERE job_id=?", (job_id,)
        ).fetchone()
        return job, tuple(row) if row and not job.finished_at else (
            job.stdout,
            job.stderr,
        )


async def events(path, job_id, request):
    # A fresh connection always starts with a complete snapshot. Subsequent
    # frames send only the suffix unless truncation changed the prefix.
    previous = None
    idle = 0
    while not await request.is_disconnected():
        job, logs = await asyncio.to_thread(snapshot, path, job_id)
        if previous != logs or job.finished_at:
            reset = previous is None or any(
                not s.startswith(p) for s, p in zip(logs, previous)
            )
            out, err = logs if reset else (s[len(p) :] for s, p in zip(logs, previous))
            data = dict(
                reset=reset,
                stdout=out,
                stderr=err,
                status=job.status,
                done=bool(job.finished_at),
            )
            yield "data: " + json.dumps(data) + "\n\n"
            previous = logs
            idle = 0
        if job.finished_at:
            return
        idle += 1
        if idle == 40:
            yield ": keep-alive\n\n"
            idle = 0
        await asyncio.sleep(0.25)


def install(app, cfg):
    from fastapi import Request

    @app.get("/api/jobs/{job_id}/logs")
    def stream(job_id: int, request: Request):
        snapshot(cfg.db, job_id)
        return StreamingResponse(
            events(cfg.db, job_id, request),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
