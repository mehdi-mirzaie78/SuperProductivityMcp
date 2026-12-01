import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from filelock import AsyncFileLock, Timeout

from .desktop import INBOX_PROJECT, BridgeError, Desktop
from .models import (
    PLANNING_FIELDS,
    CreateInput,
    FinishInput,
    FinishResult,
    PauseResult,
    StartInput,
    StartResult,
    Status,
    Task,
    TaskPage,
    TaskSource,
    UpdateInput,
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

    async def create_task(self, command: CreateInput) -> Task:
        self.require("tasks_write")
        if command.parent_task_id is None:
            fields = ["create_task", command.title, command.project_id, command.notes]
            legacy_fields = ["create_task", command.title, command.project_id or INBOX_PROJECT, command.notes]
        else:
            fields = ["create_subtask", command.title, command.parent_task_id, command.notes]
            legacy_fields = fields
        fingerprint = self._fingerprint([2, *fields])
        async with self._mutation():
            creation = self.journal.lookup(command.request_id)
            if creation is not None:
                return await self._saved_task(creation, fingerprint, self._fingerprint(legacy_fields))
            self._validate_notes(command.notes)
            return await self._create_task(
                command.request_id, fingerprint, command.title, self._project(command.project_id), command.notes,
                parent_task_id=command.parent_task_id,
                from_profile=command.parent_task_id is None and command.project_id is None,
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
        ):
            raise BridgeError(
                502, "CREATED_TASK_DIFFERS", "The created task has different fields. Inspect the returned task ID.",
                task_id=task.id,
            )
        return task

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
