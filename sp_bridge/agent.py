from collections.abc import Awaitable, Callable
from typing import Annotated, Any, TypeVar

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, StrictBool, ValidationError

from . import __version__
from .desktop import BridgeError
from .models import (
    CreateInput,
    FinishInput,
    FinishResult,
    Identifier,
    Notes,
    PauseResult,
    Project,
    Search,
    StartInput,
    StartResult,
    Status,
    Summary,
    Task,
    TaskPage,
    Title,
    UpdateInput,
)
from .workflow import Workflow

T = TypeVar("T")
InputModel = TypeVar("InputModel", bound=BaseModel)
PageSize = Annotated[int, Field(ge=1, le=100)]
Offset = Annotated[int, Field(ge=0)]

TASK_WORKFLOW = """Draft and polish Super Productivity tasks from the user's brief.

Language: write task titles and checklist items in Persian (فارسی), even when the brief is in
English. Keep technical terms and acronyms in English, such as SSO, API, Session, and Access Token.
Use the standard English spelling for technical terms and retain the exact spelling and case of
code identifiers, commands, filenames, and URLs.

Title: keep an exact title the user supplies when it follows the language rule. Otherwise write
a concise Persian title that names the work and its scope, with technical terms in English.

Description: use one actionable Markdown checkbox per line. Start each new item with `- [ ]`.
Use `- [x]` for work the user confirmed is complete and for existing checked items. Put relevant
links and context inside the items. Keep the description a checklist from the first line to the last.
Example item: `- [ ] بررسی ایجاد Session پس از ورود با SSO`.

Create: turn the brief into a specific title and checklist. Use facts the
user supplied or work you directly observed, and ask about gaps that materially affect the task.
Look up a named project or use the Inbox. When asked for a child task, select the parent and pass
parent_task_id so the child inherits its project. Call create_task with a fresh request ID such as a UUID.
For retries reuse the original request ID and fields. If the outcome is uncertain, search by title
to locate the task before attempting another create.

Polish: search by title and ask the user to choose if multiple results fit. For completed items
still in the active list, search with include_done=true. Read the selected task with get_task
before editing it. Retain its facts, links and checklist state, and send only the fields the user
asked to change. Confirm the saved title or notes after the write.

Completion: when asked to mark a task done or reopen it, call set_task_done on the selected task ID.
Use is_done=true to mark done or is_done=false to reopen, and report the saved state.

Tracking: when explicitly asked to start or stop the timer for an existing task, resolve its ID and
call start_timer or stop_timer. Use get_status to verify the current task and any SuperSync tracking.
If there is a conflict, report the active task or device and leave the timer alone.
"""

WORK_SESSION = """Manage a timer only when the user explicitly requests tracking, pausing, or ending a tracked session.

Start: turn the user's brief into a short provisional title. Search if they mean an existing
task and ask for clarification if more than one match is plausible. Look up an explicitly named
project, or use the Inbox by default. Call start_work with the selected task ID, or with the title
and a fresh opaque request ID such as a UUID. Retain the task ID for pause, resume and finish.
If a call fails after creation, use the returned task ID or retry with the same request ID and
input. If creation might have succeeded without an ID, search and verify before creating again.

Pause or resume: use pause_work for the selected task ID, and start_work with that ID to resume.
If there is a timer conflict, tell the user which timer is active and ask before changing it.

Finish: draft a specific title and a short Markdown summary of what changed, what was verified,
and any relevant follow-up. Use only facts the user supplied or work you directly observed.
Ask for missing details when they affect the record. Call finish_work on the selected ID when the
user asks to finish, or set mark_done=false when they only want to end this session. The tool
preserves prior notes and uses the desktop app's time record. Report the saved title and tracked time.
"""


async def _invoke(operation: Awaitable[T]) -> T:
    try:
        return await operation
    except BridgeError as error:
        raise ToolError(error.detail.model_dump_json(exclude_none=True)) from None


def _parse(model: type[InputModel], **values: Any) -> InputModel:
    try:
        return model(**values)
    except ValidationError as error:
        raise ToolError(error.errors(include_input=False)[0]["msg"]) from None


