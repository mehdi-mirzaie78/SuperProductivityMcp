import re
from datetime import date
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    SerializerFunctionWrapHandler,
    Strict,
    StrictBool,
    StringConstraints,
    model_serializer,
    model_validator,
)

Identifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,128}$")]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Notes = Annotated[str, StringConstraints(max_length=8000)]
Summary = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
Search = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]

CHECKLIST_ITEM = re.compile(r"- \[[ x]\] +\S.*")


def validate_checklist(notes: str) -> str:
    items = [line for line in notes.splitlines() if line.strip()]
    if not items or any(CHECKLIST_ITEM.fullmatch(line) is None for line in items):
        raise ValueError("Write the description as a Markdown checklist, with - [ ] or - [x] and text on each item line.")
    return notes


def validate_calendar_day(value: str) -> str:
    date.fromisoformat(value)
    return value


CalendarDay = Annotated[
    str, StringConstraints(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"), AfterValidator(validate_calendar_day),
]
Timestamp = Annotated[int, Strict(), Field(gt=0, le=8_640_000_000_000_000)]
Estimate = Annotated[int, Strict(), Field(ge=0)]
DAY_MS = 86_400_000
DayDuration = Annotated[int, Strict(), Field(ge=0, le=DAY_MS)]
AddedDuration = Annotated[int, Strict(), Field(gt=0, le=DAY_MS)]
RepeatDay = Annotated[CalendarDay, StringConstraints(pattern=r"^[1-9][0-9]{3}-[0-9]{2}-[0-9]{2}$")]
Weekday = Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
RepeatCycle = Literal["DAILY", "WEEKLY", "MONTHLY", "YEARLY"]
RepeatPreset = Literal[
    "DAILY", "MONDAY_TO_FRIDAY", "WEEKLY_CURRENT_WEEKDAY", "MONTHLY_CURRENT_DATE",
    "MONTHLY_FIRST_DAY", "MONTHLY_LAST_DAY", "MONTHLY_NTH_WEEKDAY", "YEARLY_CURRENT_DATE", "CUSTOM",
]
TaskSource = Literal["active", "archived", "all"]
ClearPlanningField = Literal["planned_day", "planned_at_ms", "deadline_day", "deadline_at_ms"]
PLANNING_FIELDS = {
    "project_id": "projectId",
    "tag_ids": "tagIds",
    "planned_day": "dueDay",
    "planned_at_ms": "dueWithTime",
    "deadline_day": "deadlineDay",
    "deadline_at_ms": "deadlineWithTime",
    "estimate_ms": "timeEstimate",
}
CREATE_PLANNING_FIELDS = PLANNING_FIELDS.keys() - {"project_id"}


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlanningInput(Input):
    tag_ids: list[Identifier] | None = None
    planned_day: CalendarDay | None = None
    planned_at_ms: Timestamp | None = None
    deadline_day: CalendarDay | None = None
    deadline_at_ms: Timestamp | None = None
    estimate_ms: Estimate | None = None

    @model_validator(mode="after")
    def validate_date_pairs(self) -> Self:
        if self.planned_day is not None and self.planned_at_ms is not None:
            raise ValueError("Supply a planned day or a scheduled time for the task.")
        if self.deadline_day is not None and self.deadline_at_ms is not None:
            raise ValueError("Supply a deadline day or a deadline time for the task.")
        return self


class CreateInput(PlanningInput):
    title: Title
    request_id: Identifier
    notes: Notes | None = None
    project_id: Identifier | None = None
    parent_task_id: Identifier | None = None

    @model_validator(mode="after")
    def validate_destination(self) -> Self:
        if self.parent_task_id is not None and self.project_id is not None:
            raise ValueError("Supply either parent_task_id or project_id. A child uses its parent's project.")
        if self.parent_task_id is not None and self.tag_ids is not None:
            raise ValueError("Set tags on the parent task. Subtasks inherit their context.")
        return self


class CaptureInput(Input):
    title: Title
    request_id: Identifier
    notes: Notes | None = None


class CaptureResult(BaseModel):
    created: Literal[True]


class SetDoneInput(Input):
    is_done: StrictBool


class StartInput(Input):
    task_id: Identifier | None = None
    title: Title | None = None
    project_id: Identifier | None = None
    request_id: Identifier | None = None

    @model_validator(mode="after")
    def select_target(self) -> Self:
        if self.task_id is not None:
            if self.title is not None or self.project_id is not None or self.request_id is not None:
                raise ValueError("Use only task_id to start an existing task.")
        elif self.title is None or self.request_id is None:
            raise ValueError("Supply title and request_id to create and start a task.")
        return self


class PauseInput(Input):
    task_id: Identifier


class FinishInput(Input):
    task_id: Identifier
    title: Title
    summary: Summary
    mark_done: bool = True


class UpdateInput(PlanningInput):
    title: Title | None = None
    notes: Notes | None = None
    project_id: Identifier | None = None
    allow_series_move: StrictBool = False

    @model_validator(mode="after")
    def require_change(self) -> Self:
        for name in ("project_id", "tag_ids", "estimate_ms"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null. Use [] to clear tags or 0 to clear an estimate.")
        if self.title is None and self.notes is None and not (self.model_fields_set & PLANNING_FIELDS.keys()):
            raise ValueError("Supply at least one task field to update.")
        return self


class DayTimeInput(Input):
    day: CalendarDay
    duration_ms: DayDuration


class LogTimeInput(DayTimeInput):
    duration_ms: AddedDuration
    request_id: Identifier


class RepeatChanges(Input):
    quick_setting: RepeatPreset | None = Field(default=None, serialization_alias="quickSetting")
    start_date: RepeatDay | None = Field(default=None, serialization_alias="startDate")
    repeat_cycle: RepeatCycle | None = Field(default=None, serialization_alias="repeatCycle")
    repeat_every: Annotated[int, Strict(), Field(ge=1, le=1000)] | None = Field(
        default=None, serialization_alias="repeatEvery",
    )
    weekdays: list[Weekday] | None = None
    repeat_from_completion_date: StrictBool | None = Field(default=None, serialization_alias="repeatFromCompletionDate")
    repeat_until_day: RepeatDay | None = Field(default=None, serialization_alias="repeatUntilDay")
    is_paused: StrictBool | None = Field(default=None, serialization_alias="isPaused")
    skip_overdue: StrictBool | None = Field(default=None, serialization_alias="skipOverdue")

    @model_validator(mode="after")
    def validate_schedule(self) -> Self:
        if any(getattr(self, name) is None for name in self.model_fields_set - {"repeat_until_day"}):
            raise ValueError("Only repeat_until_day can be cleared with null.")
        custom_fields = {"repeat_cycle", "repeat_every", "weekdays", "repeat_from_completion_date"}
        if self.model_fields_set & custom_fields and self.quick_setting != "CUSTOM":
            raise ValueError("Use quick_setting=CUSTOM with a cycle, interval, weekdays or completion-based scheduling.")
        if self.repeat_cycle == "WEEKLY" and self.weekdays == []:
            raise ValueError("Select at least one weekday for a weekly schedule.")
        if self.start_date and self.repeat_until_day and self.repeat_until_day < self.start_date:
            raise ValueError("repeat_until_day must be on or after start_date.")
        return self


class CreateRepeatInput(Input):
    task_id: Identifier
    request_id: Identifier
    schedule: RepeatChanges = Field(default_factory=RepeatChanges)


class DesktopData(BaseModel):
    # MCP describes the response with the same field names it serializes.
    model_config = ConfigDict(strict=True, json_schema_mode_override="serialization")


class TaskSummary(DesktopData):
    id: Identifier
    title: str
    is_done: bool = Field(validation_alias="isDone")
    project_id: Identifier | None = Field(default=None, validation_alias="projectId")
    time_spent_ms: int = Field(ge=0, validation_alias="timeSpent")
    tag_ids: list[Identifier] | None = Field(default=None, validation_alias="tagIds")
    planned_day: str | None = Field(default=None, validation_alias="dueDay")
    planned_at_ms: int | None = Field(default=None, validation_alias="dueWithTime")
    deadline_day: str | None = Field(default=None, validation_alias="deadlineDay")
    deadline_at_ms: int | None = Field(default=None, validation_alias="deadlineWithTime")
    estimate_ms: int | None = Field(default=None, validation_alias="timeEstimate")
    repeat_config_id: Identifier | None = Field(default=None, validation_alias="repeatCfgId")


class Task(TaskSummary):
    notes: str = ""
    parent_id: Identifier | None = Field(default=None, validation_alias="parentId")
    subtask_ids: list[Identifier] = Field(default_factory=list, validation_alias="subTaskIds")
    time_spent_on_day: dict[str, Annotated[int, Field(ge=0)]] = Field(
        default_factory=dict, validation_alias="timeSpentOnDay",
    )


class TaskDetail(Task):
    issue_url: str | None = Field(default=None, validation_alias="issueUrl")

    @model_serializer(mode="wrap")
    def serialize_detail(self, handler: SerializerFunctionWrapHandler):
        data = handler(self)
        if self.issue_url is None:
            data.pop("issue_url", None)
        return data


class RepeatRule(DesktopData):
    id: Identifier
    title: str | None = None
    project_id: Identifier | None = Field(default=None, validation_alias="projectId")
    quick_setting: str | None = Field(default=None, validation_alias="quickSetting")
    start_date: str | None = Field(default=None, validation_alias="startDate")
    repeat_cycle: str | None = Field(default=None, validation_alias="repeatCycle")
    repeat_every: int | None = Field(default=None, validation_alias="repeatEvery")
    monday: bool | None = None
    tuesday: bool | None = None
    wednesday: bool | None = None
    thursday: bool | None = None
    friday: bool | None = None
    saturday: bool | None = None
    sunday: bool | None = None
    repeat_from_completion_date: bool | None = Field(default=None, validation_alias="repeatFromCompletionDate")
    repeat_until_day: str | None = Field(default=None, validation_alias="repeatUntilDay")
    is_paused: bool = Field(default=False, validation_alias="isPaused")
    skip_overdue: bool | None = Field(default=None, validation_alias="skipOverdue")


class Project(DesktopData):
    id: Identifier
    title: str


class ProjectNote(DesktopData):
    id: Identifier
    content: str
    project_id: Identifier | None = Field(default=None, validation_alias="projectId")
    is_pinned_to_today: bool = Field(default=False, validation_alias="isPinnedToToday")


class SimpleCounter(DesktopData):
    id: Identifier
    title: str
    type: str
    is_enabled: bool = Field(validation_alias="isEnabled")
    count_on_day: dict[str, int | FiniteFloat] = Field(validation_alias="countOnDay")


class RemoteTracking(DesktopData):
    task_id: Identifier | None = Field(validation_alias="taskId")
    device_label: str = Field(validation_alias="deviceLabel")


class Status(DesktopData):
    current_task_id: Identifier | None = Field(validation_alias="currentTaskId")
    tracking_on_other_device: RemoteTracking | None = Field(validation_alias="trackingOnOtherDevice")
    today_str: CalendarDay | None = Field(default=None, validation_alias="todayStr")


class FocusTimer(DesktopData):
    purpose: Literal["work", "break"]
    status: Literal["running", "paused", "done"]
    is_overtime: bool = Field(validation_alias="isOvertime")
    is_long_break: bool = Field(validation_alias="isLongBreak")
    elapsed_ms: int = Field(ge=0, validation_alias="elapsedMs")
    remaining_ms: int = Field(ge=0, validation_alias="remainingMs")
    duration_ms: int = Field(ge=0, validation_alias="durationMs")


class FocusState(DesktopData):
    mode: Literal["Flowtime", "Pomodoro", "Countdown"]
    cycle: int = Field(ge=1)
    is_session_done: bool = Field(validation_alias="isSessionDone")
    timer: FocusTimer | None


class TaskPage(BaseModel):
    tasks: list[TaskSummary]
    next_offset: int | None


class StartResult(BaseModel):
    task: Task
    tracking: bool


class PauseResult(BaseModel):
    task_id: Identifier
    timer_stopped: bool


class FinishResult(BaseModel):
    task: Task
    timer_stopped: bool


class ArchiveResult(BaseModel):
    task_id: Identifier
    archived: bool
    subtask_ids: list[Identifier]
    hidden_by_archived_project: bool = False


class DayTime(BaseModel):
    task_id: Identifier
    day: CalendarDay
    day_total_ms: int = Field(ge=0)
    task_total_ms: int = Field(ge=0)


class EndRepeatResult(DesktopData):
    id: Identifier
    deleted: Literal[True]


class ErrorDetail(BaseModel):
    code: str
    message: str
    task_id: str | None = None
    active_task_id: str | None = None
    device_label: str | None = None
    tracking: bool | None = None
    timer_stopped: bool | None = None
    outcome_unknown: bool | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail
