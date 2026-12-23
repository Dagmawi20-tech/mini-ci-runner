# Contributing to Mini CI Runner

Pick an issue and describe the behavior you want to change. Start a branch from main and keep each pull request focused on one issue. Include a regression test for a bug fix.

## Local checks

Use Python 3.12 and a local Docker engine. Run these commands from the repository root.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q --ignore=tests/test_docker.py
docker build -t mini-ci-tests:local .
RUN_DOCKER_TESTS=1 python -m pytest -q tests/test_docker.py
```

The tests use temporary databases and synthetic webhook signatures. No GitHub credentials or public tunnel are required. If you edit the dashboard, regenerate Preview.html with `python preview.py` and check the failed and passed examples.

## Review checklist

- Link the issue, describe the observed behavior and list the tests you ran.
- Keep .env, SQLite files, real payloads, tunnel URLs and credentials out of commits and screenshots.
- Preserve exact-commit checkout, repository and branch restrictions, signature verification and replay protection.
- Never mount the Docker socket, host credentials or a writable checkout in a test container. Use only controlled code on the local worker.
- Run contributor changes on GitHub-hosted runners with read-only permissions. Never run unreviewed PR code on the personal worker.
- Wait for CI and review the diff before merging. Update the README when setup or behavior changes.
