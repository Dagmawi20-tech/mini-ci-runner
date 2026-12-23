"""Build a standalone dashboard preview with explicitly simulated data."""

from pathlib import Path
from runner.analytics import summarize
import json, hashlib, datetime

root = Path(__file__).parent
jobs = []
for i in range(48):
    state = (
        "failed" if i in (1, 6, 7, 24, 33, 38) else "timed_out" if i == 15 else "passed"
    )
    jobs.append(
        dict(
            id=128 - i,
            status=state,
            commit_sha=hashlib.sha1(str(i).encode()).hexdigest(),
            created_at=(
                datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=17 * i)
            ).isoformat(),
            duration_ms=30000 if state == "timed_out" else 4500 + (i * 1847) % 12100,
            exit_code={"passed": 0, "failed": 1, "timed_out": None}[state],
            stdout={
                "passed": ".   [100%]\n1 passed",
                "failed": "F   [100%]\nFAILED test_calculator.py::test_add\nE   assert -1 == 5",
                "timed_out": "Collecting tests…",
            }[state],
            stderr="Time limit exceeded" if state == "timed_out" else "",
        )
    )
for j in jobs:
    j["started_at"] = (
        datetime.datetime.fromisoformat(j["created_at"])
        + datetime.timedelta(milliseconds=350 + j["id"] * 3)
    ).isoformat()
windows = {
    str(h): summarize([j for i, j in enumerate(jobs) if h == 0 or i * 17 <= h * 60])
    for h in [0, 1, 24, 168, 720]
}
raw = (root / "runner/index.html").read_text()
(root / "Preview.html").write_text(
    raw.replace(
        "const sample=null;",
        "const sample="
        + json.dumps(
            dict(
                repository="sample / mini-ci-demo",
                jobs=jobs,
                configured=False,
                windows=windows,
            )
        )
        + ";",
    )
)
