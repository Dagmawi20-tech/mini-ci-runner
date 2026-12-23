"""Opt in after building the local image. No GitHub connection required."""

import os
import pytest
from runner import executor
from runner.config import Settings


@pytest.mark.skipif(
    os.getenv("RUN_DOCKER_TESTS") != "1", reason="requires local Docker image"
)
@pytest.mark.parametrize(
    "body,expected",
    [
        ("assert True", "passed"),
        ("assert False", "failed"),
        ("import time; time.sleep(60)", "timed_out"),
    ],
)
def test_real_container(monkeypatch, body, expected):
    def fixture(cfg, sha, root):
        root.chmod(0o755)
        file = root / "test_demo.py"
        file.write_text("def test_demo():\n    " + body + "\n")
        file.chmod(0o444)

    monkeypatch.setattr(executor, "checkout", fixture)
    result = executor.execute(Settings(timeout=5), "a" * 40)
    assert result["result"] == expected, result


@pytest.mark.skipif(
    os.getenv("RUN_DOCKER_TESTS") != "1", reason="requires local Docker image"
)
def test_recovery_removes_real_orphan(tmp_path):
    import subprocess
    from runner import leases
    from runner.database import initialize, connect
    from runner.jobs import create_job, get_job

    path = tmp_path / "db"
    initialize(path)
    with connect(path) as db:
        create_job(db, "b" * 40)
    job, owner, name = leases.acquire(path)
    try:
        subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "-d",
                "--name",
                name,
                "--network=none",
                "--read-only",
                "--memory=64m",
                "--pids-limit=16",
                "--user=65534:65534",
                "--cap-drop=ALL",
                "--entrypoint",
                "sleep",
                "mini-ci-tests:local",
                "90",
            ],
            check=True,
        )
        with connect(path) as db:
            db.execute("UPDATE leases SET heartbeat=0")
        assert leases.recover(path)
        assert not leases.recover(path)
        assert (
            subprocess.run(["docker", "inspect", name], capture_output=True).returncode
            != 0
        )
        with connect(path) as db:
            assert get_job(db, job.id).status == "failed"
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


@pytest.mark.skipif(
    os.getenv("RUN_DOCKER_TESTS") != "1", reason="requires local Docker image"
)
def test_cancel_running_container(tmp_path, monkeypatch):
    import time, subprocess
    from concurrent.futures import ThreadPoolExecutor
    from fastapi.testclient import TestClient
    from runner.main import build_app
    from runner.worker import run_once
    from runner.database import connect

    def fixture(cfg, sha, root):
        root.chmod(0o755)
        f = root / "test_slow.py"
        f.write_text("import time\ndef test_sleep():\n print('ready')\n time.sleep(15)")
        f.chmod(0o644)

    monkeypatch.setattr(executor, "checkout", fixture)
    cfg = Settings(tmp_path / "db", "owner/demo", ("main",))
    with TestClient(build_app(cfg)) as client, ThreadPoolExecutor(1) as pool:
        client.post("/api/jobs", json={"commit_sha": "a" * 40})
        task = pool.submit(run_once, cfg)
        for _ in range(100):
            with connect(cfg.db) as db:
                row = db.execute(
                    "SELECT container FROM leases JOIN live_logs USING(job_id) WHERE stdout LIKE '%ready%'"
                ).fetchone()
            if row:
                break
            time.sleep(0.1)
        assert row
        assert (
            client.post(
                "/api/jobs/1/cancel", headers={"X-Runner-Action": "cancel"}
            ).status_code
            == 200
        )
        result = task.result(timeout=8)
        assert result.status == "cancelled" and "ready" in result.stdout
        assert (
            subprocess.run(
                ["docker", "inspect", row[0]], capture_output=True
            ).returncode
            != 0
        )
