import multiprocessing as mp
import time
import pytest
from runner import leases
from runner.database import connect, initialize
from runner.jobs import create_job, get_job
from runner.lifecycle import Status
from runner.stream import publish


@pytest.fixture
def path(tmp_path):
    p = tmp_path / "db"
    initialize(p)
    with connect(p) as db:
        for i in range(6):
            create_job(db, f"{i:040x}")
    return p


def expire(path, owner):
    with connect(path) as db:
        db.execute("UPDATE leases SET heartbeat=0 WHERE owner=?", (owner,))


def test_restart_preserves_live_worker_and_partial_output(path, monkeypatch):
    job, owner, name = leases.acquire(path)
    active, other, _ = leases.acquire(path)
    publish(path, job.id, "partial", "")
    expire(path, owner)
    removed = []
    monkeypatch.setattr(leases, "remove_orphan", removed.append)
    assert leases.recover(path)
    assert not leases.recover(path)
    assert removed == [name] and leases.renew(path, other)
    stale = leases.complete(
        path, job.id, owner, dict(result=Status.PASSED, exit_code=0, duration_ms=1)
    )
    assert stale.status == "failed" and stale.stdout == "partial"
    with connect(path) as db:
        assert get_job(db, active.id).status == "running"


def test_cleanup_failure_is_retried(path, monkeypatch):
    job, owner, _ = leases.acquire(path)
    expire(path, owner)

    def fail(name):
        raise RuntimeError()

    monkeypatch.setattr(leases, "remove_orphan", fail)
    assert not leases.recover(path)
    assert not leases.renew(path, owner)
    expire(path, owner)
    monkeypatch.setattr(leases, "remove_orphan", lambda n: None)
    assert leases.recover(path)


def consume(path, barrier, q):
    first = True
    while claim := leases.acquire(path):
        job, owner, _ = claim
        if first:
            barrier.wait(timeout=10)
            first = False
        time.sleep(0.03)
        leases.complete(
            path, job.id, owner, dict(result=Status.PASSED, exit_code=0, duration_ms=30)
        )
        q.put(job.id)


def test_two_processes_claim_each_job_once(path):
    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(2)
    q = ctx.Queue()
    workers = [ctx.Process(target=consume, args=(path, barrier, q)) for _ in range(2)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(15)
        assert w.exitcode == 0
    assert sorted(q.get(timeout=1) for _ in range(6)) == list(range(1, 7))
    with connect(path) as db:
        assert (
            db.execute("SELECT count(*) FROM jobs WHERE status='passed'").fetchone()[0]
            == 6
        )


def die(path):
    leases.acquire(path)


def test_worker_loss_and_capacity(path, monkeypatch):
    proc = mp.get_context("spawn").Process(target=die, args=(path,))
    proc.start()
    proc.join(10)
    assert proc.exitcode == 0
    with connect(path) as db:
        owner = db.execute("SELECT owner FROM leases").fetchone()[0]
    active = leases.acquire(path)
    assert leases.acquire(path) is None
    expire(path, owner)
    monkeypatch.setattr(leases, "remove_orphan", lambda n: None)
    assert leases.recover(path)
    assert leases.renew(path, active[1])
    assert leases.acquire(path)[0].id == 3


def test_uncertain_cleanup_retains_slot(path, monkeypatch):
    from runner import worker
    from runner.config import Settings
    from runner.executor import CleanupPending

    def offline(*args, **kwargs):
        raise CleanupPending("offline")

    monkeypatch.setattr(worker, "execute", offline)
    assert worker.run_once(Settings(path, "owner/repo", ("main",))) is None
    with connect(path) as db:
        assert db.execute("SELECT count(*) FROM leases").fetchone()[0] == 1
        assert get_job(db, 1).status == "running"
