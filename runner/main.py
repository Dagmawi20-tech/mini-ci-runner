from contextlib import asynccontextmanager
from pathlib import Path
import hashlib, hmac, re
from .analytics import history
from .demo import seed, fixtures

from fastapi import FastAPI, HTTPException, Request, Query
from fastapi.responses import FileResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel, Field, ValidationError
from .config import SHA, settings
from .database import connect, initialize
from .jobs import create_job, get_job


class Manual(BaseModel, extra="forbid"):
    commit_sha: str = Field(pattern=SHA)


class Repo(BaseModel):
    full_name: str


class Ref(BaseModel):
    repo: Repo
    ref: str
    sha: str = Field(pattern=SHA)


class Pull(BaseModel):
    head: Ref
    base: Ref


class Event(BaseModel):
    repository: Repo
    pull_request: Pull
    action: str


def build_app(cfg):
    @asynccontextmanager
    async def lifespan(app):
        initialize(cfg.db)
        if cfg.demo:
            with connect(cfg.db) as db:
                seed(db)
        yield

    app = FastAPI(title="Mini CI Runner", lifespan=lifespan)
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"]
    )

    @app.get("/")
    def dashboard():
        return FileResponse(Path(__file__).with_name("index.html"))

    @app.get("/api/jobs")
    def listing(
        limit: int = Query(50, ge=1, le=100), hours: int = Query(0, ge=0, le=8760)
    ):
        with connect(cfg.db) as db:
            jobs, stats = history(db, hours, limit)
        return dict(
            repository="Local calculator" if cfg.demo else cfg.repo,
            demo=list(fixtures()) if cfg.demo else [],
            configured=cfg.enabled,
            jobs=jobs,
            stats=stats,
        )

    @app.get("/api/jobs/{job_id}")
    def detail(job_id: int):
        with connect(cfg.db) as db:
            job = get_job(db, job_id)
        if not job:
            raise HTTPException(404, "Unknown job")
        return job

    @app.post("/api/jobs", status_code=201)
    def manual(body: Manual, request: Request):
        if request.headers.get("origin") not in (
            None,
            str(request.base_url).rstrip("/"),
        ):
            raise HTTPException(403, "Local requests only")
        if not cfg.enabled:
            raise HTTPException(503, "Configure repository and branches first")
        if cfg.demo and body.commit_sha not in fixtures():
            raise HTTPException(422, "Unknown demo fixture")
        with connect(cfg.db) as db:
            return create_job(db, body.commit_sha)

    @app.post("/webhooks/github")
    async def receive(request: Request):
        if cfg.demo or not cfg.enabled or not cfg.secret:
            raise HTTPException(503, "Webhook disabled")
        data = bytearray()
        async for part in request.stream():
            if len(data) + len(part) > 1048576:
                raise HTTPException(413)
            data.extend(part)
        expected = "sha256=" + hmac.digest(cfg.secret.encode(), data, "sha256").hex()
        if not hmac.compare_digest(
            expected.encode(), request.headers.get("x-hub-signature-256", "").encode()
        ):
            raise HTTPException(401, "Invalid signature")
        if request.headers.get("x-github-event") != "pull_request":
            return {"ignored": True}
        delivery = request.headers.get("x-github-delivery", "")
        if not re.fullmatch(r"[A-Za-z0-9-]{1,100}", delivery):
            raise HTTPException(400, "Invalid delivery ID")
        try:
            event = Event.model_validate_json(bytes(data))
        except ValidationError:
            raise HTTPException(400, "Invalid pull request")
        if event.action not in ("opened", "reopened", "synchronize"):
            return {"ignored": True}
        pr = event.pull_request
        if event.repository.full_name != cfg.repo or any(
            ref.repo.full_name != cfg.repo or ref.ref not in cfg.branches
            for ref in (pr.head, pr.base)
        ):
            raise HTTPException(403, "Unapproved repository or branch")
        digest = hashlib.sha256(data).hexdigest()
        with connect(cfg.db) as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT job_id FROM deliveries WHERE delivery_id=? OR payload_hash=?",
                (delivery, digest),
            ).fetchone()
            if old:
                return dict(job_id=old[0], duplicate=True)
            job = create_job(db, pr.head.sha)
            db.execute(
                "INSERT INTO deliveries VALUES (?,?,?)", (delivery, digest, job.id)
            )
            return dict(job_id=job.id, duplicate=False)

    from .controls import install_controls

    install_controls(app, cfg)
    from .stream import install

    install(app, cfg)
    return app


app = build_app(settings())
