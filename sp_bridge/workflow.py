import asyncio
import json
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any, get_args

from filelock import AsyncFileLock, Timeout

from .desktop import INBOX_PROJECT, BridgeError, Desktop, invalid_response
from .models import (
    CREATE_PLANNING_FIELDS,
    DAY_MS,
    PLANNING_FIELDS,
    ArchiveResult,
    CaptureInput,
    CaptureResult,
    CreateInput,
    CreateRepeatInput,
    DayTime,
    DayTimeInput,
    EndRepeatResult,
    FinishInput,
    FinishResult,
    LogTimeInput,
    PauseResult,
    ProjectNote,
    RepeatChanges,
    RepeatRule,
    SimpleCounter,
    StartInput,
    StartResult,
    Status,
    Task,
    TaskPage,
    TaskSource,
    UpdateInput,
    Weekday,
    validate_checklist,
)
from .profiles import Capability, Profile


@dataclass(frozen=True)
class Creation:
    fingerprint: str
    task_id: str | None
    started: bool
    resolved_project_id: str | None


class CreationJournal:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with closing(sqlite3.connect(self.path)) as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS creations ("
                    "request_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, task_id TEXT, "
                    "started INTEGER NOT NULL DEFAULT 0, resolved_project_id TEXT)"
                )
                columns = {column[1] for column in connection.execute("PRAGMA table_info(creations)")}
                if "resolved_project_id" not in columns:
                    connection.execute("ALTER TABLE creations ADD COLUMN resolved_project_id TEXT")
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS mutation_receipts ("
                    "request_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, receipt TEXT)"
                )
        except sqlite3.Error:
            raise self._error() from None

    def lookup(self, request_id: str) -> Creation | None:
        try:
            with closing(sqlite3.connect(self.path)) as connection:
                row = connection.execute(
                    "SELECT fingerprint, task_id, started, resolved_project_id FROM creations WHERE request_id = ?",
                    (request_id,),
                ).fetchone()
        except sqlite3.Error:
            raise self._error() from None
        return Creation(row[0], row[1], bool(row[2]), row[3]) if row else None

    def reserve(self, request_id: str, fingerprint: str, resolved_project_id: str | None = None) -> bool:
        return self._write(
            "INSERT OR IGNORE INTO creations (request_id, fingerprint, resolved_project_id) VALUES (?, ?, ?)",
            (request_id, fingerprint, resolved_project_id),
        ) == 1

    def record_task(self, request_id: str, task_id: str) -> None:
        self._write("UPDATE creations SET task_id = ? WHERE request_id = ?", (task_id, request_id))

    def record_start(self, request_id: str) -> None:
        self._write("UPDATE creations SET started = 1 WHERE request_id = ?", (request_id,))

    def release(self, request_id: str) -> None:
        self._write("DELETE FROM creations WHERE request_id = ? AND task_id IS NULL", (request_id,))

    def lookup_receipt(self, request_id: str) -> tuple[str, str | None] | None:
        try:
            with closing(sqlite3.connect(self.path)) as connection:
                return connection.execute(
                    "SELECT fingerprint, receipt FROM mutation_receipts WHERE request_id = ?", (request_id,),
                ).fetchone()
        except sqlite3.Error:
            raise self._error() from None

    def reserve_receipt(self, request_id: str, fingerprint: str) -> bool:
        return self._write(
            "INSERT OR IGNORE INTO mutation_receipts (request_id, fingerprint) VALUES (?, ?)",
            (request_id, fingerprint),
        ) == 1

    def save_receipt(self, request_id: str, receipt: str) -> None:
        self._write("UPDATE mutation_receipts SET receipt = ? WHERE request_id = ?", (receipt, request_id))

    def release_receipt(self, request_id: str) -> None:
        self._write("DELETE FROM mutation_receipts WHERE request_id = ? AND receipt IS NULL", (request_id,))

    def _write(self, statement: str, parameters: tuple[str | None, ...] = ()) -> int:
        try:
            with closing(sqlite3.connect(self.path)) as connection, connection:
                return connection.execute(statement, parameters).rowcount
        except sqlite3.Error:
            raise self._error() from None

    @staticmethod
    def _error() -> BridgeError:
        return BridgeError(503, "JOURNAL_UNAVAILABLE", "The bridge could not access its creation journal.")


