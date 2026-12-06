"""FastAPI entry point for the organizer API and same-origin dashboard."""

import json
import logging
import os
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from time import time
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AwareDatetime, Field, StringConstraints, TypeAdapter, model_validator
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .challenge import Challenge, Submission, WireModel, read_challenge, unique_object
from .errors import OrganizerError
from .openrouter import OpenRouterUsage
from .store import Principal, Store
from .writeups import read_writeups

MAX_BODY_BYTES = 2 * 1024 * 1024
DASHBOARD_BUILD = Path(__file__).with_name("dashboard_dist")
bearer = HTTPBearer(auto_error=False, scheme_name="OrganizerKey")
log = logging.getLogger(__name__)

type TeamID = Annotated[
    str, StringConstraints(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
]
type RetryKey = Annotated[str | None, Header(alias="Idempotency-Key", pattern=r"^[!-~]{1,128}$")]


class TeamName(WireModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class AnnouncementMessage(WireModel):
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


type InferenceKey = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^sk-or-v1-[a-f0-9]{64}$")
]


class NewTeam(TeamName):
    openrouter_api_key: InferenceKey


class TeamRepository(WireModel):
    github_repo_url: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            pattern=r"^https://github\.com/[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_.-]{1,100}$",
        ),
    ]


class OpenRouterKey(WireModel):
    openrouter_api_key: InferenceKey


class PresetTeamKeys(WireModel):
    openrouter_api_keys: Annotated[list[InferenceKey], Field(min_length=8, max_length=8)]


type Percentage = Annotated[float, Field(ge=0, le=100, strict=True)]
type ByteCount = Annotated[int, Field(ge=0, le=2**63 - 1, strict=True)]
type ResourceLabel = Annotated[str, StringConstraints(min_length=1, max_length=80)]


class NodeAssignment(WireModel):
    node_id: TeamID
    name: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9.-]{0,62}$")]
    ssh_host: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}$")]
    ssh_port: Annotated[int, Field(ge=1, le=65535, strict=True)]
    ssh_user: Annotated[str, StringConstraints(pattern=r"^[a-z_][a-z0-9_-]{0,31}$")]
    ssh_password: Annotated[str, StringConstraints(pattern=r"^[!-~]{12,256}$")]
    expires_at: AwareDatetime | None = None


class MemoryUsage(WireModel):
    used_bytes: ByteCount
    total_bytes: Annotated[ByteCount, Field(gt=0)]

    @model_validator(mode="after")
    def valid_usage(self):
        if self.used_bytes > self.total_bytes:
            raise ValueError("Used bytes exceed total bytes.")
        return self


class DiskUsage(MemoryUsage):
    label: ResourceLabel
    available_bytes: ByteCount


class GpuUsage(WireModel):
    index: Annotated[int, Field(ge=0, le=127, strict=True)]
    name: ResourceLabel
    utilization_percent: Percentage | None
    memory: MemoryUsage | None
    temperature_c: Annotated[int, Field(ge=-40, le=200, strict=True)] | None


class NodeMetrics(WireModel):
    cpu_percent: Percentage | None
    memory: MemoryUsage
    storage: Annotated[list[DiskUsage], Field(min_length=1, max_length=8)]
    gpus: Annotated[list[GpuUsage], Field(max_length=32)] | None


class RequestBoundary:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        received = 0
        started = False

        async def bounded_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > MAX_BODY_BYTES:
                    raise OrganizerError(413, "body_too_large", "JSON request is limited to 2 MiB.")
            return message

        async def secure_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
                headers["Content-Security-Policy"] = (
                    "default-src 'self'; img-src 'self' https:; object-src 'none'; "
                    "connect-src 'self' https://raw.githubusercontent.com; "
                    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
                )
            await send(message)

        try:
            await self.app(scope, bounded_receive, secure_send)
        except Exception as error:
            # Exception values may contain submitted payloads, keys, or private data.
            log.error("Organizer request failed (%s)", type(error).__name__)
            if started:
                raise RuntimeError("Organizer response failed after sending headers.") from None
            problem = OrganizerError(500, "internal_error", "Organizer request failed.")
            await problem.response()(scope, receive, secure_send)


def parse_body[T](data: bytes, model: type[T]) -> T:
    try:
        payload = json.loads(data.decode("utf-8"), object_pairs_hook=unique_object)
        return TypeAdapter(model).validate_python(payload)
    except (ValueError, OverflowError, RecursionError):
        raise OrganizerError(
            400, "invalid_request", "Invalid JSON or request shape. See the API guide."
        ) from None


