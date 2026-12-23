"""Windowed run statistics. Never read log blobs for summaries."""

from datetime import datetime, timedelta, timezone
from math import ceil


def summarize(rows):
    durations = sorted(
        r["duration_ms"]
        for r in rows
        if r["status"] in ("passed", "failed", "timed_out")
    )
    waits = [
        max(
            0,
            (
                datetime.fromisoformat(r["started_at"])
                - datetime.fromisoformat(r["created_at"])
            ).total_seconds()
            * 1000,
        )
        for r in rows
        if r["started_at"]
    ]
    return dict(
        total=len(rows),
        active=sum(r["status"] in ("queued", "running") for r in rows),
        failed=sum(r["status"] == "failed" for r in rows),
        timed_out=sum(r["status"] == "timed_out" for r in rows),
        pass_rate=round(
            100 * sum(r["status"] == "passed" for r in rows) / len(durations)
        )
        if durations
        else None,
        p95_ms=durations[ceil(0.95 * len(durations)) - 1] if durations else None,
        average_ms=round(sum(durations) / len(durations)) if durations else None,
        wait_ms=round(sum(waits) / len(waits)) if waits else None,
    )


def history(db, hours, limit, now=None):
    cutoff = ""
    if hours:
        start = (now or datetime.now(timezone.utc)) - timedelta(hours=hours)
        cutoff = start.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    rows = db.execute(
        """SELECT id,commit_sha,status,created_at,started_at,finished_at,
        duration_ms,exit_code,retry_of,cancel_requested FROM jobs
        WHERE created_at>=? ORDER BY id DESC""",
        (cutoff,),
    ).fetchall()
    return [dict(row) for row in rows[:limit]], summarize(rows)
