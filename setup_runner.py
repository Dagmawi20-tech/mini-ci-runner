"""Personal-repository setup with Python's standard library and Docker Compose."""

import argparse
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from urllib import error, parse, request

STATE = Path(".mini-ci")
API = "https://api.github.com"
TUNNEL = r"https://[a-z0-9-]+\.trycloudflare\.com"
SSH_URL = r"https://[a-z0-9-]+\.app\.lhr\.life"
PATH = "/webhooks/github"


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def send(url, method="GET", data=None, headers=None):
    req = request.Request(url, data=data, headers=headers or {}, method=method)
    with request.build_opener(NoRedirect).open(req, timeout=12) as res:
        return json.loads(res.read() or b"{}")


def github(path, token="", method="GET", body=None):
    headers = {
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    return send(
        API + path, method, json.dumps(body).encode() if body else None, headers
    )


def validate(repo, branches):
    if not re.fullmatch(r"[\w-]+/[\w.-]+", repo, re.ASCII) or repo.split("/")[1] in (
        ".",
        "..",
    ):
        raise ValueError("Use a personal owner/repository name.")
    if not branches or any(
        not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9./_-]*", b)
        or ".." in b
        or "//" in b
        or b.endswith("/")
        for b in branches
    ):
        raise ValueError(
            "Specify exact branch names using letters, numbers, dot, dash, underscore or slash."
        )


def check_repository(repo, branches, token):
    validate(repo, branches)
    if token and github("/user", token)["login"] != repo.split("/")[0]:
        raise ValueError("The token must belong to the named personal owner.")
    info = github("/repos/" + repo)
    if info["full_name"] != repo or info["private"] or info["owner"]["type"] != "User":
        raise ValueError("Select a public repository under your personal account.")
    for branch in branches:
        github("/repos/" + repo + "/branches/" + parse.quote(branch, safe=""))


