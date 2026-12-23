import pytest
from fastapi.testclient import TestClient

import setup_runner as setup
from runner.config import Settings
from runner.demo import fixtures
from runner.main import build_app


def test_demo_seed_restart_and_restrictions(tmp_path):
    cfg = Settings(tmp_path / "demo.db", demo=True)
    for _ in range(2):
        with TestClient(build_app(cfg)) as c:
            listing = c.get("/api/jobs").json()
            assert listing["demo"] == list(fixtures())
            assert len(listing["jobs"]) == 2
            assert c.post("/webhooks/github").status_code == 503
            assert c.post("/api/jobs", json={"commit_sha": "f" * 40}).status_code == 422
    with TestClient(build_app(cfg)) as c:
        assert (
            c.post("/api/jobs", json={"commit_sha": listing["demo"][1]}).status_code
            == 201
        )


@pytest.mark.parametrize(
    "repo,branches",
    [
        ("org/name/extra", ["main"]),
        ("user/x", ["feature*"]),
        ("user/x", ["../secret"]),
        ("user/x", []),
        ("user/x", ["main\nother"]),
    ],
)
def test_bad_settings(repo, branches):
    with pytest.raises(ValueError):
        setup.validate(repo, branches)


def test_personal_only(monkeypatch):
    def gh(path, token=""):
        if path == "/user":
            return {"login": "me"}
        return {
            "full_name": "me/demo",
            "private": False,
            "owner": {"type": "Organization"},
        }

    monkeypatch.setattr(setup, "github", gh)
    for repo in ["other/demo", "me/demo"]:
        with pytest.raises(ValueError):
            setup.check_repository(repo, ["main"], "fixture")


def test_hook_create_and_refresh(monkeypatch):
    calls = []
    current = "https://first.trycloudflare.com/webhooks/github"
    new = "https://second.trycloudflare.com/webhooks/github"

    def gh(path, token, method="GET", body=None):
        calls.append((path, method, body))
        if method == "GET":
            return {"config": {"url": current}}
        assert body["events"] == ["pull_request"] and body["active"]
        assert body["config"] == {
            "url": current if method == "POST" else new,
            "content_type": "json",
            "secret": "fixture",
            "insecure_ssl": "0",
        }
        return {"id": 42}

    monkeypatch.setattr(setup, "github", gh)
    old = setup.sync_hook("me/demo", "token", current, "fixture", None)
    assert setup.sync_hook("me/demo", "token", new, "fixture", old) == {
        "id": 42,
        "url": new,
    }
    assert [(p, m) for p, m, _ in calls] == [
        ("/repos/me/demo/hooks", "POST"),
        ("/repos/me/demo/hooks/42", "GET"),
        ("/repos/me/demo/hooks/42", "PATCH"),
    ]
    with pytest.raises(ValueError):
        setup.sync_hook(
            "me/demo", "token", new, "fixture", {"id": 42, "url": "different"}
        )
    assert calls[-1][1] == "GET"


def test_wizard_keeps_token_out_of_config(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "STATE", tmp_path)
    monkeypatch.setattr(setup.getpass, "getpass", lambda _: "test-token")
    monkeypatch.setattr(setup, "check_repository", lambda *a: None)

    def tunnel(env, secret):
        assert (
            env["MINICI_DEMO"] == "0" and env["MINICI_BRANCHES"] == "main,feature/one"
        )
        assert "test-token" not in env.values()
        return "https://example.trycloudflare.com/webhooks/github"

    monkeypatch.setattr(setup, "tunnel", tunnel)
    monkeypatch.setattr(setup, "sync_hook", lambda *a: {"id": 3, "url": a[2]})
    setup.setup("me/demo", ["main", "feature/one"])
    config = next(tmp_path.glob("*.json")).read_text()
    assert "test-token" not in config and "secret" in config


def test_unresolvable_tunnel_is_replaced(monkeypatch):
    calls = []
    ticks = iter([0, 1, 121, 122, 123])
    monkeypatch.setattr(setup.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(setup.time, "sleep", lambda _: None)

    def compose(env, *args, capture=False):
        calls.append(args)
        if capture:
            return (
                "https://stale.trycloudflare.com"
                if len(calls) == 2
                else ("https://old.trycloudflare.com https://fresh.trycloudflare.com")
            )

    def send(url, method, body, headers):
        if "stale" in url:
            raise setup.error.URLError("DNS lookup failed")
        assert method == "POST" and headers["X-GitHub-Event"] == "ping"
        return {"ignored": True}

    monkeypatch.setattr(setup, "compose", compose)
    monkeypatch.setattr(setup, "send", send)
    assert setup.tunnel({}, "test") == "https://fresh.trycloudflare.com/webhooks/github"
    assert calls[2] == ("up", "-d", "--no-deps", "--force-recreate", "tunnel")


def test_tunnel_failure_never_registers(monkeypatch):
    ticks = iter([0, 121, 122, 243, 244, 365])
    monkeypatch.setattr(setup.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(setup, "compose", lambda *args: None)
    with pytest.raises(RuntimeError, match="GitHub was not changed"):
        setup.tunnel({}, "test")


def test_ssh_url_allowlist(monkeypatch):
    monkeypatch.setattr(setup, "github", lambda *args: {"id": 5})
    url = "https://example.app.lhr.life/webhooks/github"
    assert setup.sync_hook("me/demo", "token", url, "secret", None)["id"] == 5
    for bad in (
        url.replace("https:", "http:"),
        url.replace(".life", ".life.invalid"),
        url + "?other",
    ):
        with pytest.raises(ValueError):
            setup.sync_hook("me/demo", "token", bad, "secret", None)


def test_ssh_closes_on_registration_error(monkeypatch):
    class Tunnel:
        stopped = False

        def __init__(self, command, stdout, **kwargs):
            assert command[-2:] == ["80:127.0.0.1:8792", "nokey@localhost.run"]
            stdout.write(b"https://example.app.lhr.life\n")
            stdout.flush()

        def poll(self):
            return None

        def terminate(self):
            Tunnel.stopped = True

        def wait(self, timeout):
            pass

    monkeypatch.setattr(setup.subprocess, "Popen", Tunnel)
    monkeypatch.setattr(setup, "compose", lambda *args: None)
    monkeypatch.setattr(setup, "verify_ping", lambda url, secret: True)
    with (
        pytest.raises(ValueError, match="registration failed"),
        setup.ssh_tunnel({"MINICI_SECRET": "fixture"}),
    ):
        raise ValueError("registration failed")
    assert Tunnel.stopped
