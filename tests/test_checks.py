import json
import httpx, pytest
from runner import checks
from runner.config import Settings
from runner.database import initialize, connect
from runner.jobs import create_job, claim_next, finish_job
from runner.lifecycle import Status


@pytest.mark.parametrize(
    "status,expected",
    [
        (Status.PASSED, "success"),
        (Status.FAILED, "failure"),
        (Status.TIMED_OUT, "timed_out"),
    ],
)
def test_sync_ambiguous_creation(tmp_path, status, expected):
    cfg = Settings(tmp_path / "db", "user/demo", ("main",))
    initialize(cfg.db)
    with connect(cfg.db) as db:
        create_job(db, "b" * 40)
        claim_next(db)
    checks.prepare(cfg.db)
    with connect(cfg.db) as db:
        create_job(db, "a" * 40)
    runs = []
    updates = []

    def respond(req):
        assert req.url.path.startswith("/repos/user/demo/")
        if req.method == "GET":
            assert "/commits/" + "a" * 40 + "/" in req.url.path
            return httpx.Response(200, json={"check_runs": runs})
        data = json.loads(req.content)
        if req.method == "POST":
            runs.append(dict(data, id=42))
            raise httpx.ReadTimeout("lost reply")
        assert req.url.path.endswith("/check-runs/42")
        updates.append(data)
        return httpx.Response(200, json={})

    with httpx.Client(
        base_url="https://api.github.com", transport=httpx.MockTransport(respond)
    ) as client:
        with pytest.raises(httpx.ReadTimeout):
            checks.report_one(cfg, client)
        assert checks.report_one(cfg, client)
        with connect(cfg.db) as db:
            claim_next(db)
        assert checks.report_one(cfg, client)
        with connect(cfg.db) as db:
            finish_job(
                db,
                2,
                status,
                duration_ms=100,
                exit_code=0 if status == Status.PASSED else 1,
            )
        assert checks.report_one(cfg, client)
        assert not checks.report_one(cfg, client)
    assert len(runs) == 1 and runs[0]["head_sha"] == "a" * 40
    assert [d["status"] for d in updates] == ["queued", "in_progress", "completed"]
    assert updates[-1]["conclusion"] == expected


def test_token_scope(tmp_path, monkeypatch):
    import sys, types

    key = tmp_path / "dummy"
    key.write_bytes(b"fixture")
    monkeypatch.setenv("CI_APP_KEY_FILE", str(key))
    monkeypatch.setenv("CI_APP_ID", "10")
    monkeypatch.setenv("CI_INSTALLATION_ID", "20")
    monkeypatch.setitem(
        sys.modules, "jwt", types.SimpleNamespace(encode=lambda *a, **kw: "signed")
    )

    def respond(req):
        assert req.url.path == "/app/installations/20/access_tokens"
        assert req.headers["authorization"] == "Bearer signed"
        assert json.loads(req.content) == {
            "repositories": ["demo"],
            "permissions": {"checks": "write"},
        }
        return httpx.Response(201, json={"token": "scoped"})

    with httpx.Client(
        base_url="https://api.github.com", transport=httpx.MockTransport(respond)
    ) as client:
        assert checks.installation_token(client, "user/demo") == "scoped"
