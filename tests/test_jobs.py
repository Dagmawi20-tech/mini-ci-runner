import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from runner.database import connect, initialize
from runner.jobs import claim_next, create_job, finish_job, get_job, recent_jobs
from runner.lifecycle import Status

SHA = "ab" * 20


@pytest.fixture
def path(tmp_path):
    file = tmp_path / "jobs.sqlite3"
    initialize(file)
    return file


def test_reopen_and_initialize_preserve_job(path):
    with connect(path) as db:
        job = create_job(db, SHA.upper())
        assert job.commit_sha == SHA
        assert job.status is Status.QUEUED
        assert job.created_at.endswith("Z")
        assert job.started_at is job.finished_at is job.duration_ms is None
        assert job.exit_code is None
        assert job.stdout == job.stderr == ""
    initialize(path)
    with connect(path) as db:
        assert get_job(db, job.id) == job
        assert get_job(db, 999) is None


def test_manual_reruns_and_ordering(path):
    with connect(path) as db:
        first = create_job(db, SHA)
        second = create_job(db, SHA)
        assert first.id != second.id
        assert recent_jobs(db, 1) == [second]
        assert [claim_next(db).id, claim_next(db).id] == [first.id, second.id]
        assert claim_next(db) is None


@pytest.mark.parametrize(
    "result,code",
    [
        (Status.PASSED, 0),
        (Status.FAILED, 1),
        (Status.TIMED_OUT, None),
        (Status.FAILED, None),
    ],
)
def test_result_survives_reopen(path, result, code):
    with connect(path) as db:
        job = create_job(db, SHA)
    with connect(path) as db:
        running = claim_next(db)
        assert running.status is Status.RUNNING
        assert running.started_at and running.finished_at is None
    with connect(path) as db:
        done = finish_job(
            db,
            job.id,
            result,
            duration_ms=123,
            exit_code=code,
            stdout="it's done\n",
            stderr="diagnostic",
        )
    with connect(path) as db:
        assert get_job(db, job.id) == done
        assert done.status is result and done.exit_code == code
        assert done.started_at == running.started_at and done.finished_at
        assert done.duration_ms == 123
        assert (done.stdout, done.stderr) == ("it's done\n", "diagnostic")


def test_cannot_skip_running_or_overwrite_result(path):
    with connect(path) as db:
        job = create_job(db, SHA)
        with pytest.raises(ValueError):
            finish_job(db, job.id, Status.PASSED, duration_ms=1, exit_code=0)
        claim_next(db)
        done = finish_job(db, job.id, Status.FAILED, duration_ms=5, exit_code=1)
        with pytest.raises(ValueError):
            finish_job(db, job.id, Status.PASSED, duration_ms=1, exit_code=0)
        assert get_job(db, job.id) == done


@pytest.mark.parametrize(
    "result,code,ms",
    [
        (Status.PASSED, 1, 5),
        (Status.PASSED, None, 5),
        (Status.FAILED, 0, 5),
        (Status.PASSED, 0, -1),
    ],
)
def test_inconsistent_result_leaves_job_running(path, result, code, ms):
    with connect(path) as db:
        create_job(db, SHA)
        running = claim_next(db)
        with pytest.raises(sqlite3.IntegrityError):
            finish_job(db, running.id, result, duration_ms=ms, exit_code=code)
        assert get_job(db, running.id) == running


@pytest.mark.parametrize("invalid", ["main", "z" * 40])
def test_invalid_commit_rolls_back_transaction(path, invalid):
    with pytest.raises(sqlite3.IntegrityError):
        with connect(path) as db:
            create_job(db, SHA)
            create_job(db, invalid)
    with connect(path) as db:
        assert recent_jobs(db) == []


def test_connections_cannot_claim_same_job(path):
    with connect(path) as db:
        job = create_job(db, SHA)
    ready = Barrier(2)

    def claim():
        with connect(path) as db:
            ready.wait(timeout=5)
            return claim_next(db)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(claim) for _ in range(2)]
        results = [future.result() for future in futures]
    assert [row.id for row in results if row] == [job.id]