async def read_body[T](request: Request, model: type[T]) -> T:
    if (
        request.headers.get("content-type", "").partition(";")[0].strip().lower()
        != "application/json"
    ):
        raise OrganizerError(415, "unsupported_content_type", "Use Content-Type: application/json.")
    return await run_in_threadpool(parse_body, await request.body(), model)


def create_app(
    challenge: Challenge | None = None,
    database: Path | None = None,
    admin_key: str | None = None,
    *,
    clock: Callable[[], float] = time,
    dashboard_build: Path = DASHBOARD_BUILD,
    public_cutoff: float | None = None,
) -> FastAPI:
    admin_key = admin_key if admin_key is not None else os.environ.get("GENEALOGY_ADMIN_KEY", "")
    if not (32 <= len(admin_key) <= 256 and all("!" <= char <= "~" for char in admin_key)):
        raise ValueError(
            "Set GENEALOGY_ADMIN_KEY to a high-entropy bearer key (32–256 visible ASCII characters)."
        )
    if challenge is None:
        path = os.environ.get("GENEALOGY_CHALLENGE")
        if not path:
            raise ValueError("Set GENEALOGY_CHALLENGE to the organizer challenge JSON file.")
        challenge = read_challenge(Path(path))
    if database is None:
        database = Path(os.environ.get("GENEALOGY_DATABASE", "data/organizer.sqlite3"))
    if public_cutoff is None and (configured_cutoff := os.environ.get("GENEALOGY_PUBLIC_CUTOFF")):
        try:
            cutoff = datetime.fromisoformat(configured_cutoff)
            if cutoff.utcoffset() is None:
                raise ValueError
            public_cutoff = cutoff.timestamp()
        except (ValueError, OverflowError):
            raise ValueError(
                "GENEALOGY_PUBLIC_CUTOFF must be an ISO 8601 time with an offset."
            ) from None
    store = Store(database, admin_key, challenge, clock=clock, public_cutoff=public_cutoff)
    openrouter = OpenRouterUsage(os.environ.get("OPENROUTER_MANAGEMENT_KEY", ""))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        store.open()
        yield

    app = FastAPI(
        title="Model Genealogy Evaluation Server",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    app.add_middleware(RequestBoundary)

    @app.exception_handler(OrganizerError)
    async def organizer_error(_request: Request, error: OrganizerError) -> JSONResponse:
        return error.response()

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, _error: RequestValidationError) -> JSONResponse:
        return OrganizerError(400, "invalid_request", "Invalid API parameter.").response()

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, error: HTTPException) -> JSONResponse:
        return OrganizerError(
            error.status_code, "http_error", "Unsupported endpoint or method."
        ).response()

    def principal(
        key: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> Principal:
        return store.authenticate(key.credentials if key else "")

    @app.get("/healthz")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/challenge")
    def manifest() -> dict[str, object]:
        return {**store.challenge.manifest(), **store.public_schedule()}

    @app.get("/v1/announcement")
    def announcement() -> dict[str, dict[str, str] | None]:
        return {"announcement": store.announcement()}

    @app.post("/v1/announcement", status_code=201)
    async def publish_announcement(
        request: Request, actor: Annotated[Principal, Depends(principal)]
    ) -> dict[str, dict[str, str]]:
        actor.require_admin()
        body = await read_body(request, AnnouncementMessage)
        published = await run_in_threadpool(store.publish_announcement, actor, body.message)
        return {"announcement": published}

    @app.delete("/v1/announcement", status_code=204)
    def clear_announcement(actor: Annotated[Principal, Depends(principal)]) -> Response:
        store.clear_announcement(actor)
        return Response(status_code=204)

    @app.get("/v1/me")
    def identity(actor: Annotated[Principal, Depends(principal)]) -> dict[str, str | None]:
        return {"role": "admin" if actor.is_admin else "team", "team_id": actor.team_id}

    @app.put("/v1/teams/{team_id}/node")
    async def assign_node(
        team_id: TeamID,
        request: Request,
        actor: Annotated[Principal, Depends(principal)],
    ) -> dict[str, str]:
        actor.require_admin()
        body = await read_body(request, NodeAssignment)
        command = (
            f"ssh -o PubkeyAuthentication=no -p {body.ssh_port} {body.ssh_user}@{body.ssh_host}"
        )
        expiry = body.expires_at.timestamp() if body.expires_at else None
        return await run_in_threadpool(
            store.assign_node,
            actor,
            team_id,
            body.node_id,
            body.name,
            command,
            body.ssh_password,
            expiry,
        )

    @app.get("/v1/teams/{team_id}/node-access")
    def node_access(
        team_id: TeamID, actor: Annotated[Principal, Depends(principal)]
    ) -> dict[str, object]:
        return store.node_access(actor, team_id)

    @app.put("/v1/nodes/{node_id}/metrics", status_code=204)
    async def report_node(
        node_id: TeamID,
        request: Request,
        key: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> Response:
        body = await read_body(request, NodeMetrics)
        await run_in_threadpool(
            store.report_node, node_id, key.credentials if key else "", body.model_dump_json()
        )
        return Response(status_code=204)

    @app.delete("/v1/teams/{team_id}/node", status_code=204)
    def unregister_node(
        team_id: TeamID, actor: Annotated[Principal, Depends(principal)]
    ) -> Response:
        store.unregister_node(actor, team_id)
        return Response(status_code=204)

    @app.post("/v1/teams", status_code=201)
    async def create_team(
        request: Request, actor: Annotated[Principal, Depends(principal)]
    ) -> JSONResponse:
        actor.require_admin()
        body = await read_body(request, NewTeam)
        await run_in_threadpool(openrouter.check_inference_key, body.openrouter_api_key)
        result = await run_in_threadpool(
            store.create_team, actor, body.name, body.openrouter_api_key
        )
        return JSONResponse(
            result, status_code=201, headers={"Location": f"/v1/teams/{result['id']}"}
        )

    @app.get("/v1/admin/preset-teams")
    def preset_teams(actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return {"items": store.preset_teams(actor)}

    @app.put("/v1/admin/preset-teams")
    async def prepare_preset_teams(
        request: Request, actor: Annotated[Principal, Depends(principal)]
    ) -> dict[str, object]:
        actor.require_admin()
        keys = (await read_body(request, PresetTeamKeys)).openrouter_api_keys
        if len(set(keys)) != len(keys):
            raise OrganizerError(
                400, "duplicate_openrouter_key", "Use a different OpenRouter key for each team."
            )
        for key in keys:
            await run_in_threadpool(openrouter.check_inference_key, key)
        return {"items": await run_in_threadpool(store.preset_teams, actor, keys)}

    @app.get("/v1/teams")
    def teams(actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return {"items": store.list_teams(actor)}

    @app.get("/v1/teams/{team_id}")
    def team(team_id: TeamID, actor: Annotated[Principal, Depends(principal)]) -> dict[str, object]:
        return store.get_team(actor, team_id)

    @app.patch("/v1/teams/{team_id}")
    async def rename(
        team_id: TeamID, request: Request, actor: Annotated[Principal, Depends(principal)]
    ) -> dict[str, object]:
        body = await read_body(request, TeamName)
        return await run_in_threadpool(store.edit_team, actor, team_id, name=body.name)

    @app.put("/v1/teams/{team_id}/repository")
    async def set_repository(
        team_id: TeamID,
        request: Request,
        key: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> dict[str, str]:
        token = key.credentials if key else ""
        machine = store.check_repository_setup_key(team_id, token)
        if not machine:
            (await run_in_threadpool(store.authenticate, token)).require_admin()
        body = await read_body(request, TeamRepository)
        if body.github_repo_url.rsplit("/", 1)[-1] in {".", ".."}:
            raise OrganizerError(400, "invalid_request", "Use the GitHub repository URL.")
        await run_in_threadpool(
            store.set_repository, Principal(), team_id, body.github_repo_url, once=machine
        )
        return {"github_repo_url": body.github_repo_url}

    @app.get("/v1/teams/{team_id}/repository-setup-key")
    def repository_setup_key(
        team_id: TeamID, actor: Annotated[Principal, Depends(principal)]
    ) -> dict[str, str]:
        actor.require_admin()
        store.get_team(actor, team_id)
        return {"repository_setup_key": store.repository_setup_key(team_id)}

    @app.put("/v1/teams/{team_id}/openrouter-key", status_code=204)
    async def assign_openrouter_key(
        team_id: TeamID, request: Request, actor: Annotated[Principal, Depends(principal)]
    ) -> Response:
        actor.require_admin()
        body = await read_body(request, OpenRouterKey)
        await run_in_threadpool(openrouter.check_inference_key, body.openrouter_api_key)
        await run_in_threadpool(store.set_openrouter_key, actor, team_id, body.openrouter_api_key)
        return Response(status_code=204)

    @app.get("/v1/teams/{team_id}/openrouter-usage")
    def openrouter_usage(
        team_id: TeamID, actor: Annotated[Principal, Depends(principal)]
    ) -> dict[str, object]:
        key_hash, api_key = store.openrouter_key(actor, team_id)
        if key_hash is None or not api_key:
            raise OrganizerError(
                409,
                "missing_openrouter_key",
                "OpenRouter key missing. An organizer must assign one.",
            )
        return {"usage": openrouter.for_key(key_hash, api_key)}

    @app.post("/v1/teams/{team_id}/api-key/rotate")
    def rotate(
        team_id: TeamID, actor: Annotated[Principal, Depends(principal)]
    ) -> dict[str, object]:
        return store.edit_team(actor, team_id)

    @app.delete("/v1/teams/{team_id}", status_code=204)
    def archive(team_id: TeamID, actor: Annotated[Principal, Depends(principal)]) -> Response:
        store.archive_team(actor, team_id)
        return Response(status_code=204)

    @app.post(
        "/v1/submissions",
        status_code=201,
        responses={
            200: {"description": "Public dry-run scores or idempotent replay"},
            403: {"description": "Organizer key or submissions closed"},
            429: {"description": "Team cooldown"},
        },
    )
    async def submit(
        request: Request,
        actor: Annotated[Principal, Depends(principal)],
        retry_key: RetryKey = None,
        dry_run: bool = False,
    ) -> JSONResponse:
        if not dry_run:
            await run_in_threadpool(store.check_submission_window, actor, retry_key)
        submission = await read_body(request, Submission)

        def process() -> JSONResponse:
            try:
                predictions = store.challenge.normalize(submission, public_only=dry_run)
            except ValueError as error:
                raise OrganizerError(400, "invalid_submission", str(error)) from None
            if dry_run:
                overall, student_scores = store.preview(actor, predictions)
                return JSONResponse(
                    {"public_score": overall, "public_student_scores": student_scores}
                )
            inserted, result = store.submit(actor, predictions, retry_key)
            return JSONResponse(result, status_code=201 if inserted else 200)

        return await run_in_threadpool(process)

    @app.get("/v1/teams/{team_id}/dashboard")
    def dashboard(
        team_id: TeamID, actor: Annotated[Principal, Depends(principal)]
    ) -> dict[str, object]:
        return store.dashboard(actor, team_id)

    @app.get("/v1/teams/{team_id}/submissions/{submission_id}")
    def detail(
        team_id: TeamID, submission_id: TeamID, actor: Annotated[Principal, Depends(principal)]
    ) -> dict[str, object]:
        return store.submission_detail(actor, team_id, submission_id)

    @app.get("/v1/admin/judging/{team_id}/history")
    def judging_history(
        team_id: TeamID, actor: Annotated[Principal, Depends(principal)]
    ) -> dict[str, object]:
        return store.judging_history(actor, team_id)

    @app.get("/v1/admin/judging/{team_id}/writeup")
    def judging_writeup(
        team_id: TeamID, actor: Annotated[Principal, Depends(principal)]
    ) -> dict[str, object]:
        actor.require_admin()
        team = store.get_team(actor, team_id)
        repo_url = team["github_repo_url"]
        return read_writeups(repo_url if isinstance(repo_url, str) else None)

    @app.get("/v1/admin/judging/{team_id}/submissions/{submission_id}")
    def judging_submission(
        team_id: TeamID, submission_id: TeamID, actor: Annotated[Principal, Depends(principal)]
    ) -> dict[str, object]:
        return store.submission_detail(actor, team_id, submission_id, include_private=True)

    @app.get("/v1/live-results")
    def public_results() -> dict[str, object]:
        return {"best_public_scores": store.public_results()}

    @app.get("/v1/admin/standings")
    def standings(
        actor: Annotated[Principal, Depends(principal)], history: bool = False
    ) -> dict[str, object]:
        return {"items": store.standings(actor, include_history=history)}

    @app.get("/", include_in_schema=False)
    @app.get("/dashboard", include_in_schema=False)
    @app.get("/admin", include_in_schema=False)
    @app.get("/compare", include_in_schema=False)
    @app.get("/judging", include_in_schema=False)
    @app.get("/results", include_in_schema=False)
    @app.get("/guide", include_in_schema=False)
    def shell() -> FileResponse:
        path = dashboard_build / "index.html"
        if not path.is_file():
            raise OrganizerError(
                503, "dashboard_unavailable", "Build the dashboard before opening this page."
            )
        return FileResponse(path)

    app.mount("/assets", StaticFiles(directory=dashboard_build / "assets", check_dir=False))
    return app