def save(path, values):
    tmp = path.with_suffix(".tmp")
    with os.fdopen(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
        json.dump(values, f)
    tmp.replace(path)


def compose(env, *args, capture=False):
    return subprocess.run(
        ["docker", "compose", "--profile", "github", *args],
        env=env,
        check=True,
        text=True,
        stdout=subprocess.PIPE if capture else None,
    ).stdout


def verify_ping(endpoint, secret):
    body = b"{}"
    headers = {
        "X-Hub-Signature-256": "sha256="
        + hmac.digest(secret.encode(), body, "sha256").hex(),
        "X-GitHub-Event": "ping",
    }
    return send(endpoint, "POST", body, headers) == {"ignored": True}


@contextmanager
def ssh_tunnel(env):
    # Pinned ED25519 key verified against https://localhost.run/docs/security/
    host = "localhost.run ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILVqOuSMnyeGDVO1lG6EaG5In/dXABCchhmHKkuRU2s9"
    env = dict(env, COMPOSE_FILE=os.pathsep.join(("compose.yaml", "compose.ssh.yaml")))
    compose(env, "up", "-d", "--build", "dashboard", "worker", "ingress")
    port = int(env.get("MINICI_INGRESS_PORT", "8792"))
    with tempfile.TemporaryDirectory() as folder:
        keys = Path(folder) / "known_hosts"
        keys.write_text(host + "\n")
        log = Path(folder) / "tunnel.log"
        command = [
            "ssh",
            "-F",
            os.devnull,
            "-T",
            "-o",
            "IdentityAgent=none",
            "-o",
            "IdentityFile=none",
            "-o",
            "BatchMode=yes",
            "-o",
            f'UserKnownHostsFile="{keys}"',
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ExitOnForwardFailure=yes",
            "-o",
            "ServerAliveInterval=25",
            "-R",
            f"80:127.0.0.1:{port}",
            "nokey@localhost.run",
        ]
        with log.open("wb") as output:
            proc = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 90
                while time.monotonic() < deadline and proc.poll() is None:
                    urls = re.findall(
                        SSH_URL + r"(?=\s|$)", log.read_text(errors="replace")
                    )
                    if urls:
                        endpoint = urls[-1] + PATH
                        try:
                            verified = verify_ping(endpoint, env["MINICI_SECRET"])
                        except (OSError, ValueError):
                            verified = False
                        if verified:
                            yield endpoint, proc
                            return
                    time.sleep(2)
                raise RuntimeError(
                    "SSH tunnel unavailable. Check OpenSSH, port 22 and localhost.run."
                )
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()


def tunnel(env, secret):
    compose(env, "up", "-d", "--build")
    reason = "No public hostname appeared in the tunnel logs"
    for attempt in range(3):
        if attempt:
            print(f"{reason}. Requesting a fresh tunnel ({attempt + 1}/3).", flush=True)
            compose(env, "up", "-d", "--no-deps", "--force-recreate", "tunnel")
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            log = compose(env, "logs", "--no-color", "tunnel", capture=True)
            urls = re.findall(TUNNEL + r"(?=\s|$)", log)
            if urls:
                endpoint = urls[-1] + PATH
                try:
                    if verify_ping(endpoint, secret):
                        return endpoint
                    reason = "Unexpected response to signed ping"
                except error.HTTPError as exc:
                    if exc.code in (401, 403):
                        raise RuntimeError(
                            "Signed ping rejected. Check the ingress secret. GitHub was not changed."
                        ) from exc
                    reason = f"Tunnel returned HTTP {exc.code}"
                except (OSError, ValueError) as exc:
                    reason = f"Public tunnel unavailable ({exc})"
            time.sleep(4)
    raise RuntimeError(
        f"{reason}. Check docker compose logs tunnel and retry. GitHub was not changed."
    )


def sync_hook(repo, token, endpoint, secret, old):
    if not any(re.fullmatch(pattern + PATH, endpoint) for pattern in (TUNNEL, SSH_URL)):
        raise ValueError("Unexpected URL")
    route = "/repos/" + repo + "/hooks"
    method = "POST"
    if old:
        route += "/" + str(int(old["id"]))
        if github(route, token)["config"]["url"] != old["url"]:
            raise ValueError("The saved webhook has changed. Refusing to overwrite it.")
        method = "PATCH"
    body = {
        "events": ["pull_request"],
        "active": True,
        "config": {
            "url": endpoint,
            "content_type": "json",
            "insecure_ssl": "0",
            "secret": secret,
        },
    }
    if not old:
        body["name"] = "web"
    hook = github(route, token, method, body)
    return {"id": hook["id"], "url": endpoint}


def setup(repo, branches, manual=False, ssh=False):
    validate(repo, branches)
    token = (
        ""
        if manual
        else getpass.getpass(
            "Personal token for this repo only (Webhooks read/write, input hidden): "
        ).strip()
    )
    if not manual and not token:
        raise ValueError(
            "Token required for automatic registration. Use --manual to configure the hook yourself."
        )
    check_repository(repo, branches, token)
    STATE.mkdir(mode=0o700, exist_ok=True)
    key = hashlib.sha256(repo.encode()).hexdigest()[:20]
    path = STATE / (key + ".json")
    state = (
        json.loads(path.read_text())
        if path.exists()
        else {"secret": secrets.token_hex(32)}
    )
    save(path, state)
    env = dict(
        os.environ,
        MINICI_DATABASE="repo-" + key,
        MINICI_REPO=repo,
        MINICI_BRANCHES=",".join(branches),
        MINICI_DEMO="0",
        MINICI_SECRET=state["secret"],
    )
    connection = (
        ssh_tunnel(env) if ssh else nullcontext((tunnel(env, state["secret"]), None))
    )
    with connection as (endpoint, proc):
        if manual:
            print("Verified webhook URL:", endpoint)
            print(
                "Read the secret locally from",
                path,
                "and use JSON, SSL verification and Pull requests only.",
            )
        else:
            state["hook"] = sync_hook(
                repo, token, endpoint, state["secret"], state.get("hook")
            )
            save(path, state)
            print("Connected personal webhook", state["hook"]["id"], "to", repo)
        print("Dashboard: http://127.0.0.1:" + env.get("MINICI_PORT", "8080"))
        if proc:
            print(
                "Keep this terminal open. Press Ctrl+C to stop the SSH tunnel.",
                flush=True,
            )
            proc.wait()
            raise RuntimeError("SSH tunnel closed. Rerun setup to reconnect.")


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manual",
        action="store_true",
        help="Start the tunnel without writing GitHub settings.",
    )
    parser.add_argument(
        "--ssh",
        action="store_true",
        help="Use localhost.run via OpenSSH instead of Cloudflare.",
    )
    args = parser.parse_args()
    repo = input("Public personal repository (owner/name): ").strip()
    raw = input("Approved base and head branches [main,demo]: ").strip() or "main,demo"
    try:
        setup(repo, [s.strip() for s in raw.split(",")], args.manual, args.ssh)
    except KeyboardInterrupt:
        raise SystemExit("Stopped.")
    except error.HTTPError as exc:
        raise SystemExit(
            f"HTTP {exc.code}. Check your account, branch names and repository permissions."
        )
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        raise SystemExit(str(exc))
