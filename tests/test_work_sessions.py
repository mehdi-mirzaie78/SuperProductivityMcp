import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

import httpx
import httpx2
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from mcp.client import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent

from sp_bridge.app import Settings, create_app


class DesktopSimulation:
    """Stateful HTTP stand-in for the documented v20.2 desktop route subset."""

    def __init__(self) -> None:
        self.tasks = {}
        self.current = None
        self.remote = None
        self.writes = []
        self.create_loses_response = False
        self.patch_loses_response = False
        self.reject_start = False
        self.ignore_timer_writes = False
        self.status_delay = 0.0
        self.archived_projects: set[str] = set()
        self.parent_project_on_create: str | None = None
        self.app = FastAPI()
        self.app.add_api_route("/{path:path}", self.handle, methods=["GET", "POST", "PATCH"])

    def add_task(self, title="Existing task", project="INBOX_PROJECT", notes="", *, parent_id=None) -> dict:
        task_id = f"task-{len(self.tasks) + 1}"
        task = {
            "id": task_id, "title": title, "projectId": project, "notes": notes,
            "isDone": False, "timeSpent": 0, "subTaskIds": [],
        }
        self.tasks[task_id] = task
        if parent_id is not None:
            task["parentId"] = parent_id
            self.tasks[parent_id]["subTaskIds"].append(task_id)
        return task

    @staticmethod
    def ok(data, status=200):
        return JSONResponse({"ok": True, "data": data}, status_code=status)

    @staticmethod
    def error(code, status):
        return JSONResponse(
            {"ok": False, "error": {"code": code, "message": "Private upstream information"}},
            status_code=status,
        )

    async def handle(self, request: Request, path: str):
        assert request.headers.get("Authorization") == "Bearer fake-desktop-token"
        if request.method != "GET":
            self.writes.append((request.method, path))

        if path == "status":
            status = {"currentTaskId": self.current, "trackingOnOtherDevice": self.remote}
            if self.status_delay:
                await asyncio.sleep(self.status_delay)
            return self.ok(status)
        if path == "projects":
            return self.ok([{"id": "WORK", "title": "Work"}])
        if path == "tasks" and request.method == "GET":
            query = request.query_params.get("query", "").lower()
            project = request.query_params.get("projectId")
            include_done = request.query_params.get("includeDone") == "true"
            assert request.query_params.get("source") == "active"
            return self.ok([
                task for task in self.tasks.values() if query in task["title"].lower()
                and (project is None or project == task["projectId"]) and (include_done or not task["isDone"])
            ])
        if path == "tasks" and request.method == "POST":
            body = await request.json()
            assert body.pop("isIgnoreShortSyntax") is True
            if "parentId" in body:
                assert set(body) <= {"title", "parentId", "notes"}
                parent = self.tasks.get(body["parentId"])
                if parent is None:
                    return self.error("PARENT_NOT_FOUND", 404)
                if parent.get("parentId"):
                    return self.error("INVALID_PARENT", 400)
                if self.parent_project_on_create is not None:
                    parent["projectId"] = self.parent_project_on_create
                task = self.add_task(
                    body["title"], parent["projectId"], body.get("notes", ""), parent_id=parent["id"],
                )
            else:
                assert set(body) <= {"title", "projectId", "notes"}
                task = self.add_task(body["title"], body["projectId"], body.get("notes", ""))
            if self.create_loses_response:
                raise httpx.ReadTimeout("Write committed before the simulated timeout")
            return self.ok(task, 201)
        if path == "task-control/stop" and request.method == "POST":
            assert self.current is not None
            if not self.ignore_timer_writes:
                self.tasks[self.current]["timeSpent"] += 15000
                self.current = None
            return self.ok({"currentTaskId": None})
        if path.startswith("tasks/"):
            parts = path.split("/")
            task = self.tasks.get(parts[1])
            if task is None:
                return self.error("TASK_NOT_FOUND", 404)
            if len(parts) == 3 and parts[2] == "start" and request.method == "POST":
                if self.reject_start:
                    return self.error("APP_NOT_READY", 503)
                if not self.ignore_timer_writes:
                    self.current = task["id"]
                return self.ok({"currentTaskId": task["id"]})
            if len(parts) == 2 and request.method == "GET":
                assert request.query_params.get("source") == "active"
                if task["projectId"] in self.archived_projects:
                    return self.error("TASK_NOT_FOUND", 404)
                return self.ok(task)
            if len(parts) == 2 and request.method == "PATCH":
                body = await request.json()
                if "title" in body:
                    assert body.pop("isIgnoreShortSyntax") is True
                assert set(body) <= {"title", "notes", "isDone"}
                task.update(body)
                if self.patch_loses_response:
                    raise httpx.ReadTimeout("Write committed before the simulated timeout")
                return self.ok(task)
        return self.error("SIMULATION_ROUTE_UNIMPLEMENTED", 501)


