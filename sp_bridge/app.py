import os
import re
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from secrets import compare_digest
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__
from .agent import create_mcp
from .desktop import BridgeError, desktop_session
from .models import (
    ArchiveResult,
    CalendarDay,
    CaptureInput,
    CaptureResult,
    CreateInput,
    CreateRepeatInput,
    DayTime,
    DayTimeInput,
    EndRepeatResult,
    ErrorResponse,
    FinishInput,
    FinishResult,
    FocusState,
    Identifier,
    LogTimeInput,
    PauseInput,
    PauseResult,
    Project,
    ProjectNote,
    RepeatChanges,
    RepeatRule,
    Search,
    SetDoneInput,
    SimpleCounter,
    StartInput,
    StartResult,
    Status,
    Task,
    TaskDetail,
    TaskPage,
    TaskSource,
    UpdateInput,
)
from .profiles import Profile, ProfileStore
from .workflow import CreationJournal, Workflow


@dataclass(frozen=True)
class Settings:
    desktop_token: str = field(repr=False)
    bridge_token: str = field(repr=False)
    journal_path: Path = Path(".bridge-state/creations.sqlite3")
    profile: Profile | None = None

    @classmethod
    def from_environment(cls) -> "Settings":
        return cls(os.environ.get("SP_API_TOKEN", ""), os.environ.get("SP_BRIDGE_TOKEN", ""))

    def __post_init__(self) -> None:
        if not self.desktop_token or not self.desktop_token.isascii() or not self.desktop_token.isprintable():
            raise ValueError("Set SP_API_TOKEN to the access token from Super Productivity's local REST API.")
        if not re.fullmatch(r"[A-Za-z0-9._~-]{24,256}", self.bridge_token):
            raise ValueError("Set SP_BRIDGE_TOKEN to a random URL-safe token of at least 24 characters.")
        if self.desktop_token == self.bridge_token:
            raise ValueError("SP_BRIDGE_TOKEN must differ from SP_API_TOKEN.")


def error_response(error: BridgeError) -> JSONResponse:
    body = ErrorResponse(error=error.detail).model_dump(exclude_none=True)
    return JSONResponse(body, status_code=error.status)


