"""Optional single-instance GitHub App reporter. No credentials in the worker."""

import fcntl
import os
import time
from pathlib import Path
import httpx
from .config import settings
from .database import connect, initialize

NAME = "Mini CI Runner"
CONCLUSIONS = {
    "passed": "success",
    "failed": "failure",
    "timed_out": "timed_out",
    "cancelled": "cancelled",
}


def installation_token(client, repo):
    import jwt

    now = int(time.time())
    assertion = jwt.encode(
        {"iat": now - 60, "exp": now + 480, "iss": os.environ["CI_APP_ID"]},
        Path(os.environ["CI_APP_KEY_FILE"]).read_bytes(),
        algorithm="RS256",
    )
    installation = int(os.environ["CI_INSTALLATION_ID"])
    response = client.post(
        f"/app/installations/{installation}/access_tokens",
        headers={"Authorization": "Bearer " + assertion},
        json={"repositories": [repo.split("/")[1]], "permissions": {"checks": "write"}},
    )
    return response.raise_for_status().json()["token"]


def prepare(path):
    with connect(path) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS reporting(
            job_id INTEGER PRIMARY KEY REFERENCES jobs(id), external_id TEXT UNIQUE,
            remote_id INTEGER, sent TEXT) STRICT""")
        # Only jobs submitted after the reporter is enabled are eligible.
        db.execute("""CREATE TRIGGER IF NOT EXISTS enqueue_check AFTER INSERT ON jobs
            BEGIN INSERT INTO reporting(job_id,external_id)
            VALUES(NEW.id,lower(hex(randomblob(16)))); END""")


def report_one(cfg, client):
    with connect(cfg.db) as db:
        row = db.execute("""SELECT j.id,j.status,j.commit_sha,r.* FROM jobs j JOIN reporting r
        ON j.id=r.job_id WHERE r.sent IS NOT j.status ORDER BY j.id LIMIT 1""").fetchone()
    if not row:
        return False
    status = row["status"]
    sha = row["commit_sha"]
    base = f"/repos/{cfg.repo}"
    key = row["external_id"]
    remote = row["remote_id"]
    data = {
        "name": NAME,
        "external_id": key,
        "status": {"queued": "queued", "running": "in_progress"}.get(
            status, "completed"
        ),
    }
    if status in CONCLUSIONS:
        data.update(
            conclusion=CONCLUSIONS[status],
            output={
                "title": f"Run #{row['id']} · {status}",
                "summary": f"Mini CI Runner tested {sha}.",
            },
        )
    if remote is None:
        # Reconcile an ambiguous POST before retrying creation.
        page = 1
        while True:
            result = (
                client.get(
                    f"{base}/commits/{sha}/check-runs",
                    params={
                        "filter": "all",
                        "check_name": NAME,
                        "per_page": 100,
                        "page": page,
                    },
                )
                .raise_for_status()
                .json()
            )
            hits = [
                r
                for r in result["check_runs"]
                if r.get("external_id") == key and r["head_sha"] == sha
            ]
            if hits:
                remote = hits[0]["id"]
                break
            if len(result["check_runs"]) < 100:
                break
            page += 1
    if remote is None:
        remote = (
            client.post(f"{base}/check-runs", json=dict(data, head_sha=sha))
            .raise_for_status()
            .json()["id"]
        )
    else:
        client.patch(f"{base}/check-runs/{remote}", json=data).raise_for_status()
    with connect(cfg.db) as db:
        db.execute(
            "UPDATE reporting SET remote_id=?,sent=? WHERE job_id=?",
            (remote, status, row["id"]),
        )
    return True


def main():
    cfg = settings()
    if not cfg.enabled or cfg.repo != os.environ.get("CI_CHECKS_REPO"):
        raise SystemExit("CI_CHECKS_REPO must explicitly match CI_REPO")
    with (
        open(str(cfg.db) + ".reporter.lock", "a") as lock,
        httpx.Client(
            base_url="https://api.github.com", timeout=10, trust_env=False
        ) as client,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        initialize(cfg.db)
        expires = 0
        pause = 1
        while True:
            try:
                if time.monotonic() >= expires:
                    token = installation_token(client, cfg.repo)
                    client.headers["Authorization"] = "Bearer " + token
                    expires = time.monotonic() + 3000
                    prepare(cfg.db)
                if not report_one(cfg, client):
                    time.sleep(0.5)
                pause = 1
            except httpx.HTTPError as exc:
                print("Check reporting deferred", type(exc).__name__, flush=True)
                if (
                    isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code == 401
                ):
                    expires = 0
                time.sleep(pause)
                pause = min(pause * 2, 60)


if __name__ == "__main__":
    main()
