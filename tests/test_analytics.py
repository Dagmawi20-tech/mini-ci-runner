from datetime import datetime, timezone
from runner.analytics import history, summarize
from runner.database import connect, initialize
from fastapi.testclient import TestClient
from runner.config import Settings
from runner.main import build_app


def test_empty_and_invalid_window(tmp_path):
    with TestClient(build_app(Settings(tmp_path / "db"))) as c:
        assert c.get("/api/jobs?hours=-1").status_code == 422
        data = c.get("/api/jobs?hours=24").json()
        assert data["jobs"] == []
        assert data["stats"] == dict(
            total=0,
            active=0,
            failed=0,
            timed_out=0,
            pass_rate=None,
            p95_ms=None,
            average_ms=None,
            wait_ms=None,
        )


def test_window_and_pagination(tmp_path):
    path = tmp_path / "db"
    initialize(path)
    with connect(path) as db:
        for i, status in enumerate(
            ("passed", "failed", "timed_out", "cancelled", "queued")
        ):
            db.execute(
                """INSERT INTO jobs(commit_sha,status,created_at,started_at,finished_at,duration_ms,exit_code)
             VALUES(?,?,?,?,?,?,?)""",
                (
                    "a" * 40,
                    status,
                    "2026-01-02T12:00:00.000Z",
                    "2026-01-02T12:00:01.500Z" if i < 3 else None,
                    "2026-01-02T12:00:05.000Z" if i < 4 else None,
                    [100, 200, 3000, 0, None][i],
                    [0, 1, None, None, None][i],
                ),
            )
        db.execute(
            "INSERT INTO jobs(commit_sha,created_at) VALUES(?,?)",
            ("b" * 40, "2025-01-01T00:00:00.000Z"),
        )
        rows, stats = history(db, 24, 1, datetime(2026, 1, 3, 12, tzinfo=timezone.utc))
        assert len(rows) == 1 and stats == dict(
            total=5,
            active=1,
            failed=1,
            timed_out=1,
            pass_rate=33,
            p95_ms=3000,
            average_ms=1100,
            wait_ms=1500,
        )
        assert history(db, 0, 2)[1]["total"] == 6


def test_nearest_rank():
    rows = [dict(duration_ms=n, status="passed", started_at=None) for n in range(1, 21)]
    assert summarize(rows)["p95_ms"] == 19
