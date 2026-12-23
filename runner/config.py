import os, re
from pathlib import Path
from dataclasses import dataclass, field

SHA = r"^[0-9a-f]{40}$"


@dataclass(frozen=True)
class Settings:
    db: Path = Path("runner.sqlite3")
    repo: str = ""
    branches: tuple[str, ...] = ()
    secret: str = field(default="", repr=False)
    timeout: int = 30
    demo: bool = False

    def __post_init__(self):
        if self.repo and not re.fullmatch(r"[\w-]+/[\w.-]+", self.repo, re.ASCII):
            raise ValueError("Expected owner/repository")
        if not 1 <= self.timeout <= 300:
            raise ValueError("Timeout must be 1–300 seconds")

    @property
    def enabled(self):
        return self.demo or bool(self.repo and self.branches)


def settings():
    return Settings(
        Path(os.getenv("CI_DB", "runner.sqlite3")),
        os.getenv("CI_REPO", ""),
        tuple(b.strip() for b in os.getenv("CI_BRANCHES", "").split(",") if b.strip()),
        os.getenv("CI_WEBHOOK_SECRET", ""),
        int(os.getenv("CI_TIMEOUT", "30")),
        os.getenv("CI_DEMO") == "1",
    )
