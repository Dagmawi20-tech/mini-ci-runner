"""Allowed state changes for one CI job."""

from enum import StrEnum


class Status(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


_ALLOWED = {
    Status.QUEUED: {Status.RUNNING, Status.CANCELLED},
    Status.RUNNING: {Status.PASSED, Status.FAILED, Status.TIMED_OUT, Status.CANCELLED},
    Status.CANCELLED: set(),
    Status.PASSED: set(),
    Status.FAILED: set(),
    Status.TIMED_OUT: set(),
}


def transition(current: Status, target: Status) -> Status:
    """Return the validated next status without changing stored job data."""
    if target not in _ALLOWED[current]:
        raise ValueError(f"Invalid job transition from {current} to {target}")
    return target