class WorkSessionsTest(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.settings = Settings(
            "fake-desktop-token", "fake-bridge-token-0123456789", Path(temporary.name) / "creations.sqlite3",
        )
        self.desktop = DesktopSimulation()
        self.base_url = "http://127.0.0.1:8765"
        self.headers = {"Authorization": f"Bearer {self.settings.bridge_token}"}

    @asynccontextmanager
    async def bridge(self):
        transport = httpx.ASGITransport(app=self.desktop.app)
        app = create_app(self.settings, desktop_transport=transport)
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=self.base_url, headers=self.headers,
        ) as client:
            yield app, client

    @asynccontextmanager
    async def mcp_session(self):
        async with (
            self.bridge() as (app, rest),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=self.headers) as mcp_http,
            streamable_http_client(f"{self.base_url}/mcp", http_client=mcp_http) as streams,
            ClientSession(*streams, read_timeout_seconds=8) as session,
        ):
            await session.initialize()
            yield session, rest

    async def test_mcp_starts_and_finishes_same_task_rest_can_read(self):
        async with self.mcp_session() as (session, rest):
            tools = await session.list_tools()
            self.assertEqual(len(tools.tools), 12)
            projects = await session.call_tool("list_projects", {})
            self.assertFalse(projects.is_error, projects.content)
            prompt = await session.get_prompt("work_session")
            message = prompt.messages[0].content
            assert isinstance(message, TextContent)
            self.assertIn("directly observed", message.text)
            result = await session.call_tool("start_work", {
                "title": " Investigate #123 ", "project_id": "WORK", "request_id": "session-1",
            })
            self.assertFalse(result.is_error, result.content)
            self.assertTrue(result.structured_content["tracking"])
            task_id = result.structured_content["task"]["id"]
            search = (await rest.get("/tasks", params={"query": "#123", "project_id": "WORK"})).json()
            self.assertEqual(search["tasks"][0]["title"], "Investigate #123")
            self.assertNotIn("notes", search["tasks"][0])
            notes_update = await rest.patch(f"/tasks/{task_id}", json={"notes": "- [ ] Verify the import"})
            self.assertEqual(notes_update.status_code, 200)
            completion = await session.call_tool("finish_work", {
                "task_id": task_id, "title": "Fix #123 import errors", "summary": "- Added import validation",
            })
            self.assertFalse(completion.is_error, completion.content)
            saved = completion.structured_content["task"]
            self.assertEqual(saved["notes"], "- [ ] Verify the import\n\n- Added import validation")
            self.assertEqual(saved["time_spent_ms"], 15000)
            self.assertTrue(saved["is_done"])
            self.assertIsNone(self.desktop.current)
            self.assertEqual((await rest.get(f"/tasks/{task_id}")).json(), saved)
        self.assertEqual(self.desktop.writes, [
            ("POST", "tasks"), ("POST", "tasks/task-1/start"), ("PATCH", "tasks/task-1"),
            ("POST", "task-control/stop"), ("PATCH", "tasks/task-1"),
        ])

    async def test_direct_timer_tools_verify_saved_state_and_refuse_a_local_switch(self):
        task = self.desktop.add_task()
        other = self.desktop.add_task()
        async with self.mcp_session() as (session, _):
            selected = {"task_id": task["id"]}
            start = await session.call_tool("start_timer", selected)
            self.assertFalse(start.is_error, start.content)
            self.assertEqual(start.structured_content, {
                "current_task_id": task["id"], "tracking_on_other_device": None,
            })
            task["isDone"] = True  # The app can mark a running task done.
            retry = await session.call_tool("start_timer", selected)
            self.assertFalse(retry.is_error, retry.content)
            self.assertEqual(retry.structured_content, start.structured_content)
            for tool in ("start_timer", "stop_timer"):
                conflict = await session.call_tool(tool, {"task_id": other["id"]})
                self.assertTrue(conflict.is_error)
                message = conflict.content[0]
                assert isinstance(message, TextContent)
                self.assertIn("OTHER_TASK_ACTIVE", message.text)
                self.assertEqual(self.desktop.current, task["id"])
            self.desktop.archived_projects.add(task["projectId"])
            hidden = await session.call_tool("get_task", selected)
            self.assertTrue(hidden.is_error)
            for _ in range(2):
                stop = await session.call_tool("stop_timer", selected)
                self.assertFalse(stop.is_error, stop.content)
                self.assertEqual(stop.structured_content, {"current_task_id": None, "tracking_on_other_device": None})
            status = await session.call_tool("get_status", {})
            self.assertFalse(status.is_error, status.content)
            self.assertEqual(status.structured_content, stop.structured_content)
        self.assertEqual(self.desktop.writes, [("POST", "tasks/task-1/start"), ("POST", "task-control/stop")])

    async def test_direct_timer_tools_respect_supersync_tracking(self):
        task = self.desktop.add_task()
        other = self.desktop.add_task()
        selected = {"task_id": task["id"]}
        async with self.mcp_session() as (session, _):
            for remote_id in (other["id"], None):
                self.desktop.remote = {"taskId": remote_id, "deviceLabel": "Browser", "sinceTs": 10}
                conflict = await session.call_tool("start_timer", selected)
                self.assertTrue(conflict.is_error)
                message = conflict.content[0]
                assert isinstance(message, TextContent)
                self.assertIn("REMOTE_TIMER_ACTIVE", message.text)
                self.assertIn("Browser", message.text)
            self.desktop.remote = {"taskId": task["id"], "deviceLabel": "Browser", "sinceTs": 10}
            retry = await session.call_tool("start_timer", selected)
            self.assertFalse(retry.is_error, retry.content)
            self.assertEqual(retry.structured_content, {
                "current_task_id": None, "tracking_on_other_device": {"task_id": task["id"], "device_label": "Browser"},
            })
            remote_stop = await session.call_tool("stop_timer", selected)
            self.assertTrue(remote_stop.is_error)
            message = remote_stop.content[0]
            assert isinstance(message, TextContent)
            self.assertIn("REMOTE_TIMER_ACTIVE", message.text)
        self.assertEqual(self.desktop.writes, [])

    async def test_direct_timer_tools_require_saved_state_after_desktop_acknowledges_write(self):
        task = self.desktop.add_task()
        selected = {"task_id": task["id"]}
        self.desktop.ignore_timer_writes = True
        async with self.mcp_session() as (session, _):
            for tool, current in (("start_timer", None), ("stop_timer", task["id"])):
                self.desktop.current = current
                result = await session.call_tool(tool, selected)
                self.assertTrue(result.is_error)
                message = result.content[0]
                assert isinstance(message, TextContent)
                self.assertIn("TIMER_STATE_UNCONFIRMED", message.text)
                self.assertEqual(self.desktop.current, current)
        self.assertEqual(self.desktop.writes, [("POST", "tasks/task-1/start"), ("POST", "task-control/stop")])

    async def test_remote_and_local_conflicts_leave_timers_alone(self):
        task = self.desktop.add_task()
        self.desktop.remote = {"taskId": None, "deviceLabel": "Browser", "sinceTs": 10}
        async with self.bridge() as (_, client):
            result = await client.post("/work/start", json={"title": "New", "request_id": "request"})
            self.assertEqual(result.json()["error"]["code"], "REMOTE_TIMER_ACTIVE")
            result = await client.post("/work/pause", json={"task_id": task["id"]})
            self.assertEqual(result.status_code, 409)
            self.desktop.remote = None
            self.desktop.current = self.desktop.add_task("Other task")["id"]
            result = await client.post("/work/start", json={"task_id": task["id"]})
            self.assertEqual(result.json()["error"]["code"], "OTHER_TASK_ACTIVE")
            result = await client.post("/work/pause", json={"task_id": task["id"]})
            self.assertEqual(result.status_code, 409)
            self.assertEqual(self.desktop.writes, [])
            result = await client.post("/work/finish", json={
                "task_id": task["id"], "title": "Reviewed notes", "summary": "Left open", "mark_done": False,
            })
            self.assertFalse(result.json()["task"]["is_done"])
            self.assertFalse(result.json()["timer_stopped"])
            self.assertEqual(self.desktop.current, "task-2")

    async def test_task_create_and_polish_leaves_another_timer_alone(self):
        self.desktop.current = self.desktop.add_task("Tracked separately")["id"]
        title = "پیاده‌سازی دستیار هوشمند - یکپارچه‌سازی SSO #42"
        notes = "- [x] بررسی [مستندات](https://example.com/docs)\n- [ ] آزمایش ایجاد Session پس از ورود با SSO"
        command = {
            "title": f" {title} ", "notes": notes, "request_id": "task-create",
        }
        async with self.bridge() as (_, client):
            created = (await client.post("/tasks", json=command)).json()
            self.assertEqual(created["title"], title)
            self.assertEqual(created["project_id"], "INBOX_PROJECT")
            self.assertEqual(created["notes"], notes)
            self.assertFalse(created["is_done"])
            retry = (await client.post("/tasks", json=command)).json()
            self.assertEqual(retry["id"], created["id"])
            conflict = await client.post("/work/start", json={"title": title, "request_id": "task-create"})
            self.assertEqual(conflict.json()["error"]["code"], "REQUEST_ID_REUSED")
            edited_notes = f"{notes}\n- [ ] آزمایش خروج"
            changed = (await client.patch(f"/tasks/{created['id']}", json={"notes": edited_notes})).json()
            self.assertEqual(changed["notes"], edited_notes)
            self.assertEqual(changed["title"], title)
            self.assertEqual(changed["time_spent_ms"], 0)
        self.assertEqual(self.desktop.current, "task-1")
        self.assertEqual(self.desktop.writes, [("POST", "tasks"), ("PATCH", "tasks/task-2")])

    async def test_set_task_done_is_explicit_retry_safe_and_keeps_native_timer(self):
        task = self.desktop.add_task(notes="Existing notes")
        task_id = task["id"]
        self.desktop.current = task_id
        async with self.mcp_session() as (session, rest):
            for _ in range(2):
                done = await session.call_tool("set_task_done", {"task_id": task_id, "is_done": True})
                self.assertFalse(done.is_error, done.content)
                result = done.structured_content
                assert result is not None
                self.assertIs(result["is_done"], True)
                self.assertEqual(result["notes"], "Existing notes")
                self.assertEqual(self.desktop.current, task_id)
            invalid = await rest.put(f"/tasks/{task_id}/done", json={"is_done": "false"})
            self.assertEqual(invalid.status_code, 422)
            for _ in range(2):
                reopened = await rest.put(f"/tasks/{task_id}/done", json={"is_done": False})
                self.assertEqual(reopened.status_code, 200)
                self.assertIs(reopened.json()["is_done"], False)
                self.assertEqual(self.desktop.current, task_id)
        self.assertEqual(self.desktop.writes, [("PATCH", f"tasks/{task_id}")] * 2)

    async def test_child_create_inherits_project_and_reuses_request_across_restarts(self):
        parent = self.desktop.add_task(project="WORK")
        other_parent = self.desktop.add_task()
        command = {
            "title": "آزمایش Session", "notes": "- [ ] بررسی Session پس از ورود با SSO",
            "request_id": "child-create", "parent_task_id": parent["id"],
        }
        async with self.mcp_session() as (session, _):
            child = await session.call_tool("create_task", command)
            self.assertFalse(child.is_error, child.content)
            saved = child.structured_content
            assert saved is not None
            self.assertEqual(saved["parent_id"], parent["id"])
            self.assertEqual(saved["project_id"], "WORK")
            self.assertEqual(saved["notes"], command["notes"])
        async with self.bridge() as (_, rest):
            replay = await rest.post("/tasks", json=command)
            self.assertEqual(replay.json(), saved)
            parent_readback = await rest.get(f"/tasks/{parent['id']}")
            self.assertEqual(parent_readback.json()["subtask_ids"], [saved["id"]])
            conflict = await rest.post("/tasks", json={**command, "parent_task_id": other_parent["id"]})
            self.assertEqual(conflict.status_code, 409)
            self.assertEqual(conflict.json()["error"]["code"], "REQUEST_ID_REUSED")
        self.assertEqual(self.desktop.writes, [("POST", "tasks")])

    async def test_child_create_inherits_project_when_parent_moves_during_creation(self):
        parent = self.desktop.add_task(project="WORK")
        self.desktop.parent_project_on_create = "NEW_WORK"
        async with self.bridge() as (_, rest):
            response = await rest.post("/tasks", json={
                "title": "Child", "notes": "- [ ] Verify setup",
                "request_id": "child-create", "parent_task_id": parent["id"],
            })
        self.assertEqual(response.status_code, 200)
        child = response.json()
        self.assertEqual(child["project_id"], "NEW_WORK")
        self.assertEqual(child["parent_id"], parent["id"])
        self.assertEqual(parent["subTaskIds"], [child["id"]])

    async def test_invalid_parent_never_creates_a_top_level_task(self):
        parent = self.desktop.add_task()
        child = self.desktop.add_task(parent_id=parent["id"])
        archived = self.desktop.add_task(project="OLD")
        self.desktop.archived_projects.add("OLD")
        command = {"title": "Child", "notes": "- [ ] Verify setup", "request_id": "child-create"}
        async with self.bridge() as (_, rest):
            for invalid_parent, status, code in (
                ("absent", 404, "PARENT_NOT_FOUND"),
                (archived["id"], 404, "PARENT_NOT_FOUND"),
                (child["id"], 422, "INVALID_PARENT"),
            ):
                response = await rest.post("/tasks", json={**command, "parent_task_id": invalid_parent})
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json()["error"]["code"], code)
            both = await rest.post("/tasks", json={**command, "parent_task_id": parent["id"], "project_id": "WORK"})
            self.assertEqual(both.status_code, 422)
        self.assertEqual(self.desktop.writes, [])

    async def test_child_create_timeout_after_commit_does_not_duplicate(self):
        parent = self.desktop.add_task()
        self.desktop.create_loses_response = True
        command = {
            "title": "Child", "notes": "- [ ] Verify setup", "request_id": "child-create", "parent_task_id": parent["id"],
        }
        for _ in range(2):
            async with self.bridge() as (_, rest):
                response = await rest.post("/tasks", json=command)
                self.assertEqual(response.json()["error"]["code"], "CREATE_OUTCOME_UNKNOWN")
        self.assertEqual(len(parent["subTaskIds"]), 1)
        self.assertEqual(self.desktop.writes, [("POST", "tasks")])

    async def test_created_task_survives_restarts_and_replay_does_not_restart_timer(self):
        new_task = {"title": "New", "request_id": "request"}
        self.desktop.reject_start = True
        async with self.bridge() as (_, client):
            result = await client.post("/work/start", json=new_task)
            self.assertEqual(result.json()["error"]["task_id"], "task-1")
            self.assertEqual(result.json()["error"]["code"], "DESKTOP_NOT_READY")
        self.desktop.reject_start = False
        async with self.bridge() as (_, client):
            first, second = await asyncio.gather(
                client.post("/work/start", json=new_task), client.post("/work/start", json=new_task),
            )
            self.assertEqual(first.json(), second.json())
            self.assertEqual(first.json()["task"]["project_id"], "INBOX_PROJECT")
            self.assertTrue(first.json()["tracking"])
            pause = await client.post("/work/pause", json={"task_id": "task-1"})
            self.assertTrue(pause.json()["timer_stopped"])
            replay = await client.post("/work/start", json=new_task)
            self.assertFalse(replay.json()["tracking"])
            conflict = await client.post("/work/start", json={**new_task, "title": "Different"})
            self.assertEqual(conflict.json()["error"]["code"], "REQUEST_ID_REUSED")
        self.assertEqual(self.desktop.writes.count(("POST", "tasks")), 1)
        self.assertEqual(self.desktop.writes.count(("POST", "tasks/task-1/start")), 2)
        self.assertIsNone(self.desktop.current)

    async def test_create_timeout_after_commit_is_never_replayed(self):
        self.desktop.create_loses_response = True
        new_task = {"title": "New", "request_id": "request"}
        for _ in range(2):
            async with self.bridge() as (_, client):
                result = await client.post("/work/start", json=new_task)
                self.assertEqual(result.json()["error"]["code"], "CREATE_OUTCOME_UNKNOWN")
        self.assertEqual(self.desktop.writes, [("POST", "tasks")])
        self.assertEqual(len(self.desktop.tasks), 1)

    async def test_two_bridge_instances_share_the_timer_mutation_lock(self):
        self.desktop.add_task()
        self.desktop.add_task()
        self.desktop.status_delay = 0.04
        async with self.bridge() as (_, first), self.bridge() as (_, second):
            results = await asyncio.gather(
                first.post("/work/start", json={"task_id": "task-1"}),
                second.post("/work/start", json={"task_id": "task-2"}),
            )
        self.assertEqual(sorted(response.status_code for response in results), [200, 409])
        self.assertEqual(len(self.desktop.writes), 1)

    async def test_finish_timeout_after_commit_preserves_notes_and_retries_safely(self):
        task = self.desktop.add_task(notes="Original")
        self.desktop.current = task["id"]
        self.desktop.patch_loses_response = True
        command = {"task_id": task["id"], "title": "Final", "summary": "Verified result"}
        async with self.bridge() as (_, client):
            failed = await client.post("/work/finish", json=command)
            self.assertEqual(failed.status_code, 504)
            self.assertTrue(failed.json()["error"]["timer_stopped"])
            self.assertTrue(failed.json()["error"]["outcome_unknown"])
            self.assertEqual(failed.json()["error"]["task_id"], task["id"])
            retry = await client.post("/work/finish", json=command)
            self.assertEqual(retry.json()["task"]["notes"], "Original\n\nVerified result")
            self.assertEqual(retry.json()["task"]["time_spent_ms"], 15000)
        self.assertEqual(self.desktop.writes, [("POST", "task-control/stop"), ("PATCH", "tasks/task-1")])

    async def test_auth_schema_and_invalid_inputs(self):
        task = self.desktop.add_task(notes="Old notes")
        async with self.bridge() as (_, client):
            self.assertEqual((await client.get("/health", headers={"Authorization": ""})).status_code, 200)
            schema = (await client.get("/openapi.json")).json()
            self.assertEqual(schema["paths"]["/work/start"]["post"]["security"], [{"HTTPBearer": []}])
            self.assertEqual((await client.get("/status", headers={"Authorization": ""})).status_code, 401)
            self.assertEqual((await client.post("/mcp", headers={"Authorization": ""})).status_code, 401)
            self.assertEqual((await client.get("/status", headers={"Origin": "https://example.org"})).status_code, 403)
            self.assertEqual((await client.get("/status", headers={"Host": "example.org"})).status_code, 400)
            self.assertEqual((await client.post("/work/start", json={"title": "No request ID"})).status_code, 422)
            error = (await client.get("/tasks/absent")).json()["error"]
            self.assertEqual(error["code"], "TASK_NOT_FOUND")
            self.assertNotIn("Private", error["message"])
            missing = await client.post("/tasks", json={"title": "No description", "request_id": "missing"})
            self.assertEqual(missing.status_code, 422)
            for notes in ("", "Paragraph", "- [ ]   ", "- [ ] First step\n## Heading"):
                bad_notes = await client.patch(f"/tasks/{task['id']}", json={"notes": notes})
                self.assertEqual(bad_notes.status_code, 422)
                self.assertIn("Markdown checklist", bad_notes.json()["error"]["message"])
            self.assertEqual(self.desktop.writes, [])
            update = await client.patch(f"/tasks/{task['id']}", json={"title": "Updated title"})
            self.assertEqual(update.json()["notes"], "Old notes")
            self.assertEqual(update.json()["title"], "Updated title")