class Workflow:
    def __init__(self, desktop: Desktop, journal: CreationJournal, profile: Profile) -> None:
        self.desktop = desktop
        self.journal = journal
        self.profile = profile
        self.mutations = asyncio.Lock()
        self.process_lock = AsyncFileLock(journal.path.with_suffix(".lock"), timeout=10, run_in_executor=False)

    @asynccontextmanager
    async def _mutation(self):
        async with self.mutations:
            try:
                acquired = await self.process_lock.acquire()
            except Timeout:
                raise BridgeError(503, "BRIDGE_BUSY", "Another bridge process is updating a task. Retry shortly.") from None
            except OSError:
                raise BridgeError(503, "JOURNAL_UNAVAILABLE", "The bridge could not lock its creation journal.") from None
            async with acquired:
                yield

    async def list_notes(self, project_id: str) -> list[ProjectNote]:
        self.require("project_notes")
        return await self.desktop.notes(project_id)

    async def get_note(self, note_id: str) -> ProjectNote:
        self.require("project_notes")
        return await self.desktop.note(note_id)

    async def list_simple_counters(self) -> list[SimpleCounter]:
        self.require("simple_counters")
        return await self.desktop.simple_counters()

    async def get_simple_counter(self, counter_id: str) -> SimpleCounter:
        self.require("simple_counters")
        return await self.desktop.simple_counter(counter_id)

    async def list_tasks(
        self, query: str | None, project_id: str | None, include_done: bool, limit: int, offset: int,
        *, tag_id: str | None = None, today_only: bool = False, source: TaskSource = "active",
    ) -> TaskPage:
        if tag_id is not None and today_only:
            raise BridgeError(422, "INVALID_INPUT", "Supply a tag filter or today_only in each call.")
        tasks = await self.desktop.tasks(
            query=query, project_id=project_id, include_done=include_done,
            tag_id="TODAY" if today_only else tag_id, source=source,
        )
        end = offset + limit
        return TaskPage(tasks=tasks[offset:end], next_offset=end if end < len(tasks) else None)

    async def update_task(self, task_id: str, command: UpdateInput) -> Task:
        fields = command.model_dump(include={"title", "notes"}, exclude_none=True)
        if fields:
            self.require("tasks_write")
        if command.notes is not None:
            self._validate_notes(command.notes)
        planning = command.model_dump(include=set(PLANNING_FIELDS), exclude_unset=True)
        if planning:
            self.require("planning_write")
        async with self._mutation():
            task = await self.desktop.task(task_id)
            if task.parent_id is not None and planning.keys() & {"tag_ids", "project_id"}:
                raise BridgeError(422, "INVALID_INPUT", "Change the parent task's project or tags instead.")
            if command.project_id is not None and command.project_id != task.project_id:
                if task.repeat_config_id is not None and not command.allow_series_move:
                    raise BridgeError(409, "SERIES_MOVE_REQUIRED", "Moving this task also moves the series, archived instances and subtasks. Set allow_series_move only for an intended series move.")
                await self._validate_project(command.project_id)
            if command.planned_day is not None:
                planning["planned_at_ms"] = None
            fields.update({PLANNING_FIELDS[name]: value for name, value in planning.items()})
            return await self.desktop.update(task_id, fields)

    async def set_task_done(self, task_id: str, is_done: bool) -> Task:
        self.require("tasks_write")
        async with self._mutation():
            task = await self.desktop.task(task_id)
            if task.is_done == is_done:
                return task
            return await self.desktop.update(task_id, {"isDone": is_done})

    async def set_archived(self, task_id: str, archived: bool) -> ArchiveResult:
        self.require("archive")
        target: TaskSource = "archived" if archived else "active"
        origin: TaskSource = "active" if archived else "archived"
        async with self._mutation():
            saved = await self._find_task(task_id, target)
            original = await self._find_task(task_id, origin)
            task = saved or original
            if task is None:
                hidden_task = await self._find_task(task_id, "all")
                if hidden_task is None:
                    raise BridgeError(404, "TASK_NOT_FOUND", "The task was not found in the active list or archive.")
                if archived:
                    raise BridgeError(409, "TASK_IN_ARCHIVED_PROJECT", "The task is hidden by its archived project. Restore the project first.")
                target, task, saved = "all", hidden_task, hidden_task
            self._require_top_level_archive(task)
            if saved is None:
                if archived:
                    status = await self.desktop.status()
                    if status.current_task_id is not None:
                        raise BridgeError(
                            409, "LOCAL_TIMER_ACTIVE",
                            "Archive is blocked while a local timer is active. Retry after tracking ends.",
                            task_id=task_id, active_task_id=status.current_task_id,
                        )
                try:
                    await self.desktop.archive_tree(task_id, archived)
                except BridgeError as error:
                    if not error.detail.outcome_unknown:
                        raise
                try:
                    saved = await self._find_task(task_id, target)
                    original = await self._find_task(task_id, origin)
                    if not archived and saved is None and original is None:
                        target = "all"
                        saved = await self._find_task(task_id, target)
                except BridgeError:
                    raise self._archive_unknown(task_id) from None
            if saved is None or original is not None:
                raise self._archive_unknown(task_id)
            children = set(task.subtask_ids) | set(saved.subtask_ids)
            if children:
                try:
                    tasks = await self.desktop.tasks(query=None, project_id=None, include_done=True, source=target)
                    remaining = await self.desktop.tasks(
                        query=None, project_id=None, include_done=True, source=origin,
                    )
                except BridgeError:
                    raise self._archive_unknown(task_id) from None
                if not children.issubset({child.id for child in tasks} & set(saved.subtask_ids)):
                    raise self._archive_unknown(task_id)
                if children.intersection(child.id for child in remaining):
                    raise self._archive_unknown(task_id)
            return ArchiveResult(
                task_id=saved.id, archived=archived, subtask_ids=saved.subtask_ids,
                hidden_by_archived_project=target == "all",
            )

    @staticmethod
    def _archive_unknown(task_id: str) -> BridgeError:
        return BridgeError(
            502, "ARCHIVE_OUTCOME_UNKNOWN",
            "Desktop could not confirm the task and its subtasks in the requested location. Check the task source before retrying.",
            task_id=task_id, outcome_unknown=True,
        )

    async def _find_task(self, task_id: str, source: TaskSource) -> Task | None:
        try:
            return await self.desktop.task(task_id, source)
        except BridgeError as error:
            if error.detail.code != "TASK_NOT_FOUND":
                raise
            return None

    @staticmethod
    def _require_top_level_archive(task: Task) -> None:
        if task.parent_id is not None:
            raise BridgeError(
                422, "TOP_LEVEL_TASK_REQUIRED", "Archive or restore the parent task to move its subtasks.",
                task_id=task.parent_id,
            )

    async def get_day_time(self, task_id: str, day: str) -> DayTime:
        self.require("manual_time")
        return self._day_time(await self.desktop.task(task_id), day)

    async def log_time(self, task_id: str, command: LogTimeInput) -> DayTime:
        self.require("manual_time")
        fingerprint = self._fingerprint(["log_time", task_id, command.day, command.duration_ms])
        unknown = BridgeError(
            409, "TIME_LOG_OUTCOME_UNKNOWN",
            "Time may already have been added. Read that day's total with get_day_time before correcting it with set_day_time.",
            task_id=task_id, outcome_unknown=True,
        )

        async def add_time() -> str:
            result = await self._write_day_time(task_id, command, add=True)
            return result.model_dump_json()

        async with self._mutation():
            receipt = await self._recorded_write(command.request_id, fingerprint, add_time, unknown)
        return DayTime.model_validate_json(receipt)

    async def set_day_time(self, task_id: str, command: DayTimeInput) -> DayTime:
        self.require("manual_time")
        async with self._mutation():
            try:
                return await self._write_day_time(task_id, command, add=False)
            except BridgeError as error:
                if not error.detail.outcome_unknown:
                    raise
                raise BridgeError(
                    502, "TIME_SET_OUTCOME_UNKNOWN", "Read that day's total with get_task before retrying the correction.",
                    task_id=task_id, outcome_unknown=True,
                ) from None

    async def _write_day_time(self, task_id: str, command: DayTimeInput, *, add: bool) -> DayTime:
        task = await self._find_task(task_id, "active")
        if task is None:
            if await self._find_task(task_id, "archived") is not None:
                raise BridgeError(409, "TASK_ARCHIVED", "Restore the archived task before logging time.", task_id=task_id)
            raise BridgeError(404, "TASK_NOT_FOUND", "No active task was found for this ID.", task_id=task_id)
        if task.subtask_ids:
            raise BridgeError(422, "LOG_TIME_ON_SUBTASK", "Log time on a subtask. Desktop totals the parent automatically.")
        status = await self.desktop.status()
        if status.today_str is not None and command.day > status.today_str:
            raise BridgeError(
                422, "INVALID_TIME_DAY", f"Choose {status.today_str} (Desktop's logical day) or an earlier date.",
            )
        prior_total = task.time_spent_on_day.get(command.day, 0)
        expected_total = (prior_total if add else 0) + command.duration_ms
        if expected_total > DAY_MS:
            raise BridgeError(422, "DAY_TIME_LIMIT", "A task can hold at most 24 hours of recorded time per day.")
        saved = await self.desktop.write_day_time(task_id, command.day, command.duration_ms, add=add)
        result = self._day_time(saved, command.day)
        if add:
            confirmed = result.day_total_ms >= expected_total
        elif expected_total == 0 and command.day not in saved.time_spent_on_day:
            confirmed = True
        else:
            # A running timer can add time to today's bucket before Desktop reads it back.
            running_today = status.current_task_id == task_id and command.day == status.today_str
            confirmed = (expected_total > 0 and result.day_total_ms == expected_total) or (
                running_today and result.day_total_ms > expected_total
            )
        if not confirmed:
            raise invalid_response(outcome_unknown=True)
        return result

    @staticmethod
    def _day_time(task: Task, day: str) -> DayTime:
        return DayTime(
            task_id=task.id, day=day, day_total_ms=task.time_spent_on_day.get(day, 0), task_total_ms=task.time_spent_ms,
        )

    async def list_repeat_rules(self, project_id: str | None) -> list[RepeatRule]:
        self.require("recurrence")
        return await self.desktop.repeat_rules(project_id)

    async def create_repeat_rule(self, command: CreateRepeatInput) -> RepeatRule:
        self.require("recurrence")
        fields = self._repeat_fields(command.schedule)
        if "repeatUntilDay" in fields and fields["repeatUntilDay"] is None:
            raise BridgeError(422, "INVALID_INPUT", "Omit repeat_until_day when creating a rule without an end date.")
        fingerprint = self._fingerprint(["create_repeat_rule", command.task_id, sorted(fields.items())])
        unknown = BridgeError(
            409, "REPEAT_CREATE_OUTCOME_UNKNOWN",
            "A rule may already exist. Check the task's repeat_config_id and list_repeat_rules before attempting another create.",
            task_id=command.task_id, outcome_unknown=True,
        )
        created_rule = None

        async def create() -> str:
            nonlocal created_rule
            task = await self.desktop.task(command.task_id)
            if task.parent_id is not None:
                raise BridgeError(422, "TOP_LEVEL_TASK_REQUIRED", "Choose an active top-level task to make it repeat.")
            if task.repeat_config_id is not None:
                raise BridgeError(409, "TASK_ALREADY_REPEATS", "The task already repeats. Update its existing repeat rule.")
            created_rule = await self.desktop.create_repeat_rule(task.id, fields)
            return created_rule.id

        async with self._mutation():
            rule_id = await self._recorded_write(command.request_id, fingerprint, create, unknown)
            return created_rule or await self.desktop.repeat_rule(rule_id)

    async def update_repeat_rule(self, rule_id: str, command: RepeatChanges) -> RepeatRule:
        self.require("recurrence")
        fields = self._repeat_fields(command)
        if not fields:
            raise BridgeError(422, "INVALID_INPUT", "Supply at least one repeat rule field to update.")
        if "startDate" in fields and "quickSetting" not in fields:
            raise BridgeError(422, "INVALID_INPUT", "Supply quick_setting when changing the repeat schedule.")
        async with self._mutation():
            return await self.desktop.update_repeat_rule(rule_id, fields)

    async def end_repeat_rule(self, rule_id: str) -> EndRepeatResult:
        self.require("recurrence")
        async with self._mutation():
            return await self.desktop.end_repeat_rule(rule_id)

    @staticmethod
    def _repeat_fields(command: RepeatChanges) -> dict[str, Any]:
        fields = command.model_dump(by_alias=True, exclude_unset=True, exclude={"weekdays"})
        if command.weekdays is not None:
            fields.update({day: day in command.weekdays for day in get_args(Weekday)})
        return fields

    async def _recorded_write(
        self, request_id: str, fingerprint: str, operation: Callable[[], Awaitable[str]], unknown: BridgeError,
    ) -> str:
        saved = self.journal.lookup_receipt(request_id)
        if saved is not None:
            saved_fingerprint, receipt = saved
            if saved_fingerprint != fingerprint:
                raise BridgeError(409, "REQUEST_ID_REUSED", "This request ID belongs to a different operation or input.")
            if receipt is None:
                raise unknown
            return receipt
        if not self.journal.reserve_receipt(request_id, fingerprint):
            raise BridgeError(409, "REQUEST_IN_PROGRESS", "Retry the original call with the same request ID.")
        try:
            receipt = await operation()
        except BridgeError as error:
            if error.detail.outcome_unknown:
                raise unknown from None
            self.journal.release_receipt(request_id)
            raise
        try:
            self.journal.save_receipt(request_id, receipt)
        except BridgeError:
            raise unknown from None
        return receipt

    async def capture_task(self, command: CaptureInput) -> CaptureResult:
        self.require("capture_inbox")
        fingerprint = self._fingerprint(["capture_inbox", command.title, command.notes])
        unknown = BridgeError(
            409, "CAPTURE_OUTCOME_UNKNOWN", "The task may already be in the Inbox. Verify it in Desktop before submitting a new request.",
            outcome_unknown=True,
        )
        async with self._mutation():
            saved = self.journal.lookup(command.request_id)
            if saved is not None:
                if saved.fingerprint != fingerprint:
                    raise BridgeError(409, "REQUEST_ID_REUSED", "This request ID belongs to a different operation or input.")
                if saved.task_id is None:
                    raise unknown
                return CaptureResult(created=True)
            self._validate_notes(command.notes)
            if not self.journal.reserve(command.request_id, fingerprint, INBOX_PROJECT):
                raise BridgeError(409, "REQUEST_IN_PROGRESS", "Retry the original call with the same request ID.")
            try:
                task = await self.desktop.create(
                    command.title, project_id=INBOX_PROJECT, notes=command.notes, parent_task_id=None, planning={},
                )
            except BridgeError as error:
                if error.detail.outcome_unknown:
                    raise unknown from None
                self.journal.release(command.request_id)
                raise
            if (
                task.title != command.title or task.project_id != INBOX_PROJECT or task.parent_id is not None
                or (command.notes is not None and task.notes != command.notes)
            ):
                raise unknown
            try:
                self.journal.record_task(command.request_id, task.id)
            except BridgeError:
                raise unknown from None
        return CaptureResult(created=True)

    async def create_task(self, command: CreateInput) -> Task:
        self.require("tasks_write")
        planning = command.model_dump(include=CREATE_PLANNING_FIELDS, exclude_none=True)
        if planning:
            self.require("planning_write")
        if command.parent_task_id is None:
            fields = ["create_task", command.title, command.project_id, command.notes]
            legacy_fields = ["create_task", command.title, command.project_id or INBOX_PROJECT, command.notes]
        else:
            fields = ["create_subtask", command.title, command.parent_task_id, command.notes]
            legacy_fields = fields
        fingerprint = self._fingerprint([3, *fields, planning] if planning else [2, *fields])
        async with self._mutation():
            creation = self.journal.lookup(command.request_id)
            if creation is not None:
                if planning:
                    return await self._saved_task(creation, fingerprint)
                return await self._saved_task(creation, fingerprint, self._fingerprint(legacy_fields))
            self._validate_notes(command.notes)
            return await self._create_task(
                command.request_id, fingerprint, command.title, self._project(command.project_id), command.notes,
                parent_task_id=command.parent_task_id,
                from_profile=command.parent_task_id is None and command.project_id is None,
                planning=planning,
            )

    async def start_work(self, command: StartInput) -> StartResult:
        self.require("tasks_write", "timers")
        async with self._mutation():
            if command.task_id is not None:
                task = await self.desktop.task(command.task_id)
                await self._start_task(task)
                return StartResult(task=task, tracking=True)

            assert command.title is not None and command.request_id is not None
            fingerprint = self._fingerprint([2, "start_work", command.title, command.project_id])
            creation = self.journal.lookup(command.request_id)
            if creation is None:
                self._check_can_start(await self.desktop.status(), task_id=None)
                project_id = self._project(command.project_id)
                task = await self._create_task(
                    command.request_id, fingerprint, command.title, project_id, from_profile=command.project_id is None,
                )
            else:
                legacy_project_id = command.project_id or INBOX_PROJECT
                legacy = self._fingerprint([command.title, legacy_project_id])
                task = await self._saved_task(creation, fingerprint, legacy)
                if creation.started:
                    status = await self.desktop.status()
                    return StartResult(task=task, tracking=status.current_task_id == task.id)
                project_id = creation.resolved_project_id or command.project_id
                if creation.fingerprint == legacy:
                    project_id = legacy_project_id

            if task.title != command.title or (project_id is not None and task.project_id != project_id):
                raise BridgeError(
                    502, "CREATED_TASK_DIFFERS", "The created task has a different title or project. "
                    "Inspect the returned task ID before starting it.", task_id=task.id,
                )
            await self._start_task(task)
            try:
                self.journal.record_start(command.request_id)
            except BridgeError as error:
                error.detail.task_id = task.id
                error.detail.tracking = True
                raise
            return StartResult(task=task, tracking=True)

    def require(self, *capabilities: Capability) -> None:
        if not self.profile.allows(*capabilities):
            raise BridgeError(403, "CAPABILITY_DISABLED", "This operation is disabled by the active profile.")

    def _validate_notes(self, notes: str | None) -> None:
        if self.profile.notes_format == "checklist":
            try:
                validate_checklist(notes or "")
            except ValueError as error:
                raise BridgeError(422, "INVALID_INPUT", str(error)) from None

    def _project(self, project_id: str | None) -> str:
        return project_id or self.profile.default_project_id or INBOX_PROJECT

    async def _validate_project(self, project_id: str, *, from_profile: bool = False) -> None:
        if project_id != INBOX_PROJECT and not any(project.id == project_id for project in await self.desktop.projects()):
            if from_profile:
                raise BridgeError(422, "PROFILE_PROJECT_UNAVAILABLE", "The profile's default project is unavailable. Select a project or update the profile.")
            raise BridgeError(404, "PROJECT_NOT_FOUND", "The active project was not found.")

    @staticmethod
    def _fingerprint(fields: list) -> str:
        return sha256(json.dumps(fields).encode()).hexdigest()

    async def _saved_task(self, creation: Creation, *fingerprints: str) -> Task:
        if creation.fingerprint not in fingerprints:
            raise BridgeError(409, "REQUEST_ID_REUSED", "This request ID belongs to different task input.")
        if creation.task_id is None:
            raise self._uncertain_creation()
        try:
            return await self.desktop.task(creation.task_id)
        except BridgeError as error:
            error.detail.task_id = creation.task_id
            raise

    async def _create_task(
        self, request_id: str, fingerprint: str, title: str, project_id: str, notes: str | None = None,
        *, parent_task_id: str | None = None, from_profile: bool = False,
        planning: dict[str, Any] | None = None,
    ) -> Task:
        if parent_task_id is not None:
            try:
                parent = await self.desktop.task(parent_task_id)
            except BridgeError as error:
                if error.detail.code == "TASK_NOT_FOUND":
                    raise BridgeError(404, "PARENT_NOT_FOUND", "The active parent task was not found.") from None
                raise
            if parent.parent_id is not None:
                raise BridgeError(422, "INVALID_PARENT", "Choose a top-level task as the parent.")
        else:
            await self._validate_project(project_id, from_profile=from_profile)
        if not self.journal.reserve(request_id, fingerprint, project_id if parent_task_id is None else None):
            raise BridgeError(409, "REQUEST_IN_PROGRESS", "Retry the original call with the same request ID.")
        try:
            task = await self.desktop.create(
                title, project_id=project_id, notes=notes, parent_task_id=parent_task_id,
                planning={PLANNING_FIELDS[name]: value for name, value in (planning or {}).items()},
            )
        except BridgeError as error:
            if error.detail.outcome_unknown:
                raise self._uncertain_creation() from None
            self.journal.release(request_id)
            raise
        try:
            self.journal.record_task(request_id, task.id)
        except BridgeError as error:
            error.detail.task_id = task.id
            raise
        if (
            task.title != title
            or task.parent_id != parent_task_id
            or (parent_task_id is None and task.project_id != project_id)
            or (notes is not None and task.notes != notes)
            or (planning and not await self._matches_created_planning(task, planning))
        ):
            raise BridgeError(
                502, "CREATED_TASK_DIFFERS", "The created task has different fields. Inspect the returned task ID.",
                task_id=task.id,
            )
        return task

    async def _matches_created_planning(self, task: Task, planning: dict[str, Any]) -> bool:
        differing = {name for name, value in planning.items() if getattr(task, name) != value}
        if "tag_ids" in differing and set(task.tag_ids or ()) == set(planning["tag_ids"]):
            differing.remove("tag_ids")
        if not differing:
            return True
        # A deadline due today can replace an overdue schedule in Desktop.
        if (
            differing <= {"planned_day", "planned_at_ms"}
            and task.planned_day is not None
            and task.planned_at_ms is None
            and ("deadline_at_ms" in planning or task.planned_day == planning.get("deadline_day"))
            and planning.get("planned_day", "") < task.planned_day
        ):
            try:
                return task.planned_day == (await self.desktop.status()).today_str
            except BridgeError as error:
                error.detail.task_id = task.id
                raise
        return False

    @staticmethod
    def _uncertain_creation() -> BridgeError:
        return BridgeError(
            409, "CREATE_OUTCOME_UNKNOWN",
            "A task may already exist. Search for the provisional title and use its task ID if found. "
            "Confirm the outcome before creating another task.",
            outcome_unknown=True,
        )

    async def start_timer(self, task_id: str) -> Status:
        self.require("timers")
        async with self._mutation():
            return await self._start_task(await self.desktop.task(task_id), allow_remote_match=True)

    async def _start_task(self, task: Task, *, allow_remote_match: bool = False) -> Status:
        try:
            status = await self.desktop.status()
            remote = status.tracking_on_other_device
            if (
                allow_remote_match
                and status.current_task_id is None
                and remote is not None
                and remote.task_id == task.id
            ):
                return status
            self._check_can_start(status, task.id)
            if status.current_task_id == task.id:
                return status
            if task.is_done or task.subtask_ids:
                raise BridgeError(409, "TASK_NOT_TRACKABLE", "Choose an open task with no subtasks.")
            await self.desktop.start(task.id)
            confirmed = await self._status_after_timer_write()
            if confirmed.current_task_id != task.id:
                raise self._timer_unconfirmed()
            return confirmed
        except BridgeError as error:
            error.detail.task_id = task.id
            raise

    @staticmethod
    def _check_can_start(status: Status, task_id: str | None) -> None:
        remote = status.tracking_on_other_device
        if remote is not None:
            raise BridgeError(
                409, "REMOTE_TIMER_ACTIVE", "SuperSync reports tracking on another device. Pause it there first.",
                active_task_id=remote.task_id, device_label=remote.device_label,
            )
        if status.current_task_id is not None and status.current_task_id != task_id:
            raise BridgeError(
                409, "OTHER_TASK_ACTIVE", "Pause the currently tracked task first.",
                active_task_id=status.current_task_id,
            )

    async def pause_work(self, task_id: str) -> PauseResult:
        self.require("timers")
        async with self._mutation():
            await self.desktop.task(task_id)
            _, stopped = await self._stop_selected(task_id, reject_other_local=True)
            return PauseResult(task_id=task_id, timer_stopped=stopped)

    async def stop_timer(self, task_id: str) -> Status:
        self.require("timers")
        async with self._mutation():
            status, _ = await self._stop_selected(task_id, reject_other_local=True)
            return status

    async def finish_work(self, command: FinishInput) -> FinishResult:
        self.require("tasks_write", "timers")
        async with self._mutation():
            task_id = command.task_id
            task = await self.desktop.task(task_id)
            _, stopped = await self._stop_selected(task_id, reject_other_local=False)
            try:
                if stopped:
                    task = await self.desktop.task(task_id)
                fields: dict[str, str | bool] = {}
                if command.title != task.title:
                    fields["title"] = command.title
                if f"\n\n{command.summary}\n\n" not in f"\n\n{task.notes}\n\n":
                    separator = "\n\n" if task.notes else ""
                    fields["notes"] = f"{task.notes}{separator}{command.summary}"
                if command.mark_done and not task.is_done:
                    fields["isDone"] = True
                if fields:
                    task = await self.desktop.update(task_id, fields)
            except BridgeError as error:
                error.detail.task_id = task_id
                error.detail.timer_stopped = stopped
                raise
            return FinishResult(task=task, timer_stopped=stopped)

    async def _stop_selected(self, task_id: str, *, reject_other_local: bool) -> tuple[Status, bool]:
        status = await self.desktop.status()
        remote = status.tracking_on_other_device
        if remote is not None and remote.task_id in (None, task_id):
            raise BridgeError(
                409, "REMOTE_TIMER_ACTIVE", "SuperSync reports tracking on another device. Pause it there first.",
                task_id=task_id, active_task_id=remote.task_id, device_label=remote.device_label,
            )
        if status.current_task_id == task_id:
            try:
                await self.desktop.stop()
                confirmed = await self._status_after_timer_write()
                if confirmed.current_task_id == task_id:
                    raise self._timer_unconfirmed()
            except BridgeError as error:
                error.detail.task_id = task_id
                raise
            return confirmed, True
        if reject_other_local and status.current_task_id is not None:
            raise BridgeError(
                409, "OTHER_TASK_ACTIVE", "The selected task is not the one currently tracked.",
                task_id=task_id, active_task_id=status.current_task_id,
            )
        return status, False

    async def _status_after_timer_write(self) -> Status:
        try:
            return await self.desktop.status()
        except BridgeError:
            raise self._timer_unconfirmed() from None

    @staticmethod
    def _timer_unconfirmed() -> BridgeError:
        return BridgeError(
            502, "TIMER_STATE_UNCONFIRMED", "The timer state could not be verified. Check status before retrying.",
            outcome_unknown=True,
        )
