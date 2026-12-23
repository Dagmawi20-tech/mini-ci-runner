"""Fetch public, approved source. Never run repository code on the host."""

import io, os, selectors, subprocess, time, uuid, zipfile
from pathlib import Path
from urllib.parse import quote
from tempfile import TemporaryDirectory, TemporaryFile
import httpx
from .lifecycle import Status


class CleanupPending(RuntimeError):
    """Leave the lease in place for recovery after a Docker outage."""


LIMIT = 65536
MAX_SOURCE = 10_000_000


def extract(data, root):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        files = archive.infolist()
        if len(files) > 2000 or sum(f.file_size for f in files) > MAX_SOURCE:
            raise ValueError("Demo repository too large")
        for f in files:
            if f.is_dir():
                continue
            parts = f.filename.split("/")[1:]
            if (
                not parts
                or any(p in ("", ".", "..") for p in parts)
                or (f.external_attr >> 16) & 0o170000 == 0o120000
            ):
                raise ValueError("Invalid archive entry")
            dest = root.joinpath(*parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as out:
                out.write(archive.read(f))
            dest.chmod(0o444)
        for d in root.rglob("*"):
            if d.is_dir():
                d.chmod(0o755)
        root.chmod(0o755)


def checkout(cfg, sha, root):
    if cfg.demo:
        from .demo import materialize

        return materialize(sha, root)
    with httpx.Client(timeout=10, trust_env=False) as client:
        for branch in cfg.branches:
            url = f"https://api.github.com/repos/{cfg.repo}/compare/{sha}...{quote(branch, safe='')}"
            response = client.get(url, params={"per_page": 1})
            if response.status_code == 404:
                continue
            response.raise_for_status()
            if response.json()["merge_base_commit"]["sha"] == sha:
                break
        else:
            raise ValueError("Commit is not on an approved branch")
        data = bytearray()
        with client.stream(
            "GET", f"https://codeload.github.com/{cfg.repo}/zip/{sha}"
        ) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes(65536):
                if len(data) + len(chunk) > MAX_SOURCE:
                    raise ValueError("Download too large")
                data.extend(chunk)
        extract(data, root)


def capture(
    command, timeout, on_log=None, stopped=lambda: False, source=subprocess.DEVNULL
):
    def render(buf):
        if len(buf) > LIMIT:
            buf = buf[: LIMIT - 16] + b"\n[truncated]"
        return buf.decode("utf8", "replace").encode()[:LIMIT].decode("utf8", "ignore")

    next_poll = 0.0
    last = -1.0
    dirty = False
    logs = [bytearray(), bytearray()]
    start = time.monotonic()
    with (
        subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=source,
        ) as proc,
        selectors.DefaultSelector() as sel,
    ):
        sel.register(proc.stdout, selectors.EVENT_READ, 0)
        sel.register(proc.stderr, selectors.EVENT_READ, 1)
        try:
            while sel.get_map():
                poll = time.monotonic() >= next_poll
                if poll:
                    next_poll = time.monotonic() + 0.1
                if poll and stopped():
                    proc.kill()
                    proc.wait()
                    return dict(
                        result=Status.CANCELLED,
                        exit_code=None,
                        duration_ms=int((time.monotonic() - start) * 1000),
                        stdout=render(logs[0]),
                        stderr=render(logs[1]),
                    )
                left = timeout - (time.monotonic() - start)
                if left <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                for key, _ in sel.select(min(left, 0.1)):
                    chunk = os.read(key.fd, 16384)
                    if not chunk:
                        sel.unregister(key.fd)
                    buf = logs[key.data]
                    dirty |= bool(chunk) and len(buf) <= LIMIT
                    buf.extend(chunk[: LIMIT + 1 - len(buf)])
                if on_log and dirty and time.monotonic() - last >= 0.1:
                    on_log(render(logs[0]), render(logs[1]))
                    last = time.monotonic()
                    dirty = False
            code = proc.wait(timeout=max(0, timeout - (time.monotonic() - start)))
            status = Status.PASSED if code == 0 else Status.FAILED
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            status, code = Status.TIMED_OUT, None
        finally:
            if proc.poll() is None:
                proc.kill()

    return dict(
        result=status,
        exit_code=code,
        duration_ms=int((time.monotonic() - start) * 1000),
        stdout=render(logs[0]),
        stderr=render(logs[1]),
    )


def execute(
    cfg, sha, on_log=None, *, name=None, allowed=lambda: True, stopped=lambda: False
):
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        checkout(cfg, sha, root)
        if not allowed() or stopped():
            raise RuntimeError("Worker no longer owns this job")
        name = name or "mini-ci-" + uuid.uuid4().hex
        command = [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--name",
            name,
            "--network=none",
            "--env",
            "PYTHONUNBUFFERED=1",
            "--env",
            "PYTEST_ADDOPTS=-s",
            "--user=65534:65534",
            "--cpus=1",
            "--memory=256m",
            "--memory-swap=256m",
            "--pids-limit=64",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=32m",
            "--log-driver=none",
            "-i",
            "--entrypoint",
            "python",
            "mini-ci-tests:local",
            "-B",
            "-c",
            "import io,os,sys,zipfile; "
            "zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())).extractall('/tmp/source'); "
            "os.chdir('/tmp/source'); "
            "os.execl(sys.executable,'python','-B','-m','pytest','-q','-p','no:cacheprovider')",
        ]
        try:
            # The worker and daemon need not share a filesystem. Only regular
            # files from the validated checkout cross into the disposable tmpfs.
            with TemporaryFile() as bundle:
                with zipfile.ZipFile(bundle, "w") as archive:
                    for item in root.rglob("*"):
                        if item.is_file() and not item.is_symlink():
                            archive.write(item, item.relative_to(root))
                bundle.seek(0)
                result = capture(
                    command, cfg.timeout, on_log=on_log, stopped=stopped, source=bundle
                )
        finally:
            from .leases import remove_orphan

            try:
                remove_orphan(name)
            except (RuntimeError, subprocess.TimeoutExpired) as exc:
                raise CleanupPending(name) from exc
        return result
