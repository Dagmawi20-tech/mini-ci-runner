import asyncio, json, sys
from unittest.mock import AsyncMock
from runner.database import initialize, connect
from runner.jobs import create_job, claim_next, finish_job
from runner.stream import publish, events, LIMIT
from runner.executor import capture
from runner.lifecycle import Status


def test_stream_reconnect_and_finish(tmp_path):
    path = tmp_path / "db"
    initialize(path)
    with connect(path) as db:
        create_job(db, "a" * 40)
        claim_next(db)

    async def run():
        req = AsyncMock()
        req.is_disconnected.return_value = False

        async def frame(gen):
            return json.loads((await anext(gen))[6:])

        gen = events(path, 1, req)
        publish(path, 1, "<script>", "error")
        assert (await frame(gen))["reset"]
        publish(path, 1, "<script>ok", "error!")
        d = await frame(gen)
        assert not d["reset"] and (d["stdout"], d["stderr"]) == ("ok", "!")
        req.is_disconnected.return_value = True
        assert await anext(gen, None) is None
        req.is_disconnected.return_value = False
        gen = events(path, 1, req)
        assert (await frame(gen))["stdout"] == "<script>ok"
        publish(path, 1, "é" * LIMIT, "x" * 100000)
        d = await frame(gen)
        assert len(d["stdout"].encode()) == len(d["stderr"]) == LIMIT
        with connect(path) as db:
            finish_job(db, 1, Status.PASSED, exit_code=0, duration_ms=3, stdout="ok")
            assert not db.execute("SELECT * FROM live_logs").fetchall()
        assert (await frame(gen))["done"]
        assert await anext(gen, None) is None

    asyncio.run(run())


def test_live_before_exit():
    frames = []
    result = capture(
        [
            sys.executable,
            "-u",
            "-c",
            "import time,sys;print('early');time.sleep(.35);print('late',file=sys.stderr)",
        ],
        3,
        lambda *s: frames.append(s),
    )
    assert frames[0] == ("early\n", "") and result["stderr"] == "late\n"
