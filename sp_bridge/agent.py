from collections.abc import Awaitable, Callable
from typing import Annotated, Any, TypeVar

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, StrictBool, ValidationError

from . import __version__
from .desktop import BridgeError
from .models import (
    AddedDuration,
    ArchiveResult,
    CalendarDay,
    CaptureInput,
    CaptureResult,
    ClearPlanningField,
    CreateInput,
    CreateRepeatInput,
    DayDuration,
    DayTime,
    DayTimeInput,
    EndRepeatResult,
    Estimate,
    FinishInput,
    FinishResult,
    FocusState,
    Identifier,
    LogTimeInput,
    Notes,
    PauseResult,
    Project,
    ProjectNote,
    RepeatChanges,
    RepeatRule,
    Search,
    SimpleCounter,
    StartInput,
    StartResult,
    Status,
    Summary,
    Task,
    TaskDetail,
    TaskPage,
    TaskSource,
    Timestamp,
    Title,
    UpdateInput,
)
from .profiles import Profile
from .workflow import Workflow

T = TypeVar("T")
InputModel = TypeVar("InputModel", bound=BaseModel)
PageSize = Annotated[int, Field(ge=1, le=100)]
Offset = Annotated[int, Field(ge=0)]

TASK_READS = """Search by title and ask the user to choose if multiple results fit. For completed items
still in the active list, search with include_done=true. Read a selected task with get_task.
Use list_tags for tag IDs. Resolve relative dates using get_status.today_str. If Desktop does not
report its logical day, ask for a calendar date.
"""

TASK_WRITES = """
Create: turn the brief into a specific title and notes suited to the active profile. Use facts the
user supplied or work you directly observed, and ask about gaps that materially affect the task.
Look up a named project or omit it to use the profile default. When asked for a child task, select the parent and pass
parent_task_id so the child inherits its project. Call create_task with a fresh request ID such as a UUID.
For retries reuse the original request ID and fields. If the outcome is uncertain, search by title
to locate the task before attempting another create.

Polish: read the selected task before editing it. Retain its facts, links and checklist state, and send only the fields the user
asked to change. Confirm the saved title or notes after the write.

Completion: when asked to mark a task done or reopen it, call set_task_done on the selected task ID.
Use is_done=true to mark done or is_done=false to reopen, and report the saved state.
"""

TASK_TIMERS = """
Tracking: when explicitly asked to start or stop the timer for an existing task, resolve its ID and
call start_timer or stop_timer. Use get_status to verify the current task and any SuperSync tracking.
If there is a conflict, report the active task or device and leave the timer alone.

"""

CHECKLIST_GUIDANCE = """A new task or replacement description requires a Markdown checklist.
Write one actionable checkbox per nonblank line, using `- [ ]` or `- [x]`.
Mark only confirmed work complete and preserve completed items when editing notes.
"""