def create_mcp(workflow: Callable[[], Workflow], *, task_only: bool = False) -> MCPServer:
    server = MCPServer(
        "Super Productivity Tasks" if task_only else "Super Productivity Work Sessions",
        instructions=TASK_WORKFLOW if task_only else f"{TASK_WORKFLOW}\n{WORK_SESSION}",
        version=__version__,
        log_level="WARNING",
    )
    read_only = ToolAnnotations(read_only_hint=True, open_world_hint=False)

    @server.prompt()
    def task_workflow() -> str:
        """Draft an open task or polish the title and notes of an existing task."""
        return TASK_WORKFLOW

    @server.tool(annotations=read_only)
    async def get_status() -> Status:
        """Check desktop connectivity and see the current local task or SuperSync timer on another device."""
        return await _invoke(workflow().desktop.status())

    @server.tool(annotations=read_only)
    async def list_tasks(
        query: Search | None = None, project_id: Identifier | None = None,
        include_done: bool = False, limit: PageSize = 20, offset: Offset = 0,
    ) -> TaskPage:
        """Find active tasks by title or project. Use the returned IDs to select the intended task."""
        return await _invoke(workflow().list_tasks(query, project_id, include_done, limit, offset))

    @server.tool(annotations=read_only)
    async def list_projects() -> list[Project]:
        """List active project names and IDs for selecting a project when drafting a new task."""
        return await _invoke(workflow().desktop.projects())

    @server.tool(annotations=read_only)
    async def get_task(task_id: Identifier) -> Task:
        """Read the selected task's title, notes, completion state and time spent in milliseconds."""
        return await _invoke(workflow().desktop.task(task_id))

    @server.tool()
    async def create_task(
        title: Title, request_id: Identifier, notes: Notes, project_id: Identifier | None = None,
        parent_task_id: Identifier | None = None,
    ) -> Task:
        """Save a Persian title and Markdown checklist with technical terms in English.

        In notes, write one specific action per line using `- [ ]` or `- [x]` for confirmed work.
        The Inbox is the default. For a child task, supply parent_task_id in place of project_id.
        The child inherits its parent's project and the result includes its parent_id.
        Use a new request_id for each task and reuse it for retries.
        """
        command = _parse(
            CreateInput, title=title, request_id=request_id, notes=notes, project_id=project_id,
            parent_task_id=parent_task_id,
        )
        return await _invoke(workflow().create_task(command))

    @server.tool()
    async def update_task(task_id: Identifier, title: Title | None = None, notes: Notes | None = None) -> Task:
        """Edit a task in Persian and keep its technical terms in English.

        Read the full notes before polishing. When rewriting notes, send a Markdown checklist using
        `- [ ]` and `- [x]` and keep existing checked items and relevant links. For title edits, omit notes.
        """
        command = _parse(UpdateInput, title=title, notes=notes)
        return await _invoke(workflow().update_task(task_id, command))

    @server.tool()
    async def set_task_done(task_id: Identifier, is_done: StrictBool) -> Task:
        """Mark a task done (true) or reopen it (false) and return the saved is_done.

        A running timer continues, matching Super Productivity's Done button.
        """
        return await _invoke(workflow().set_task_done(task_id, is_done))

    @server.tool()
    async def start_timer(task_id: Identifier) -> Status:
        """Start the selected task's timer and return the verified current_task_id.

        If the same task is already tracked, return its status. Another local or SuperSync timer
        produces a conflict.
        """
        return await _invoke(workflow().start_timer(task_id))

    @server.tool()
    async def stop_timer(task_id: Identifier) -> Status:
        """Stop the timer for the selected local task and return verified tracking status.

        If tracking is idle, return status. If another local task is active or the selected task is
        tracked remotely, report a conflict.
        """
        return await _invoke(workflow().stop_timer(task_id))

    if task_only:
        return server

    @server.prompt()
    def work_session() -> str:
        """Turn a short work brief and a final recap into an explicitly tracked Super Productivity task."""
        return WORK_SESSION

    @server.tool()
    async def start_work(
        task_id: Identifier | None = None, title: Title | None = None,
        project_id: Identifier | None = None, request_id: Identifier | None = None,
    ) -> StartResult:
        """Start the native timer using task_id alone, or title and a stable request_id to create and start.

        A new task goes to the Inbox unless project_id is provided. Reuse the request_id and original
        input after an uncertain result. Starts refuse to take over another active timer.
        """
        command = _parse(StartInput, task_id=task_id, title=title, project_id=project_id, request_id=request_id)
        return await _invoke(workflow().start_work(command))

    @server.tool()
    async def pause_work(task_id: Identifier) -> PauseResult:
        """Pause the native timer when the selected task is running locally."""
        return await _invoke(workflow().pause_work(task_id))

    @server.tool()
    async def finish_work(
        task_id: Identifier, title: Title, summary: Summary, mark_done: bool = True,
    ) -> FinishResult:
        """Stop this task's local timer, save its final title, append the summary and optionally mark it done."""
        command = _parse(FinishInput, task_id=task_id, title=title, summary=summary, mark_done=mark_done)
        return await _invoke(workflow().finish_work(command))

    return server
