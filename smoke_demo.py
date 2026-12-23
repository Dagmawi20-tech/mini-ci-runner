"""Verify the running Compose demo from a fresh checkout, including real Pytest logs."""

import json
import os
import time
from urllib.request import urlopen
from urllib.error import URLError


def verify():
    url = "http://127.0.0.1:" + os.getenv("MINICI_PORT", "8080") + "/api/jobs"
    for _ in range(100):
        try:
            with urlopen(url, timeout=3) as response:
                data = json.load(response)
        except URLError:
            time.sleep(1)
            continue
        if not data.get("demo"):
            raise SystemExit("Expected a local demo, not a GitHub database.")
        if data["stats"]["active"] == 0 and len(data["jobs"]) >= 2:
            break
        time.sleep(1)
    else:
        raise SystemExit("Demo did not finish. Inspect docker compose logs worker.")
    for sha, result, expected in zip(
        data["demo"], ["failed", "passed"], ["assert -1 == 5", "1 passed"]
    ):
        job = next(j for j in data["jobs"] if j["commit_sha"] == sha)
        with urlopen(url + "/" + str(job["id"]), timeout=5) as response:
            detail = json.load(response)
        if detail["status"] != result or expected not in detail["stdout"]:
            raise SystemExit(f"Unexpected result for {sha}: {detail['stderr'][:200]}")
        print(f"Job #{job['id']} verified: {result}")


if __name__ == "__main__":
    verify()
