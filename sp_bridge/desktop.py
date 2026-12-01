from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any, TypeVar

import httpx
from pydantic import TypeAdapter, ValidationError

from .models import ErrorDetail, Project, Status, Task, TaskSource, TaskSummary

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

    async def projects(self) -> list[Project]:
        return await self._request("GET", "/projects", list[Project])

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

    async def task(self, task_id: str, source: TaskSource = "active") -> Task:
        if source != "active":
            # The collection endpoint supports archived reads, including on Desktop v20.2.
            tasks = await self._request("GET", "/tasks", list[Task], params={"source": source, "includeDone": True})
            for task in tasks:
                if task.id == task_id:
                    return task
            raise BridgeError(404, "TASK_NOT_FOUND", f"The task was not found in source {source!r}.")
        task = await self._request("GET", f"/tasks/{task_id}", Task, params={"source": "active"})
        if task.id != task_id:
            raise invalid_response()
        return task

    async def create(
        self, title: str, *, project_id: str, notes: str | None, parent_task_id: str | None,
    ) -> Task:
        payload: dict[str, str | bool] = {"title": title, "isIgnoreShortSyntax": True}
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

    async def _request(self, method: str, path: str, result_type: type[T], **kwargs: Any) -> T:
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
            raise invalid_response(outcome_unknown=writes) from None
        if not isinstance(envelope, dict):
            raise invalid_response(outcome_unknown=writes)
        if not response.is_success or envelope.get("ok") is not True:
            raise self._upstream_error(response.status_code, envelope, writes)
        try:
            return TypeAdapter(result_type).validate_python(envelope["data"], strict=True)
        except (KeyError, ValidationError):
            raise invalid_response(outcome_unknown=writes) from None

    @staticmethod
    def _upstream_error(status: int, envelope: dict[str, Any], writes: bool) -> BridgeError:
        error = envelope.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        if status == 404 and code == "TASK_NOT_FOUND":
            return BridgeError(404, "TASK_NOT_FOUND", "The active task was not found.")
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