WORK_SESSION = """Manage a timer only when the user explicitly requests tracking, pausing, or ending a tracked session.

Start: turn the user's brief into a short provisional title. Search if they mean an existing
task and ask for clarification if more than one match is plausible. Look up an explicitly named
project, or use the profile default. Call start_work with the selected task ID, or with the title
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


def create_mcp(workflow: Callable[[], Workflow], profile: Profile, *, task_only: bool = False) -> MCPServer:
    language = f"Write task titles and notes in {profile.task_language}." if profile.task_language else "Write task titles and notes in the language of the brief."
    terms = f"Use {profile.technical_terms_language} for technical terminology." if profile.technical_terms_language else "Preserve the spelling of technical terms and identifiers."
    notes = CHECKLIST_GUIDANCE if profile.notes_format == "checklist" else "Use Markdown notes when useful."
    guidance = "\n".join((language, terms, notes, *profile.drafting_guidance))
    if profile.example is not None:
        guidance += f"\nExample title: {profile.example.title}\nExample notes:\n{profile.example.notes}"
    if profile.allows("capture_inbox"):
        server = MCPServer(
            "Super Productivity Inbox Capture",
            instructions=(
                "Create new tasks in the Inbox. Use a fresh request ID for each new task and reuse it on retry.\n"
                f"{guidance}"
            ),
            version=__version__,
            log_level="WARNING",
        )

        @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
        async def create_task(command: CaptureInput) -> CaptureResult:
            """Capture a task in the Inbox and return a confirmation."""
            return await _invoke(workflow().capture_task(command))

        return server
    tasks_write = profile.allows("tasks_write")
    planning_write = profile.allows("planning_write")
    timers = profile.allows("timers")
    task_guidance = TASK_READS
    if tasks_write:
        task_guidance += f"{TASK_WRITES}\nActive profile: {profile.name}\n{guidance}\n"
    if planning_write:
        if tasks_write:
            task_guidance += "\nSet planning fields in create_task for new tasks.\n"
        task_guidance += "\nUse update_task for planning changes. Read the current tag IDs before adding or removing individual tags.\n"
    if timers:
        task_guidance += TASK_TIMERS
    if profile.allows("archive"):
        task_guidance += (
            "\nArchive or restore the selected top-level task with its subtasks. Use source=archived to find archived tasks. "
            "If a local timer blocks archiving, report the conflict and leave the timer running.\n"
        )
    if profile.allows("manual_time"):
        task_guidance += (
            "\nResolve time logging dates using Desktop's logical day. Check get_task.time_spent_on_day before changing time. "
            "Use set_task_time_spent when the user specifies the desired total for a date, including zero to clear it. "
            "Use log_time with a stable request ID when they ask to add time to the existing total. "
            "Read the saved day after an uncertain write.\n"
        )
    if profile.allows("recurrence"):
        task_guidance += "\nList repeat rules before editing a series. Reuse the original request ID to retry creation. Use is_paused=true or false to pause or resume. Ending a rule preserves its generated tasks.\n"
    combined = not task_only and tasks_write and timers
    session_guidance = f"{WORK_SESSION}\n{language}\n{terms}"
    server = MCPServer(
        "Super Productivity Tasks" if task_only else "Super Productivity Work Sessions",
        instructions=f"{task_guidance}\n{session_guidance}" if combined else task_guidance,
        version=__version__,
        log_level="WARNING",
    )
    read_only = ToolAnnotations(read_only_hint=True, open_world_hint=False)

    @server.prompt()
    def task_workflow() -> str:
        """Find and manage tasks with the active profile's capabilities."""
        return task_guidance

    @server.tool(annotations=read_only)
    async def get_status() -> Status:
        """Check desktop connectivity and see the current local task or SuperSync timer on another device."""
        return await _invoke(workflow().desktop.status())

    @server.tool(annotations=read_only)
    async def get_focus_state() -> FocusState:
        """Read Desktop's Focus Mode and any work or break timer, including elapsed and remaining milliseconds."""
        return await _invoke(workflow().desktop.focus_state())

    @server.tool(annotations=read_only)
    async def list_tasks(
        query: Search | None = None, project_id: Identifier | None = None,
        include_done: bool = False, limit: PageSize = 20, offset: Offset = 0,
        tag_id: Identifier | None = None, today_only: bool = False, source: TaskSource = "active",
    ) -> TaskPage:
        """Find tasks by title, project, tag, or Today. Supply either tag_id or today_only. Active is the default source."""
        return await _invoke(workflow().list_tasks(
            query, project_id, include_done, limit, offset, tag_id=tag_id, today_only=today_only, source=source,
        ))

    @server.tool(annotations=read_only)
    async def list_projects() -> list[Project]:
        """List active project names and IDs for selecting a project when drafting a new task."""
        return await _invoke(workflow().desktop.projects())

    if profile.allows("project_notes"):
        @server.tool(annotations=read_only)
        async def list_notes(project_id: Identifier) -> list[ProjectNote]:
            """Read standalone notes for one project, including content. Use list_projects to find the project ID."""
            return await _invoke(workflow().list_notes(project_id))

        @server.tool(annotations=read_only)
        async def get_note(note_id: Identifier) -> ProjectNote:
            """Read a standalone note by ID. Use get_task for notes attached to a task."""
            return await _invoke(workflow().get_note(note_id))

    if profile.allows("simple_counters"):
        @server.tool(annotations=read_only)
        async def list_simple_counters() -> list[SimpleCounter]:
            """List habits and counters, including disabled counters and recorded values by date."""
            return await _invoke(workflow().list_simple_counters())

        @server.tool(annotations=read_only)
        async def get_simple_counter(counter_id: Identifier) -> SimpleCounter:
            """Read a counter by ID. Stopwatch values in count_on_day are in milliseconds."""
            return await _invoke(workflow().get_simple_counter(counter_id))

    @server.tool(annotations=read_only)
    async def list_tags() -> list[Project]:
        """List tag names and IDs for task search or planning updates."""
        return await _invoke(workflow().desktop.tags())

    @server.tool(annotations=read_only)
    async def get_task(
        task_id: Identifier, source: TaskSource = "active", include_issue_url: StrictBool = False,
    ) -> TaskDetail:
        """Read task details including time_spent_on_day, a map from calendar dates to tracked milliseconds.

        Use source=archived or source=all to include archived tasks.
        Set include_issue_url=true to request the linked issue's URL. Desktop may contact the issue provider
        and can return the task without a link.
        """
        return await _invoke(workflow().desktop.task(task_id, source, include_issue_url=include_issue_url))

    async def create_basic_task(
        title: Title, request_id: Identifier, notes: Notes | None = None, project_id: Identifier | None = None,
        parent_task_id: Identifier | None = None,
    ) -> Task:
        command = _parse(
            CreateInput, title=title, request_id=request_id, notes=notes, project_id=project_id,
            parent_task_id=parent_task_id,
        )
        return await _invoke(workflow().create_task(command))

    async def create_planned_task(
        title: Title, request_id: Identifier, notes: Notes | None = None, project_id: Identifier | None = None,
        parent_task_id: Identifier | None = None, tag_ids: list[Identifier] | None = None,
        planned_day: CalendarDay | None = None, planned_at_ms: Timestamp | None = None,
        deadline_day: CalendarDay | None = None, deadline_at_ms: Timestamp | None = None,
        estimate_ms: Estimate | None = None,
    ) -> Task:
        command = _parse(
            CreateInput, title=title, request_id=request_id, notes=notes, project_id=project_id,
            parent_task_id=parent_task_id, tag_ids=tag_ids, planned_day=planned_day, planned_at_ms=planned_at_ms,
            deadline_day=deadline_day, deadline_at_ms=deadline_at_ms, estimate_ms=estimate_ms,
        )
        return await _invoke(workflow().create_task(command))

    async def update_task(
        task_id: Identifier, title: Title | None = None, notes: Notes | None = None,
        project_id: Identifier | None = None, tag_ids: list[Identifier] | None = None,
        planned_day: CalendarDay | None = None, planned_at_ms: Timestamp | None = None,
        deadline_day: CalendarDay | None = None, deadline_at_ms: Timestamp | None = None,
        estimate_ms: Estimate | None = None, allow_series_move: StrictBool = False,
        clear_fields: list[ClearPlanningField] | None = None,
    ) -> Task:
        values = {
            "title": title, "notes": notes, "project_id": project_id, "tag_ids": tag_ids,
            "planned_day": planned_day, "planned_at_ms": planned_at_ms, "deadline_day": deadline_day,
            "deadline_at_ms": deadline_at_ms, "estimate_ms": estimate_ms, "allow_series_move": allow_series_move,
        }
        supplied: dict[str, str | list[str] | int | None] = {
            name: value for name, value in values.items() if value is not None
        }
        for name in clear_fields or ():
            if name in supplied and supplied[name] is not None:
                raise ToolError(f"Supply a value for {name} or clear it in clear_fields.")
            supplied[name] = None
        return await _invoke(workflow().update_task(task_id, _parse(UpdateInput, **supplied)))

    async def edit_task_text(task_id: Identifier, title: Title | None = None, notes: Notes | None = None) -> Task:
        return await update_task(task_id, title=title, notes=notes)

    async def plan_task(
        task_id: Identifier, project_id: Identifier | None = None, tag_ids: list[Identifier] | None = None,
        planned_day: CalendarDay | None = None, planned_at_ms: Timestamp | None = None,
        deadline_day: CalendarDay | None = None, deadline_at_ms: Timestamp | None = None,
        estimate_ms: Estimate | None = None, allow_series_move: StrictBool = False,
        clear_fields: list[ClearPlanningField] | None = None,
    ) -> Task:
        return await update_task(
            task_id, project_id=project_id, tag_ids=tag_ids, planned_day=planned_day, planned_at_ms=planned_at_ms,
            deadline_day=deadline_day, deadline_at_ms=deadline_at_ms, estimate_ms=estimate_ms,
            allow_series_move=allow_series_move, clear_fields=clear_fields,
        )

    async def set_task_done(task_id: Identifier, is_done: StrictBool) -> Task:
        """Mark a task done (true) or reopen it (false) and return the saved is_done.

        A running timer continues, matching Super Productivity's Done button.
        """
        return await _invoke(workflow().set_task_done(task_id, is_done))

    async def start_timer(task_id: Identifier) -> Status:
        """Start the selected task's timer and return the verified current_task_id.

        If the same task is already tracked, return its status. Another local or SuperSync timer
        produces a conflict.
        """
        return await _invoke(workflow().start_timer(task_id))

    async def stop_timer(task_id: Identifier) -> Status:
        """Stop the timer for the selected local task and return verified tracking status.

        If tracking is idle, return status. If another local task is active or the selected task is
        tracked remotely, report a conflict.
        """
        return await _invoke(workflow().stop_timer(task_id))

    if profile.allows("archive"):
        @server.tool()
        async def archive_task(task_id: Identifier) -> ArchiveResult:
            """Archive a top-level task and its subtasks when the local timer is idle.

            An active local timer blocks new archive writes. A repeated call can confirm the existing archive state.
            """
            return await _invoke(workflow().set_archived(task_id, True))

        @server.tool()
        async def restore_task(task_id: Identifier) -> ArchiveResult:
            """Restore a top-level task from the task archive along with its subtasks."""
            return await _invoke(workflow().set_archived(task_id, False))

    if profile.allows("manual_time"):
        @server.tool(annotations=read_only)
        async def get_day_time(task_id: Identifier, day: CalendarDay) -> DayTime:
            """Read an active task's recorded time for a YYYY-MM-DD day and its total recorded time."""
            return await _invoke(workflow().get_day_time(task_id, day))

        @server.tool()
        async def log_time(
            task_id: Identifier, day: CalendarDay, duration_ms: AddedDuration, request_id: Identifier,
        ) -> DayTime:
            """Add time in milliseconds to a day. Use a fresh request ID for each log and reuse it on retry."""
            command = _parse(LogTimeInput, day=day, duration_ms=duration_ms, request_id=request_id)
            return await _invoke(workflow().log_time(task_id, command))

        @server.tool()
        async def set_day_time(task_id: Identifier, day: CalendarDay, duration_ms: DayDuration) -> DayTime:
            """Replace one day's total in milliseconds. Use zero to clear the day. The running timer continues."""
            command = _parse(DayTimeInput, day=day, duration_ms=duration_ms)
            return await _invoke(workflow().set_day_time(task_id, command))

        @server.tool(annotations=ToolAnnotations(idempotent_hint=True, open_world_hint=False))
        async def set_task_time_spent(task_id: Identifier, date: CalendarDay, duration_ms: DayDuration) -> DayTime:
            """Set the tracked total for a YYYY-MM-DD date. Zero clears the entry.

            Read get_task.time_spent_on_day first to see any existing entry. Returns the saved day and task totals
            in milliseconds. Use a subtask ID if the selected task has children.
            """
            return await set_day_time(task_id, date, duration_ms)

    if profile.allows("recurrence"):
        @server.tool(annotations=read_only)
        async def list_repeat_rules(project_id: Identifier | None = None) -> list[RepeatRule]:
            """List repeat rules including paused rules, optionally filtered by project."""
            return await _invoke(workflow().list_repeat_rules(project_id))

        @server.tool()
        async def create_repeat_rule(
            task_id: Identifier, request_id: Identifier, schedule: RepeatChanges | None = None,
        ) -> RepeatRule:
            """Make an active top-level task repeat. The default is daily. Reuse request_id on retry."""
            command = _parse(CreateRepeatInput, task_id=task_id, request_id=request_id, schedule=schedule or RepeatChanges())
            return await _invoke(workflow().create_repeat_rule(command))

        @server.tool()
        async def update_repeat_rule(rule_id: Identifier, changes: RepeatChanges) -> RepeatRule:
            """Update repeat settings. Use is_paused=true to pause or false to resume. Null clears repeat_until_day."""
            return await _invoke(workflow().update_repeat_rule(rule_id, changes))

        @server.tool()
        async def end_repeat_rule(rule_id: Identifier) -> EndRepeatResult:
            """End a repeat rule and keep all of its generated tasks."""
            return await _invoke(workflow().end_repeat_rule(rule_id))

    if tasks_write:
        description = (
            "Create a task without starting a timer. Use a fresh request_id for each task, and reuse it for retries. "
            "Supply either project_id or parent_task_id. Children inherit the parent's project."
        )
        if planning_write:
            description += (
                " Use YYYY-MM-DD for days and Unix milliseconds for times. Supply one representation each for "
                "the schedule and deadline. Only top-level tasks accept tag_ids. Estimates are in milliseconds."
            )
        server.tool(name="create_task", description=f"{description}\n{guidance}")(
            create_planned_task if planning_write else create_basic_task
        )
        server.tool()(set_task_done)
    if tasks_write or planning_write:
        description = "Update supplied task fields."
        update = update_task if tasks_write and planning_write else edit_task_text if tasks_write else plan_task
        if tasks_write:
            description += " Read the full notes before polishing and preserve checked items and links.\n" + guidance
        if planning_write:
            description += (
                " Use YYYY-MM-DD or Unix milliseconds. Use clear_fields to clear dates, [] to clear tags, "
                "and 0 to clear an estimate. Tags replace the current set. Moving a parent moves its children. "
                "A recurring project move affects the entire series, including archived instances, "
                "and needs explicit allow_series_move."
            )
        server.tool(name="update_task", description=description)(update)
    if timers:
        server.tool()(start_timer)
        server.tool()(stop_timer)
    if not combined:
        return server

    @server.prompt()
    def work_session() -> str:
        """Turn a short work brief and a final recap into an explicitly tracked Super Productivity task."""
        return session_guidance

    @server.tool(description=(
        "Start the native timer using task_id alone, or title and a stable request_id to create and start. "
        "A new task uses the active profile's default project unless project_id is provided. Reuse the "
        f"request_id and original input after an uncertain result. Starts refuse to take over an active timer.\n{language}\n{terms}"
    ))
    async def start_work(
        task_id: Identifier | None = None, title: Title | None = None,
        project_id: Identifier | None = None, request_id: Identifier | None = None,
    ) -> StartResult:
        command = _parse(StartInput, task_id=task_id, title=title, project_id=project_id, request_id=request_id)
        return await _invoke(workflow().start_work(command))

    @server.tool()
    async def pause_work(task_id: Identifier) -> PauseResult:
        """Pause the native timer when the selected task is running locally."""
        return await _invoke(workflow().pause_work(task_id))

    @server.tool(description=(
        "Stop this task's local timer, save its final title, append the recap and optionally mark it done. "
        f"Write the recap as Markdown.\n{language}\n{terms}"
    ))
    async def finish_work(
        task_id: Identifier, title: Title, summary: Summary, mark_done: bool = True,
    ) -> FinishResult:
        command = _parse(FinishInput, task_id=task_id, title=title, summary=summary, mark_done=mark_done)
        return await _invoke(workflow().finish_work(command))

    return server
