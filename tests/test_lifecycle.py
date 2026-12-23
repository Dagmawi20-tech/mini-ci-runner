import pytest

from runner.lifecycle import Status, transition


@pytest.mark.parametrize("current", list(Status))
@pytest.mark.parametrize("target", list(Status))
def test_job_transition(current, target):
    if current is Status.QUEUED:
        allowed = target in {Status.RUNNING, Status.CANCELLED}
    elif current is Status.RUNNING:
        allowed = target in {
            Status.PASSED,
            Status.FAILED,
            Status.TIMED_OUT,
            Status.CANCELLED,
        }
    else:
        allowed = False

    if allowed:
        assert transition(current, target) is target
    else:
        with pytest.raises(ValueError, match="Invalid job transition"):
            transition(current, target)
