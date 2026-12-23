# Mini CI Runner

[![Runner CI](https://github.com/Dagmawi20-tech/mini-ci-runner/actions/workflows/ci.yml/badge.svg)](https://github.com/Dagmawi20-tech/mini-ci-runner/actions/workflows/ci.yml) · [Contributing](CONTRIBUTING.md) · [Demo pull request](https://github.com/Dagmawi20-tech/mini-ci-demo/pull/1)

Follow one commit from a signed pull request to an isolated test run and a persistent result. This local learning project supports one public Python repository you control, one worker and one fixed Pytest command.

**Try it immediately.** Open [Preview.html](Preview.html) in a browser. Select #127 for a failed assertion, then #128 for a passing run. Search by commit, filter by status or download a log. All preview data is simulated. Run `python preview.py` after editing the dashboard to regenerate the offline copy.

## Architecture

```mermaid
flowchart TD
    PR[GitHub pull request] -->|Signed POST| W[Webhook-only listener]
    W -->|Verify signature and both refs| API[FastAPI]
    M[Local manual request] --> API
    API -->|One transaction| DB[(SQLite jobs and deliveries)]
    DB -->|Claim oldest queued job| P[Python worker]
    P -->|Verify SHA and fetch source| G[Approved repository]
    P -->|Read-only source| D[Disposable Docker container]
    D -->|Exit code and bounded logs| P
    P -->|Finalize running job| DB
    UI[Local dashboard] -->|Poll every 3 seconds| API
    API -->|Read job history| DB
```

The optional listener in `runner/ingress.py` exposes only the webhook path. Run it with `python -m uvicorn runner.ingress:app --host 127.0.0.1 --port 8791 --no-proxy-headers` using the API environment. Point the HTTPS relay at port 8791. Keep port 8000 local.

1. The API validates a manual SHA or verifies the raw webhook body with Python's HMAC-SHA256 and constant-time comparison. Both PR repositories and branches must match configuration. Forks are rejected.
2. SQLite stores the queued job and delivery in one transaction. A unique delivery ID and a unique payload digest prevent retries from creating extra jobs. Deliberate manual reruns remain possible.
3. A separate process polls every second. One conditional UPDATE claims the oldest queued ID, then commits before network or Docker work. SQLite keeps deployment simple but serializes writers. Polling adds latency.
4. The worker checks that the exact SHA is an ancestor of an allowed branch through GitHub's comparison API. It downloads a bounded ZIP for that SHA. A force-push that removes the commit can cause a safe rejection.
5. Docker runs the image's fixed entrypoint. The host drains both output streams while retaining at most 64 KiB per stream. An expired deadline kills the CLI and triggers forced container removal. Success requires exit code zero.
6. A running job can become passed, failed or timed_out once. The dashboard reads the latest 50 runs and loads logs on demand. The pass rate includes timeouts among completed runs. API connectivity does not indicate worker health.

The jobs table stores a numeric ID, commit SHA, status, UTC create/start/finish timestamps, elapsed milliseconds, exit code and both log streams. Duration covers the Docker command, excluding queue and checkout. Setup failures use zero duration and a null exit code. The deliveries table links a unique delivery and payload digest to a job. Use a fresh database if changing repositories.

## Local setup

Use Python 3.12 with SQLite 3.37+ and a local Docker engine running Linux containers. From the project root run

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q
docker build -t mini-ci-tests:local .
RUN_DOCKER_TESTS=1 python -m pytest tests/test_docker.py -q
```

The default suite uses temporary databases, signed synthetic events and local subprocesses. The optional tests substitute local files for GitHub and exercise actual containers. The image build needs internet access. Test containers run offline.

### Prepare the repository under test

Create a separate public GitHub repository named mini-ci-demo under your account. Upload only [calculator.py](demo/calculator.py) and [test_calculator.py](demo/test_calculator.py) at its root on main. Create a branch named demo from main. Restrict both branches to code you control. The worker uses unauthenticated public GitHub endpoints, so private repositories and large workloads are unsupported.

Copy .env.example to .env and replace YOUR_ACCOUNT with your GitHub username, matching capitalization. For webhooks, generate a secret with `python -c 'import secrets; print(secrets.token_hex(32))'` and paste it into CI_WEBHOOK_SECRET locally. Leave it empty for manual runs only. Never commit .env. Use only your own trusted shell assignments in this file.

### Run both processes

In terminal one, from the project root

```sh
source .venv/bin/activate
set -a
source .env
set +a
python -m uvicorn runner.main:app --host 127.0.0.1 --port 8000
```

In terminal two, from the same directory

```sh
source .venv/bin/activate
set -a
source .env
set +a
unset CI_WEBHOOK_SECRET
python -m runner.worker
```

Open [the dashboard](http://127.0.0.1:8000/) and select **New run**. Paste a full commit SHA from main. The [API docs](http://127.0.0.1:8000/docs) also support manual requests. Without repository and branch settings, job creation is disabled.

| Endpoint | Purpose |
| --- | --- |
| POST /api/jobs | Queue JSON such as `{"commit_sha":"<40 lowercase hex digits>"}` |
| GET /api/jobs?limit=50 | Recent summaries, up to 100 |
| GET /api/jobs/1 | Full job and logs |
| POST /webhooks/github | Signed pull_request events for opened, reopened and synchronize |

### Connect GitHub

GitHub cannot reach localhost directly. Use an HTTPS webhook relay or reverse proxy that forwards **only POST /webhooks/github** to the same path on 127.0.0.1:8791. Preserve the raw request body, signature, delivery and event headers. Keep the unauthenticated dashboard, manual API and docs private. Set the repository webhook to that HTTPS endpoint, JSON content, the same secret, TLS verification enabled and only pull request events. A signed ping is acknowledged and ignored. A push to an open PR generates synchronize. Standalone pushes do not trigger runs.

## Portfolio recording guide · 45 seconds

- **0–10 s** On demo, change the calculator to return a minus b. Open a PR into main. Show the new SHA entering the queue.
- **10–22 s** Open the red run. Point to the assertion, exit code and duration.
- **22–35 s** Restore addition and push to demo. Show the green run beside the original failure and highlight the different SHAs.
- **35–45 s** Redeliver the last webhook from GitHub. Show the duplicate response with the existing job ID and unchanged run count. Hide secrets and headers throughout.

Suggested closing line: “I built a queue, a worker and an isolated test environment to understand how a commit becomes a CI result.”

## Boundaries and tradeoffs

The container runs as UID 65534, with a read-only source mount and root filesystem, a 32 MiB temporary filesystem, no network, no capabilities, no Docker socket or host secrets, one CPU, 256 MiB memory and 64 processes. The default timeout is 30 seconds. Only use trusted code. Docker access gives the host worker substantial privileges. The archive limit is 10 MB and 2,000 entries. The image includes Pytest and the standard library, with no installation from repository files.

A missing image, API rate limit or rejected commit appears as a failed job. Check stderr. If a job stays queued, check the worker and shared database path. A killed worker can leave a running row or container behind. Automatic recovery, live log streaming and posting GitHub checks remain future work. Results appear locally.
