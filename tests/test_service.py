import hmac, json, sys, io, zipfile, subprocess
import pytest
from fastapi.testclient import TestClient
from runner.config import Settings
from runner.main import build_app
from runner import worker, executor


@pytest.fixture
def cfg(tmp_path):
    return Settings(tmp_path / "db", "owner/demo", ("main", "demo"), "test-only")


@pytest.fixture
def client(cfg):
    with TestClient(build_app(cfg)) as c:
        yield c


def send(
    client,
    sha="a" * 40,
    delivery="one",
    repo="owner/demo",
    branch="demo",
    secret="test-only",
    action="opened",
):
    def ref(name, project):
        return dict(ref=name, repo=dict(full_name=project), sha=sha)

    data = json.dumps(
        dict(
            action=action,
            repository=dict(full_name="owner/demo"),
            pull_request=dict(head=ref(branch, repo), base=ref("main", "owner/demo")),
        )
    ).encode()
    sig = hmac.digest(secret.encode(), data, "sha256").hex()
    return client.post(
        "/webhooks/github",
        content=data,
        headers={
            "X-Hub-Signature-256": "sha256=" + sig,
            "X-GitHub-Delivery": delivery,
            "X-GitHub-Event": "pull_request",
        },
    )


def test_demo(client, cfg, monkeypatch):
    def fake(config, sha, **kwargs):
        script = (
            "print('green')"
            if sha.startswith("b")
            else "import sys;print('red',file=sys.stderr);sys.exit(1)"
        )
        return executor.capture([sys.executable, "-c", script], 3)

    monkeypatch.setattr(worker, "execute", fake)
    assert send(client).json() == {"job_id": 1, "duplicate": False}
    assert worker.run_once(cfg).status == "failed"
    assert send(client, "b" * 40, "two", action="synchronize").json()["job_id"] == 2
    assert worker.run_once(cfg).status == "passed"
    assert send(client).json() == {"job_id": 1, "duplicate": True}
    assert send(client, delivery="changed").json()["duplicate"]
    assert worker.run_once(cfg) is None
    assert client.get("/api/jobs/1").json()["stderr"] == "red\n"
    assert client.get("/api/jobs/2").json()["stdout"] == "green\n"
    rows = client.get("/api/jobs").json()["jobs"]
    assert [j["status"] for j in rows] == ["passed", "failed"]
    assert "stdout" not in rows[0]


def test_rejections(client):
    assert send(client, secret="bad").status_code == 401
    assert send(client, branch="other").status_code == 403
    assert send(client, repo="fork/demo").status_code == 403
    assert send(client, action="closed").json()["ignored"]
    assert send(client, sha="main").status_code == 400
    assert not client.get("/api/jobs").json()["jobs"]


def test_manual(client, cfg, monkeypatch):
    assert client.get("/").status_code == 200
    assert client.get("/api/jobs/3").status_code == 404
    assert client.post("/api/jobs", json={"commit_sha": "main"}).status_code == 422
    assert (
        client.post(
            "/api/jobs", json={"commit_sha": "c" * 40, "command": "other"}
        ).status_code
        == 422
    )
    assert client.post("/api/jobs", json={"commit_sha": "c" * 40}).status_code == 201

    def broken(*args, **kwargs):
        raise ValueError("unapproved commit")

    monkeypatch.setattr(worker, "execute", broken)
    assert "unapproved commit" in worker.run_once(cfg).stderr


def test_disabled(tmp_path):
    with TestClient(build_app(Settings(tmp_path / "db"))) as c:
        assert send(c).status_code == 503
        assert c.post("/api/jobs", json={"commit_sha": "a" * 40}).status_code == 503


def test_timeout_and_limits():
    result = executor.capture([sys.executable, "-c", "import time;time.sleep(10)"], 0.2)
    assert result["result"] == "timed_out" and result["exit_code"] is None
    result = executor.capture(
        [
            sys.executable,
            "-c",
            "import sys;print('a'*200000);print('b'*200000,file=sys.stderr)",
        ],
        3,
    )
    for key in ("stdout", "stderr"):
        assert len(result[key]) <= 65536 and result[key].endswith("[truncated]")


def test_archive(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("demo/file.py", "test")
        z.writestr("demo/../bad", "test")
    with pytest.raises(ValueError):
        executor.extract(buf.getvalue(), tmp_path)
    assert (tmp_path / "file.py").read_text() == "test"


def test_docker_contract(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(executor, "checkout", lambda *_: None)
    monkeypatch.setattr(
        executor,
        "capture",
        lambda cmd, t, **kwargs: calls.append(cmd) or {"result": "timed_out"},
    )
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kw: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0),
    )
    executor.execute(cfg, "a" * 40)
    cmd, cleanup = calls
    assert {
        "--network=none",
        "--user=65534:65534",
        "--memory=256m",
        "--cpus=1",
        "--read-only",
        "--pids-limit=64",
        "--cap-drop=ALL",
    } <= set(cmd)
    assert "docker.sock" not in str(cmd) and cfg.secret not in str(cmd)
    assert cleanup == ["docker", "rm", "-f", cmd[cmd.index("--name") + 1]]


def test_tunnel_only_accepts_webhook(cfg, monkeypatch):
    from runner import ingress

    monkeypatch.setattr(ingress, "api", build_app(cfg))
    with TestClient(ingress.app, base_url="https://tunnel.example") as c:
        for route in ("/", "/docs", "/api/jobs", "/api/jobs/1"):
            assert c.get(route).status_code == 404
            assert c.post(route).status_code == 404
        assert c.post("/webhooks/github").status_code == 401
        assert send(c).json() == {"job_id": 1, "duplicate": False}
