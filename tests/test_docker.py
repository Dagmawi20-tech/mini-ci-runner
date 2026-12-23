"""Opt in after building the local image. No GitHub connection required."""

import os
import pytest
from runner import executor
from runner.config import Settings


@pytest.mark.skipif(
    os.getenv("RUN_DOCKER_TESTS") != "1", reason="requires local Docker image"
)
@pytest.mark.parametrize(
    "body,expected",
    [
        ("assert True", "passed"),
        ("assert False", "failed"),
        ("import time; time.sleep(60)", "timed_out"),
    ],
)
def test_real_container(monkeypatch, body, expected):
    def fixture(cfg, sha, root):
        root.chmod(0o755)
        file = root / "test_demo.py"
        file.write_text("def test_demo():\n    " + body + "\n")
        file.chmod(0o444)

    monkeypatch.setattr(executor, "checkout", fixture)
    result = executor.execute(Settings(timeout=5), "a" * 40)
    assert result["result"] == expected, result
