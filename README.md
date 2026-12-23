# Mini CI Runner

[![Runner CI](https://github.com/Dagmawi20-tech/mini-ci-runner/actions/workflows/ci.yml/badge.svg)](https://github.com/Dagmawi20-tech/mini-ci-runner/actions/workflows/ci.yml) · [MIT license](LICENSE) · [Contributing](CONTRIBUTING.md) · [Watch the 38-second replay](walkthrough.mp4)

What happens between a pull request and a green check? Run this small CI service on your computer and follow a test from the queue to its Docker logs. FastAPI receives events, SQLite keeps the history, and a separate worker runs Pytest.

![Local calculator dashboard showing two failed and two passed Docker runs](dashboard.jpg)

## Try it in one command

Install Docker Desktop with Linux containers or Docker Engine with the Compose v2 plugin. Start Docker. Fork the repository and clone your fork, or try the original directly.

```sh
git clone https://github.com/Dagmawi20-tech/mini-ci-runner.git
cd mini-ci-runner
docker compose up
```

Open **[127.0.0.1:8080](http://127.0.0.1:8080)** after the image build. The first startup queues a broken calculator and its fix. Both run in real disposable containers. The first test should fail and the second should pass. The one-time test-image service exits with code 0 when Pytest is ready. No GitHub login, token, Python installation or paid host is needed for the demo. The first build downloads dependencies.

1. Open the red row. The log shows why adding 2 and 3 produced −1.
2. Select **Run the fix** to run the corrected example again. IDs in this mode identify local fixtures.
3. Try the status filter, download a log or retry a run. Results survive restarts in a Docker volume.

![Failure details with the original Pytest assertion and exit code](failure.jpg)

Stop with Ctrl+C and `docker compose down`. To run in the background use `docker compose up -d`. If port 8080 is busy, set `MINICI_PORT=8081` in a local .env file. Windows users can run the commands in WSL2 with Docker Desktop integration. On Linux, use the standard local Docker socket. Remote daemons and nonstandard socket paths are not covered by this setup.

**Trust boundary.** Inspect a fork before starting it. The worker controls the local Docker daemon through its socket, which grants broad host privileges. Only run code you control. The tests themselves have no Docker socket, host checkout, credentials or network. The dashboard listens only on loopback. Never expose it through a public tunnel.

## Connect your own personal GitHub repository

This is optional. Use Python 3.12 on the host for the interactive wizard. The wizard uses only the standard library. Use a separate public Python repository you own. Copy [calculator.py](demo/calculator.py) and [test_calculator.py](demo/test_calculator.py) into its root for a minimal example. Create the head and base branches first, such as demo and main. Restrict pushes to trusted authors. Do not use the runner repository as the sample project.

1. Stop the demo with `docker compose down`. Create a short-lived [fine-grained personal access token](https://github.com/settings/personal-access-tokens/new) for **only the demo repository** with **Webhooks read and write** and required metadata access. No organization access is needed.
2. Run `python3 setup_runner.py`. Enter your exact personal owner/repository, approved branches and the token at the hidden prompt. The wizard checks the account and branch names, starts a Cloudflare Quick Tunnel, verifies a signed ping and registers a pull-request-only JSON webhook. It does not save the token. The tunnel provider receives the webhook traffic.
3. Open a PR from an approved branch into another approved branch. Push a fix and inspect both runs at [the dashboard](http://127.0.0.1:8080). Redeliver an event from GitHub to check that it returns the original job ID. PRs from forks are refused, even though anyone can fork the runner software itself.
4. Run `docker compose --profile github down` when finished. Run the wizard again on restart. The URL is temporary. The wizard updates its own saved webhook and leaves unrelated hooks alone. Delete the hook in GitHub when retiring the setup. Keep the ignored .mini-ci directory private. It holds a generated webhook secret and hook ID per repository. The Docker volume keeps demo and GitHub job databases separate.

Prefer no token? Use `python3 setup_runner.py --manual` and copy the verified URL and secret from the indicated private file into your repository webhook settings. Choose JSON, SSL verification and only pull request events. Continue to use manual mode for that hook. If DNS is slow, allow up to two minutes per address. After a timeout the wizard recreates only the tunnel and tries a fresh address, up to three addresses in total. If all three fail, check your DNS and Cloudflare connectivity before rerunning setup. The wizard will not register an unverified URL.

### If Cloudflare DNS fails

Run `python3 setup_runner.py --ssh` with OpenSSH installed and outbound TCP port 22 available. Add `--manual` to skip GitHub registration. This option uses [localhost.run](https://localhost.run/docs/) for HTTPS termination. That provider can see webhook payloads. Only the webhook listener is forwarded, via loopback port 8792. Set `MINICI_INGRESS_PORT` in your shell if the port is busy. The wizard checks the [SSH host key](https://localhost.run/docs/security/), disables SSH identity forwarding and verifies the public URL with a signed ping before contacting the GitHub webhook API.

Keep the terminal open while testing. Free addresses can rotate and deliveries can be delayed. Rerun setup to refresh the address. Press Ctrl+C to close the tunnel, then run `docker compose --profile github down`. When switching providers, stop the previous stack first.

A GitHub App is optional and separate from webhook registration. The Compose quickstart displays results locally. For commit checks, use the native setup and a dedicated app as described below. The original project's account and keys are never required.

## Test a checkout

With the Compose demo running and Python installed, run `python3 smoke_demo.py` to verify both real Docker results. [Runner CI](.github/workflows/ci.yml) also runs the API, worker and Docker tests on a clean Linux host. Without Docker, open [Preview.html](Preview.html) locally for a simulated dashboard. The [video](walkthrough.mp4) is a captioned replay of the original [demo PR](https://github.com/Dagmawi20-tech/mini-ci-demo/pull/1).

## Architecture

```mermaid
flowchart TD
    PR[GitHub pull request] -->|Signed POST| W[Webhook-only listener]
    W -->|Verify signature and both refs| API[FastAPI]
    M[Local manual request] --> API
    API -->|One transaction| DB[(SQLite jobs and deliveries)]
    DB -->|Claim oldest queued job| P[Python worker]
    P -->|Verify SHA and fetch source| G[Approved repository]
    P -->|Validated source via stdin| D[Disposable Docker container]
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
6. A running job can become passed, failed, timed_out or cancelled once. The dashboard reads the latest 50 runs and loads logs on demand. The pass rate includes timeouts among completed runs. API connectivity does not indicate worker health.

The jobs table stores a numeric ID, commit SHA, status, UTC create/start/finish timestamps, elapsed milliseconds, exit code and both log streams. Duration covers the Docker command, excluding queue and checkout. Setup failures use zero duration and a null exit code. The deliveries table links a unique delivery and payload digest to a job. Use a fresh database if changing repositories.

## Native setup for development and optional GitHub Checks

Use Python 3.12 with SQLite 3.38+ and a local Docker engine running Linux containers. From the project root run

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

## Operating the runner

### Upgrade an existing database

Drain old workers before upgrading. Stop the API and webhook listener, back up the database, then restart all three processes using the same database path. Initialization widens the status constraint in a transaction and checks foreign keys. It preserves job IDs, logs, and delivery links. Running jobs from before ownership tracking cannot be recovered automatically.

### Follow logs and control a job

Open a queued or running row. The browser subscribes to `GET /api/jobs/{id}/logs` using EventSource. A reconnect begins with a complete bounded snapshot and subsequent events contain stdout and stderr deltas. A reset replaces both buffers. The terminal event closes the stream. The worker uses unbuffered Python with Pytest capture disabled. Logs are plain text and limited to 64 KiB per stream.

**Cancel run** completes queued jobs immediately. For a running job it requests a stop, then the worker removes the container and records cancellation. A checkout already in progress may finish first. Cancellation wins if the request commits before the worker finalizes the result. A retry keeps the original immutable and records the parent ID on a new job for the same SHA.

| Local POST | Required headers |
| --- | --- |
| `/api/jobs/{id}/cancel` | `X-Runner-Action: cancel` |
| `/api/jobs/{id}/retry` | `X-Runner-Action: retry` and `Idempotency-Key: <unique-request-id>` |

Reuse the same key for retries of a single HTTP request. A new key means a new run. These controls are local only. Keep the dashboard and API off public networks.

### Worker recovery and capacity

Start a second worker by repeating the worker command in a separate terminal. Both workers must use the same local SQLite file, approved repository, branches and Docker engine. Two active jobs per database is the hard cap. Budget two CPUs, 512 MiB of container memory and 128 processes plus host overhead. Extra processes only poll. SQLite has a ten-second busy timeout, and the claim transaction commits before checkout.

Each claim stores a random owner, a unique container name and a heartbeat renewed every three seconds. After 30 seconds without renewal another worker can fence that owner, remove its container and mark the run failed with any partial logs. A failed cleanup retains the lease for another attempt. Recovery does not rerun source automatically. Use Retry after investigating the failure.

### Read the dashboard

Time windows filter by UTC creation time. The metrics cover every job in the window, while the list and chart use the newest 50 rows. Pass rate is passed divided by passed plus failed plus timed out. Cancelled and active jobs are excluded from both the denominator and duration metrics. P95 uses nearest rank. Average queue wait uses creation-to-start time for every started job, including active runs. An em dash means no eligible samples.

### Optional GitHub Checks

The local runner works without GitHub credentials. To enable reporting, use a dedicated GitHub App installed only on the personal demo repository. Grant Checks read/write and the required metadata permission. No organization installation or webhook subscription is needed for this reporter. Keep the private key outside the checkout and restrict its file permissions. Never pass the key to Docker, the API or workers.

From a separate terminal with the same CI_DB, CI_REPO and CI_BRANCHES exported, run

```sh
source .venv/bin/activate
python -m pip install -r requirements-checks.txt
export CI_CHECKS_REPO="$CI_REPO"
export CI_APP_ID="<app-id>"
export CI_INSTALLATION_ID="<installation-id>"
export CI_APP_KEY_FILE="/absolute/path/outside/the/project/app.pem"
python -m runner.checks
```

Run one reporter per local database. It requests a short-lived token restricted to the configured repository and Checks write permission. Only newly submitted jobs after enablement are recorded for reporting. Fast jobs can skip intermediate updates. The reporter persists a random external ID per job, reconciles the exact SHA before repeating a create, and patches the same remote check. Transient failures back off up to 60 seconds. GitHub availability does not block test execution. The test suite uses mocked GitHub responses and needs no production credentials.

## Portfolio recording guide · 45 seconds

- **0–10 s** On demo, change the calculator to return a minus b. Open a PR into main. Show the new SHA entering the queue.
- **10–22 s** Open the red run. Point to the assertion, exit code and duration.
- **22–35 s** Restore addition and push to demo. Show the green run beside the original failure and highlight the different SHAs.
- **35–45 s** Redeliver the last webhook from GitHub. Show the duplicate response with the existing job ID and unchanged run count. Hide secrets and headers throughout.

Suggested closing line: “I built a queue, a worker and an isolated test environment to understand how a commit becomes a CI result.”

## Boundaries and tradeoffs

The container runs as UID 65534, with a read-only root filesystem and a 32 MiB temporary filesystem for the disposable source copy, no network, no capabilities, no Docker socket or host secrets, one CPU, 256 MiB memory and 64 processes. The default timeout is 30 seconds. Only use trusted code. Docker access gives the host worker substantial privileges. The archive limit is 10 MB and 2,000 entries. The image includes Pytest and the standard library, with no installation from repository files.

A missing image, API rate limit or rejected commit appears as a failed job. Check stderr. If a job stays queued, check the worker and shared database path. If a worker dies, start another worker against the same database. Expired jobs are reconciled automatically. Results remain local unless you enable the Checks reporter.