def create_app(
    settings: Settings | None = None, *, desktop_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    settings = settings or Settings.from_environment()
    profile = settings.profile or ProfileStore(
        settings.journal_path.parent, legacy=settings.journal_path.exists(),
    ).load()

    def workflow() -> Workflow:
        return app.state.workflow

    mcp = create_mcp(workflow, profile)
    mcp_app = mcp.streamable_http_app(stateless_http=True, json_response=True, max_request_body_size=65536)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        journal = CreationJournal(settings.journal_path)
        async with desktop_session(settings.desktop_token, transport=desktop_transport) as desktop, mcp.session_manager.run():
            app.state.workflow = Workflow(desktop, journal, profile)
            yield

    app = FastAPI(
        title="Super Productivity Work Sessions", version=__version__, lifespan=lifespan,
        docs_url=None, redoc_url=None,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    token = settings.bridge_token.encode("ascii")

    @app.middleware("http")
    async def protect_local_api(request: Request, call_next):
        if "origin" in request.headers:
            return error_response(BridgeError(403, "BROWSER_ORIGIN_BLOCKED", "Use a local API or MCP client."))
        public = request.method == "GET" and request.url.path in {"/health", "/openapi.json"}
        if not public:
            scheme, _, credential = request.headers.get("authorization", "").partition(" ")
            if scheme.lower() != "bearer" or not compare_digest(credential.encode("utf-8"), token):
                response = error_response(BridgeError(401, "BRIDGE_AUTH_REQUIRED", "Supply the bridge bearer token."))
                response.headers["WWW-Authenticate"] = "Bearer"
                return response
        return await call_next(request)

    @app.exception_handler(BridgeError)
    async def handle_bridge_error(request: Request, error: BridgeError) -> JSONResponse:
        return error_response(error)

    @app.exception_handler(RequestValidationError)
    async def handle_bad_input(request: Request, error: RequestValidationError) -> JSONResponse:
        return error_response(BridgeError(422, "INVALID_INPUT", error.errors()[0]["msg"]))

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    api = APIRouter(
        dependencies=[Depends(HTTPBearer(auto_error=False))],
        responses={status: {"model": ErrorResponse} for status in (401, 403, 404, 409, 422, 502, 503, 504)},
    )

    if profile.allows("capture_inbox"):
        @api.post("/tasks")
        async def capture_task(command: CaptureInput) -> CaptureResult:
            return await workflow().capture_task(command)
    else:
        _register_work_routes(api, workflow)

    app.include_router(api)
    app.mount("/", mcp_app)
    return app


def _register_work_routes(api: APIRouter, workflow: Callable[[], Workflow]) -> None:
    @api.get("/status")
    async def get_status() -> Status:
        return await workflow().desktop.status()

    @api.get("/focus")
    async def get_focus_state() -> FocusState:
        return await workflow().desktop.focus_state()

    @api.get("/projects")
    async def list_projects() -> list[Project]:
        return await workflow().desktop.projects()

    @api.get("/notes")
    async def list_notes(project_id: Identifier) -> list[ProjectNote]:
        return await workflow().list_notes(project_id)

    @api.get("/notes/{note_id}")
    async def get_note(note_id: Identifier) -> ProjectNote:
        return await workflow().get_note(note_id)

    @api.get("/simple-counters")
    async def list_simple_counters() -> list[SimpleCounter]:
        return await workflow().list_simple_counters()

    @api.get("/simple-counters/{counter_id}")
    async def get_simple_counter(counter_id: Identifier) -> SimpleCounter:
        return await workflow().get_simple_counter(counter_id)

    @api.get("/tags")
    async def list_tags() -> list[Project]:
        return await workflow().desktop.tags()

    @api.get("/tasks")
    async def list_tasks(
        query: Search | None = None, project_id: Identifier | None = None,
        include_done: bool = False, limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0)] = 0,
        tag_id: Identifier | None = None, today_only: bool = False, source: TaskSource = "active",
    ) -> TaskPage:
        return await workflow().list_tasks(
            query, project_id, include_done, limit, offset, tag_id=tag_id, today_only=today_only, source=source,
        )

    @api.post("/tasks")
    async def create_task(command: CreateInput) -> Task:
        return await workflow().create_task(command)

    @api.get("/tasks/{task_id}")
    async def get_task(
        task_id: Identifier, source: TaskSource = "active", include_issue_url: bool = False,
    ) -> TaskDetail:
        return await workflow().desktop.task(task_id, source, include_issue_url=include_issue_url)

    @api.patch("/tasks/{task_id}")
    async def update_task(task_id: Identifier, command: UpdateInput) -> Task:
        return await workflow().update_task(task_id, command)

    @api.put("/tasks/{task_id}/done")
    async def set_task_done(task_id: Identifier, command: SetDoneInput) -> Task:
        return await workflow().set_task_done(task_id, command.is_done)

    @api.post("/tasks/{task_id}/archive")
    async def archive_task(task_id: Identifier) -> ArchiveResult:
        return await workflow().set_archived(task_id, True)

    @api.post("/tasks/{task_id}/restore")
    async def restore_task(task_id: Identifier) -> ArchiveResult:
        return await workflow().set_archived(task_id, False)

    @api.get("/tasks/{task_id}/time")
    async def get_day_time(task_id: Identifier, day: CalendarDay) -> DayTime:
        return await workflow().get_day_time(task_id, day)

    @api.post("/tasks/{task_id}/time")
    async def log_time(task_id: Identifier, command: LogTimeInput) -> DayTime:
        return await workflow().log_time(task_id, command)

    @api.put("/tasks/{task_id}/time")
    async def set_day_time(task_id: Identifier, command: DayTimeInput) -> DayTime:
        return await workflow().set_day_time(task_id, command)

    @api.get("/repeat-rules")
    async def list_repeat_rules(project_id: Identifier | None = None) -> list[RepeatRule]:
        return await workflow().list_repeat_rules(project_id)

    @api.post("/repeat-rules")
    async def create_repeat_rule(command: CreateRepeatInput) -> RepeatRule:
        return await workflow().create_repeat_rule(command)

    @api.patch("/repeat-rules/{rule_id}")
    async def update_repeat_rule(rule_id: Identifier, changes: RepeatChanges) -> RepeatRule:
        return await workflow().update_repeat_rule(rule_id, changes)

    @api.delete("/repeat-rules/{rule_id}")
    async def end_repeat_rule(rule_id: Identifier) -> EndRepeatResult:
        return await workflow().end_repeat_rule(rule_id)

    @api.post("/work/start")
    async def start_work(command: StartInput) -> StartResult:
        return await workflow().start_work(command)

    @api.post("/work/pause")
    async def pause_work(command: PauseInput) -> PauseResult:
        return await workflow().pause_work(command.task_id)

    @api.post("/work/finish")
    async def finish_work(command: FinishInput) -> FinishResult:
        return await workflow().finish_work(command)
