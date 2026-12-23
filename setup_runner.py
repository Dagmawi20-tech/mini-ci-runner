"""Personal-repository setup with Python's standard library and Docker Compose."""

import argparse
import getpass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time
from urllib import request, error, parse

STATE = Path(".mini-ci")
API = "https://api.github.com"
TUNNEL = r"https://[a-z0-9-]+\.trycloudflare\.com"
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
                body = b"{}"
                headers = {
                    "X-Hub-Signature-256": "sha256="
                    + hmac.digest(secret.encode(), body, "sha256").hex(),
                    "X-GitHub-Event": "ping",
                }
                try:
                    if send(endpoint, "POST", body, headers) == {"ignored": True}:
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
    if not re.fullmatch(TUNNEL + PATH, endpoint):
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


def setup(repo, branches, manual=False):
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
    endpoint = tunnel(env, state["secret"])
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


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manual",
        action="store_true",
        help="Start the tunnel without writing GitHub settings.",
    )
    args = parser.parse_args()
    repo = input("Public personal repository (owner/name): ").strip()
    raw = input("Approved base and head branches [main,demo]: ").strip() or "main,demo"
    try:
        setup(repo, [s.strip() for s in raw.split(",")], args.manual)
    except error.HTTPError as exc:
        raise SystemExit(
            f"HTTP {exc.code}. Check your account, branch names and repository permissions."
        )
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        raise SystemExit(str(exc))
