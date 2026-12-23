from concurrent.futures import ThreadPoolExecutor
import sqlite3
from fastapi.testclient import TestClient
import pytest
from runner.config import Settings
from runner.database import connect, initialize
from runner.main import build_app
from runner.jobs import create_job, get_job
from runner.leases import acquire, complete
from runner.lifecycle import Status


@pytest.fixture
def service(tmp_path):
    cfg = Settings(tmp_path / "db", "owner/demo", ("main",))
    with TestClient(build_app(cfg)) as client:
        with connect(cfg.db) as db:
            create_job(db, "a" * 40)
        yield cfg, client


def action(client, name, key="key-1"):
    return client.post(
        "/api/jobs/1/" + name, headers={"X-Runner-Action": name, "Idempotency-Key": key}
    )


def test_queued_cancel_and_idempotent_retry(service):
    cfg, client = service
    assert client.post("/api/jobs/1/cancel").status_code == 403
    assert action(client, "retry").status_code == 409
    original = action(client, "cancel").json()
    assert original["status"] == "cancelled" and not original["started_at"]
    assert action(client, "cancel").json() == original
    with ThreadPoolExecutor(2) as pool:
        retries = list(pool.map(lambda _: action(client, "retry").json(), range(2)))
    assert retries[0] == retries[1] and retries[0]["retry_of"] == 1
    assert retries[0]["commit_sha"] == original["commit_sha"]
    assert client.get("/api/jobs/1").json() == original
    assert action(client, "retry", "key-2").json()["id"] == 3


@pytest.mark.parametrize("cancel_first", [True, False])
def test_completion_race(service, cancel_first):
    cfg, client = service
    job, owner, _ = acquire(cfg.db)
    if cancel_first:
        assert action(client, "cancel").json()["cancel_requested"]
    result = complete(
        cfg.db, job.id, owner, dict(result=Status.PASSED, duration_ms=12, exit_code=0)
    )
    if cancel_first:
        assert result.status == Status.CANCELLED and result.exit_code is None
    else:
        assert (
            action(client, "cancel").status_code == 409
            and result.status == Status.PASSED
        )


def test_existing_database(tmp_path):
    path = tmp_path / "old"
    with sqlite3.connect(path) as db:
        db.executescript("""CREATE TABLE jobs(id INTEGER PRIMARY KEY,commit_sha TEXT,status TEXT,created_at TEXT,
        started_at TEXT, finished_at TEXT,duration_ms INTEGER,exit_code INTEGER,stdout TEXT,stderr TEXT);
        CREATE TABLE deliveries(delivery_id TEXT PRIMARY KEY,payload_hash TEXT,job_id INTEGER REFERENCES jobs(id));
        INSERT INTO deliveries VALUES('delivery','hash',1);""")
        db.execute(
            "INSERT INTO jobs VALUES(1,?,'passed','start','start','end',12,0,'ok','')",
            ("a" * 40,),
        )
    initialize(path)
    initialize(path)
    with connect(path) as db:
        assert get_job(db, 1).stdout == "ok"
        assert db.execute("SELECT job_id FROM deliveries").fetchone()[0] == 1
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
