from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any, TypeVar

import httpx
from pydantic import TypeAdapter, ValidationError

from .models import (
    EndRepeatResult,
    ErrorDetail,
    FocusState,
    Project,
    ProjectNote,
    RepeatRule,
    SimpleCounter,
    Status,
    Task,
    TaskDetail,
    TaskSource,
    TaskSummary,
)

DESKTOP_URL = "http://127.0.0.1:3876"
INBOX_PROJECT = "INBOX_PROJECT"
T = TypeVar("T")


class BridgeError(Exception):
    def __init__(self, status: int, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.status = status
        self.detail = ErrorDetail(code=code, message=message, **details)


def invalid_response(*, outcome_unknown: bool = False) -> BridgeError:
    return BridgeError(
        502,
        "DESKTOP_RESPONSE_INVALID",
        "Super Productivity returned an unexpected response. Check desktop API compatibility.",
        outcome_unknown=outcome_unknown,
    )


class Desktop:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client

    async def status(self) -> Status:
        return await self._request("GET", "/status", Status)

    async def focus_state(self) -> FocusState:
        return await self._request("GET", "/focus", FocusState, feature="Focus Mode state")

    async def projects(self) -> list[Project]:
        return await self._request("GET", "/projects", list[Project])

    async def notes(self, project_id: str) -> list[ProjectNote]:
        notes = await self._request(
            "GET", "/notes", list[ProjectNote], params={"projectId": project_id}, feature="project notes",
        )
        if any(note.project_id != project_id for note in notes):
            raise invalid_response()
        return notes

    async def note(self, note_id: str) -> ProjectNote:
        note = await self._request("GET", f"/notes/{note_id}", ProjectNote, feature="project notes")
        if note.id != note_id:
            raise invalid_response()
        return note

    async def simple_counters(self) -> list[SimpleCounter]:
        return await self._request("GET", "/simple-counters", list[SimpleCounter], feature="simple counters")

    async def simple_counter(self, counter_id: str) -> SimpleCounter:
        counter = await self._request("GET", f"/simple-counters/{counter_id}", SimpleCounter, feature="simple counters")
        if counter.id != counter_id:
            raise invalid_response()
        return counter

    async def tags(self) -> list[Project]:
        return await self._request("GET", "/tags", list[Project])

    async def tasks(
        self, *, query: str | None, project_id: str | None, include_done: bool,
        tag_id: str | None = None, source: TaskSource = "active",
    ) -> list[TaskSummary]:
        params: dict[str, str | bool] = {"source": source, "includeDone": include_done}
        if query is not None:
            params["query"] = query
        if project_id is not None:
            params["projectId"] = project_id
        if tag_id is not None:
            params["tagId"] = tag_id
        return await self._request("GET", "/tasks", list[TaskSummary], params=params)

    async def task(
        self, task_id: str, source: TaskSource = "active", *, include_issue_url: bool = False,
    ) -> TaskDetail:
        if source == "active":
            return await self._task_detail(task_id, source, include_issue_url)

        # The collection endpoint supports archived reads, including on Desktop v20.2.
        tasks = await self._request("GET", "/tasks", list[TaskDetail], params={"source": source, "includeDone": True})
        task = next((task for task in tasks if task.id == task_id), None)
        if task is None:
            raise BridgeError(404, "TASK_NOT_FOUND", f"The task was not found in source {source!r}.")
        task.issue_url = None
        if include_issue_url:
            try:
                detail = await self._task_detail(task_id, source, include_issue_url=True)
            except BridgeError as error:
                # Desktop can list an archived task without serving its individual details.
                if error.detail.code != "TASK_NOT_FOUND":
                    raise
            else:
                task.issue_url = detail.issue_url
        return task

    async def _task_detail(self, task_id: str, source: TaskSource, include_issue_url: bool) -> TaskDetail:
        params: dict[str, str] = {"source": source}
        if include_issue_url:
            params["include"] = "issueUrl"
        task = await self._request("GET", f"/tasks/{task_id}", TaskDetail, params=params)
        if task.id != task_id:
            raise invalid_response()
        if not include_issue_url:
            task.issue_url = None
        return task

    async def archive_tree(self, task_id: str, archived: bool) -> None:
        route = "archive" if archived else "restore"
        await self._request("POST", f"/tasks/{task_id}/{route}", Any, feature="task archive and restore")

    async def write_day_time(self, task_id: str, day: str, duration_ms: int, *, add: bool) -> Task:
        task = await self._request(
            "POST" if add else "PUT", f"/tasks/{task_id}/time", Task,
            json={"date": day, "duration": duration_ms}, feature="manual time logging",
        )
        if task.id != task_id or "time_spent_on_day" not in task.model_fields_set:
            raise invalid_response(outcome_unknown=True)
        return task

    async def repeat_rules(self, project_id: str | None) -> list[RepeatRule]:
        params = {"projectId": project_id} if project_id is not None else {}
        return await self._request("GET", "/task-repeat-cfgs", list[RepeatRule], params=params, feature="recurrence")

    async def repeat_rule(self, rule_id: str) -> RepeatRule:
        rule = await self._request("GET", f"/task-repeat-cfgs/{rule_id}", RepeatRule, feature="recurrence")
        if rule.id != rule_id:
            raise invalid_response()
        return rule

    async def create_repeat_rule(self, task_id: str, fields: dict[str, Any]) -> RepeatRule:
        return await self._request(
            "POST", "/task-repeat-cfgs", RepeatRule, json={"taskId": task_id, **fields}, feature="recurrence",
        )

    async def update_repeat_rule(self, rule_id: str, fields: dict[str, Any]) -> RepeatRule:
        rule = await self._request(
            "PATCH", f"/task-repeat-cfgs/{rule_id}", RepeatRule, json=fields, feature="recurrence",
        )
        pause_unconfirmed = "isPaused" in fields and (
            "is_paused" not in rule.model_fields_set or rule.is_paused != fields["isPaused"]
        )
        if rule.id != rule_id or pause_unconfirmed:
            raise invalid_response(outcome_unknown=True)
        return rule

    async def end_repeat_rule(self, rule_id: str) -> EndRepeatResult:
        result = await self._request(
            "DELETE", f"/task-repeat-cfgs/{rule_id}", EndRepeatResult, feature="recurrence",
        )
        if result.id != rule_id:
            raise invalid_response(outcome_unknown=True)
        return result

    async def create(
        self, title: str, *, project_id: str, notes: str | None, parent_task_id: str | None,
        planning: dict[str, Any],
    ) -> Task:
        payload = {**planning, "title": title, "isIgnoreShortSyntax": True}
        if parent_task_id is not None:
            payload["parentId"] = parent_task_id
        else:
            payload["projectId"] = project_id
        if notes is not None:
            payload["notes"] = notes
        return await self._request("POST", "/tasks", Task, json=payload)

    async def update(self, task_id: str, fields: dict[str, Any]) -> Task:
        payload = dict(fields)
        if "title" in payload:
            payload["isIgnoreShortSyntax"] = True
        task = await self._request("PATCH", f"/tasks/{task_id}", Task, json=payload)
        returned_fields = {"title": task.title, "notes": task.notes, "isDone": task.is_done}
        if task.id != task_id or any(fields[name] != value for name, value in returned_fields.items() if name in fields):
            raise invalid_response(outcome_unknown=True)
        return task

    async def start(self, task_id: str) -> None:
        await self._request("POST", f"/tasks/{task_id}/start", dict[str, Any])

    async def stop(self) -> None:
        await self._request("POST", "/task-control/stop", dict[str, Any])

    async def _request(self, method: str, path: str, result_type: type[T], *, feature: str | None = None, **kwargs: Any) -> T:
        writes = method != "GET"
        try:
            response = await self.client.request(method, path, **kwargs)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise BridgeError(
                503, "DESKTOP_UNREACHABLE", "Open Super Productivity Desktop and enable its local REST API."
            ) from None
        except httpx.TimeoutException:
            raise BridgeError(
                504, "DESKTOP_TIMEOUT", "Super Productivity did not respond in time.",
                outcome_unknown=writes,
            ) from None
        except httpx.RequestError:
            raise BridgeError(
                502, "DESKTOP_CONNECTION_FAILED", "The connection to Super Productivity failed.",
                outcome_unknown=writes,
            ) from None

        if response.status_code == 401:
            raise BridgeError(502, "DESKTOP_AUTH_FAILED", "Check SP_API_TOKEN in the bridge configuration.")
        try:
            envelope = response.json()
        except ValueError:
            if feature and response.status_code in (404, 405, 501):
                raise self._unsupported(feature) from None
            raise invalid_response(outcome_unknown=writes) from None
        if not isinstance(envelope, dict):
            raise invalid_response(outcome_unknown=writes)
        if not response.is_success or envelope.get("ok") is not True:
            raise self._upstream_error(response.status_code, envelope, writes, feature)
        try:
            return TypeAdapter(result_type).validate_python(envelope["data"], strict=True)
        except (KeyError, ValidationError):
            raise invalid_response(outcome_unknown=writes) from None

    @staticmethod
    def _unsupported(feature: str) -> BridgeError:
        return BridgeError(422, "DESKTOP_FEATURE_UNAVAILABLE", f"This Desktop version does not expose {feature} through its Local REST API. Update Super Productivity Desktop.")

    @staticmethod
    def _upstream_error(status: int, envelope: dict[str, Any], writes: bool, feature: str | None) -> BridgeError:
        error = envelope.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        if status == 404 and code == "TASK_NOT_FOUND":
            return BridgeError(404, "TASK_NOT_FOUND", "The active task was not found.")
        if status == 404 and code == "NOTE_NOT_FOUND":
            return BridgeError(404, "NOTE_NOT_FOUND", "The note was not found.")
        if status == 404 and code == "SIMPLE_COUNTER_NOT_FOUND":
            return BridgeError(404, "SIMPLE_COUNTER_NOT_FOUND", "The counter was not found.")
        if status == 404 and code in ("REPEAT_CFG_NOT_FOUND", "REPEAT_CONFIG_NOT_FOUND"):
            return BridgeError(404, "REPEAT_RULE_NOT_FOUND", "The repeat rule was not found.")
        if status == 404 and code == "PROJECT_NOT_FOUND":
            return BridgeError(404, "PROJECT_NOT_FOUND", "The active project was not found.")
        if status == 404 and code == "PARENT_NOT_FOUND":
            return BridgeError(404, "PARENT_NOT_FOUND", "The active parent task was not found.")
        if status == 400 and code == "INVALID_PARENT":
            return BridgeError(422, "INVALID_PARENT", "Choose a top-level task as the parent.")
        if status == 400 and code in ("INVALID_INPUT", "UNSUPPORTED_FIELD"):
            return BridgeError(422, "DESKTOP_REJECTED_INPUT", "Super Productivity rejected the task fields.")
        if status == 503 and code == "APP_NOT_READY":
            return BridgeError(503, "DESKTOP_NOT_READY", "Wait for Super Productivity Desktop to finish loading.")
        if feature and (status in (405, 501) or (status == 404 and code in (None, "NOT_FOUND", "ROUTE_NOT_FOUND"))):
            return Desktop._unsupported(feature)
        return BridgeError(
            502, "DESKTOP_REQUEST_FAILED", "Super Productivity could not complete the request.",
            outcome_unknown=writes,
        )


@asynccontextmanager
async def desktop_session(
    token: str, *, transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncGenerator[Desktop, None]:
    async with httpx.AsyncClient(
        base_url=DESKTOP_URL,
        headers={"Authorization": f"Bearer {token}"},
        trust_env=False,
        timeout=httpx.Timeout(18.0, connect=2.0),
        transport=transport,
    ) as client:
        yield Desktop(client)
