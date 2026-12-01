import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager, closing
from dataclasses import replace
from hashlib import sha256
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
from sp_bridge.profiles import Capability, Profile, persian_checklist


class DesktopSimulation:
    """Stateful HTTP stand-in for the documented v20.2 desktop route subset."""

    def __init__(self) -> None:
        self.tasks = {}
        self.notes: dict[str, dict] = {}
        self.counters: dict[str, dict] = {}
        self.current = None
        self.remote = None
        self.writes = []
        self.requests = []
        self.create_loses_response = False
        self.patch_loses_response = False
        self.reject_start = False
        self.ignore_timer_writes = False
        self.status_delay = 0.0
        self.status_unavailable = False
        self.archived_projects: set[str] = set()
        self.archived_tasks: set[str] = set()
        self.archive_ignores_children = False
        self.archive_loses_response = False
        self.restore_leaves_archived_children = False
        self.also_active: set[str] = set()
        self.time_loses_response = False
        self.time_response_omits_buckets = False
        self.time_available = True
        self.issue_urls: dict[str, str] = {}
        self.issue_url_lookups: list[str] = []
        self.notes_available = True
        self.notes_ignore_project_filter = False
        self.counters_available = True
        self.focus: dict | None = {"mode": "Flowtime", "cycle": 1, "isSessionDone": False, "timer": None}
        self.create_ignores_planning = False
        self.create_response_project: str | None = None
        self.repeat_rules: dict[str, dict] = {}
        self.recurrence_available = True
        self.repeat_create_loses_response = False
        self.repeat_response_omits_pause_state = False
        self.today: str | None = None
        self.parent_project_on_create: str | None = None
        self.app = FastAPI()
        self.app.add_api_route("/{path:path}", self.handle, methods=["GET", "POST", "PUT", "PATCH", "DELETE"])

    def add_task(self, title="Existing task", project="INBOX_PROJECT", notes="", *, parent_id=None) -> dict:
        task_id = f"task-{len(self.tasks) + 1}"
        task = {
            "id": task_id, "title": title, "projectId": project, "notes": notes,
            "isDone": False, "timeSpent": 0, "timeSpentOnDay": {}, "subTaskIds": [],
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

    async def repeat(self, request: Request, path: str):
        if not self.recurrence_available:
            return self.error("NOT_FOUND", 404)
        if path == "task-repeat-cfgs":
            if request.method == "GET":
                project = request.query_params.get("projectId")
                return self.ok([rule for rule in self.repeat_rules.values() if project is None or project == rule["projectId"]])
            assert request.method == "POST"
            changes = await request.json()
            task = self.tasks[changes.pop("taskId")]
            rule_id = f"repeat-{len(self.repeat_rules) + 1}"
            rule = {
                "id": rule_id, "title": task["title"], "projectId": task["projectId"], "isPaused": False,
                "quickSetting": "DAILY", "repeatCycle": "DAILY", "repeatEvery": 1, **changes,
            }
            task["repeatCfgId"] = rule_id
            self.repeat_rules[rule_id] = rule
            if self.repeat_create_loses_response:
                raise httpx.ReadTimeout("Rule created before the simulated timeout")
            return self.ok(rule, 201)
        rule_id = path.split("/")[1]
        rule = self.repeat_rules.get(rule_id)
        if rule is None:
            return self.error("REPEAT_CFG_NOT_FOUND", 404)
        if request.method == "DELETE":
            del self.repeat_rules[rule_id]
            return self.ok({"id": rule_id, "deleted": True})
        if request.method == "PATCH":
            rule.update(await request.json())
            if self.repeat_response_omits_pause_state:
                return self.ok({field: value for field, value in rule.items() if field != "isPaused"})
        return self.ok(rule)

    async def write_day_time(self, request: Request, task: dict):
        body = await request.json()
        assert set(body) == {"date", "duration"}
        day = body["date"]
        buckets = task["timeSpentOnDay"]
        total = buckets.get(day, 0) + body["duration"] if request.method == "POST" else body["duration"]
        assert 0 <= total <= 86_400_000
        if total:
            buckets[day] = total
        else:
            buckets.pop(day, None)
        task["timeSpent"] = sum(buckets.values())
        if self.time_loses_response:
            raise httpx.ReadTimeout("Time saved before the simulated timeout")
        if self.time_response_omits_buckets:
            return self.ok({field: value for field, value in task.items() if field != "timeSpentOnDay"})
        return self.ok(task)

    async def handle(self, request: Request, path: str):
        assert request.headers.get("Authorization") == "Bearer fake-desktop-token"
        self.requests.append((request.method, path))
        if request.method != "GET":
            self.writes.append((request.method, path))

        if path == "status":
            if self.status_unavailable:
                return self.error("APP_NOT_READY", 503)
            status = {"currentTaskId": self.current, "trackingOnOtherDevice": self.remote}
            if self.today is not None:
                status["todayStr"] = self.today
            if self.status_delay:
                await asyncio.sleep(self.status_delay)
            return self.ok(status)
        if path == "focus":
            return self.ok(self.focus) if self.focus is not None else self.error("NOT_FOUND", 404)
        if path == "projects":
            return self.ok([{"id": "WORK", "title": "Work"}])
        if path == "tags":
            return self.ok([{"id": "FOCUS", "title": "Focus"}])
        if path == "notes" or path.startswith("notes/"):
            assert request.method == "GET"
            if not self.notes_available:
                return self.error("NOT_FOUND", 404)
            if path == "notes":
                project_id = request.query_params["projectId"]
                return self.ok([
                    note for note in self.notes.values()
                    if self.notes_ignore_project_filter or note.get("projectId") == project_id
                ])
            note = self.notes.get(path.removeprefix("notes/"))
            return self.ok(note) if note is not None else self.error("NOTE_NOT_FOUND", 404)
        if path == "simple-counters" or path.startswith("simple-counters/"):
            assert request.method == "GET"
            if not self.counters_available:
                return self.error("NOT_FOUND", 404)
            if path == "simple-counters":
                return self.ok(list(self.counters.values()))
            counter = self.counters.get(path.removeprefix("simple-counters/"))
            return self.ok(counter) if counter is not None else self.error("SIMPLE_COUNTER_NOT_FOUND", 404)
        if path.split("/")[0] == "task-repeat-cfgs":
            return await self.repeat(request, path)
        if path == "tasks" and request.method == "GET":
            assert "include" not in request.query_params
            query = request.query_params.get("query", "").lower()
            project = request.query_params.get("projectId")
            include_done = request.query_params.get("includeDone") == "true"
            source = request.query_params["source"]
            tag = request.query_params.get("tagId")
            return self.ok([
                task for task in self.tasks.values() if query in task["title"].lower()
                and (project is None or project == task["projectId"]) and (include_done or not task["isDone"])
                and (
                    source == "all" or (task["id"] in self.archived_tasks) == (source == "archived")
                    or (source == "active" and task["id"] in self.also_active)
                )
                and (source != "active" or task["projectId"] not in self.archived_projects)
                and (
                    tag is None or tag in task.get("tagIds", [])
                    or (tag == "TODAY" and self.today is not None and task.get("dueDay") == self.today)
                )
            ])
        if path == "tasks" and request.method == "POST":
            body = await request.json()
            assert body.pop("isIgnoreShortSyntax") is True
            planning = {
                name: body.pop(name) for name in ("tagIds", "dueDay", "dueWithTime",
                                                 "deadlineDay", "deadlineWithTime", "timeEstimate")
                if name in body
            }
            if "parentId" in body:
                assert "tagIds" not in planning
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
            if not self.create_ignores_planning:
                task.update(planning)
                if self.today and task.get("deadlineDay") == self.today and task.get("dueDay", "") < self.today:
                    task.update(dueDay=self.today, dueWithTime=None)
            if self.create_loses_response:
                raise httpx.ReadTimeout("Write committed before the simulated timeout")
            if self.create_response_project is not None:
                return self.ok({**task, "projectId": self.create_response_project}, 201)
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
            if len(parts) == 3 and parts[2] in {"archive", "restore"} and request.method == "POST":
                assert not task.get("parentId")
                archive = parts[2] == "archive"
                task_ids = [task["id"]]
                if not self.archive_ignores_children:
                    task_ids.extend(task["subTaskIds"])
                if archive:
                    # Desktop v20.2.0 clears its local timer on any archive event.
                    self.current = None
                    self.archived_tasks.update(task_ids)
                else:
                    self.archived_tasks.difference_update(task_ids)
                    if self.restore_leaves_archived_children:
                        self.archived_tasks.update(task["subTaskIds"])
                        self.also_active.update(task["subTaskIds"])
                if self.archive_loses_response:
                    raise httpx.ReadTimeout("Archive transition saved before the simulated timeout")
                return self.ok({"id": task["id"], "archived": True} if archive else task)
            if len(parts) == 3 and parts[2] == "time" and request.method in {"POST", "PUT"}:
                if not self.time_available:
                    return self.error("NOT_FOUND", 404)
                assert not task["subTaskIds"] and task["id"] not in self.archived_tasks
                return await self.write_day_time(request, task)
            if len(parts) == 3 and parts[2] == "start" and request.method == "POST":
                if self.reject_start:
                    return self.error("APP_NOT_READY", 503)
                if not self.ignore_timer_writes:
                    self.current = task["id"]
                return self.ok({"currentTaskId": task["id"]})
            if len(parts) == 2 and request.method == "GET":
                source = request.query_params["source"]
                if (source == "active" and task["projectId"] in self.archived_projects) or (
                    task["id"] in self.archived_tasks and task["id"] not in self.also_active
                ):
                    return self.error("TASK_NOT_FOUND", 404)
                if "include" in request.query_params:
                    assert request.query_params["include"] == "issueUrl"
                    self.issue_url_lookups.append(task["id"])
                    if task["id"] in self.issue_urls:
                        return self.ok({**task, "issueUrl": self.issue_urls[task["id"]]})
                return self.ok(task)
            if len(parts) == 2 and request.method == "PATCH":
                body = await request.json()
                if "title" in body:
                    assert body.pop("isIgnoreShortSyntax") is True
                assert set(body) <= {
                    "title", "notes", "isDone", "projectId", "tagIds", "dueDay", "dueWithTime",
                    "deadlineDay", "deadlineWithTime", "timeEstimate",
                }
                task.update(body)
                if "deadlineDay" in body and self.today is not None and body["deadlineDay"] == self.today:
                    task.update(dueDay=self.today, dueWithTime=None)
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
            profile=persian_checklist(),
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

    def enable(self, *names: Capability) -> None:
        profile = persian_checklist()
        capabilities = profile.enabled_capabilities + names
        self.settings = replace(self.settings, profile=profile.model_copy(update={"enabled_capabilities": capabilities}))

    async def test_archive_and_restore_tree_are_verified_and_repeat_safe(self):
        self.enable("archive")
        parent = self.desktop.add_task()
        child = self.desktop.add_task(parent_id=parent["id"])
        hidden = self.desktop.add_task(project="ARCHIVED_PROJECT")
        self.desktop.archived_projects.add(hidden["projectId"])
        original_fields = {
            "task_id": parent["id"], "subtask_ids": [child["id"]], "hidden_by_archived_project": False,
        }
        async with self.mcp_session() as (session, rest):
            blocked = await rest.post(f"/tasks/{hidden['id']}/archive")
            self.assertEqual(blocked.json()["error"]["code"], "TASK_IN_ARCHIVED_PROJECT")
            already_restored = await rest.post(f"/tasks/{hidden['id']}/restore")
            self.assertTrue(already_restored.json()["hidden_by_archived_project"])
            self.assertFalse(already_restored.json()["archived"])
            blocked = await rest.post(f"/tasks/{child['id']}/archive")
            self.assertEqual(blocked.json()["error"]["task_id"], parent["id"])
            self.assertEqual(blocked.json()["error"]["code"], "TOP_LEVEL_TASK_REQUIRED")
            self.assertEqual(self.desktop.writes, [])

            self.desktop.archive_loses_response = True
            for _ in range(2):
                archived = await session.call_tool("archive_task", {"task_id": parent["id"]})
                self.assertFalse(archived.is_error, archived.content)
                self.assertEqual(archived.structured_content, {**original_fields, "archived": True})
            self.assertEqual((await rest.get(f"/tasks/{child['id']}", params={"source": "archived"})).status_code, 200)
            blocked = await rest.post(f"/tasks/{child['id']}/restore")
            self.assertEqual(blocked.json()["error"]["code"], "TOP_LEVEL_TASK_REQUIRED")

            for _ in range(2):
                restored = await rest.post(f"/tasks/{parent['id']}/restore")
                self.assertEqual(restored.json(), {**original_fields, "archived": False})
            self.assertEqual((await rest.get(f"/tasks/{child['id']}")).status_code, 200)
            self.assertEqual(self.desktop.writes, [
                ("POST", f"tasks/{parent['id']}/archive"), ("POST", f"tasks/{parent['id']}/restore"),
            ])
            self.desktop.archived_tasks.add(hidden["id"])
            for _ in range(2):
                restored_hidden = await rest.post(f"/tasks/{hidden['id']}/restore")
                self.assertTrue(restored_hidden.json()["hidden_by_archived_project"])
                self.assertFalse(restored_hidden.json()["archived"])
            self.assertEqual(self.desktop.writes.count(("POST", f"tasks/{hidden['id']}/restore")), 1)

    async def test_archive_refuses_to_interrupt_an_active_local_timer(self):
        self.enable("archive")
        tracked_id = self.desktop.add_task("Currently tracked")["id"]
        other_id = self.desktop.add_task("Archive candidate")["id"]
        self.desktop.current = tracked_id

        async with self.mcp_session() as (session, rest):
            for target_id in (tracked_id, other_id):
                with self.subTest(task_id=target_id):
                    result = await session.call_tool("archive_task", {"task_id": target_id})
                    self.assertTrue(result.is_error, result.content)
                    message = result.content[0]
                    assert isinstance(message, TextContent)
                    self.assertIn("LOCAL_TIMER_ACTIVE", message.text)
                    self.assertRegex(message.text, rf'"active_task_id":\s*"{tracked_id}"')

                    response = await rest.post(f"/tasks/{target_id}/archive")
                    self.assertEqual(response.status_code, 409)
                    error = response.json()["error"]
                    self.assertEqual(error["code"], "LOCAL_TIMER_ACTIVE")
                    self.assertEqual(error["active_task_id"], tracked_id)

            status = await session.call_tool("get_status", {})
            self.assertFalse(status.is_error, status.content)
            assert status.structured_content is not None
            self.assertEqual(status.structured_content["current_task_id"], tracked_id)

        self.assertEqual(self.desktop.writes, [])
        self.assertEqual(self.desktop.archived_tasks, set())

    async def test_archive_requires_a_successful_timer_status_read(self):
        self.enable("archive")
        task_id = self.desktop.add_task()["id"]
        self.desktop.status_unavailable = True
        path = f"/tasks/{task_id}/archive"

        async with self.bridge() as (_, rest):
            failed = await rest.post(path)
            self.assertEqual(failed.status_code, 503)
            self.assertEqual(failed.json()["error"]["code"], "DESKTOP_NOT_READY")
            self.assertEqual(self.desktop.writes, [])
            self.assertEqual(self.desktop.archived_tasks, set())

            self.desktop.status_unavailable = False
            archived = await rest.post(path)
            self.assertEqual(archived.status_code, 200)
            self.assertTrue(archived.json()["archived"])
        self.assertEqual(self.desktop.writes, [("POST", f"tasks/{task_id}/archive")])

    async def test_remote_only_archive_and_local_timer_restore_and_readback(self):
        self.enable("archive")
        target_id = self.desktop.add_task("Archive candidate")["id"]
        tracked_id = self.desktop.add_task("Tracked separately")["id"]
        self.desktop.remote = {"taskId": tracked_id, "deviceLabel": "Browser"}
        path = f"/tasks/{target_id}"

        async with self.bridge() as (_, rest):
            archived = await rest.post(f"{path}/archive")
            self.assertEqual(archived.status_code, 200)
            self.assertTrue(archived.json()["archived"])
            self.assertEqual(self.desktop.remote["taskId"], tracked_id)

            self.desktop.remote = None
            self.desktop.current = tracked_id
            repeated = await rest.post(f"{path}/archive")
            self.assertEqual(repeated.status_code, 200)
            self.assertEqual(repeated.json(), archived.json())
            restored = await rest.post(f"{path}/restore")
            self.assertEqual(restored.status_code, 200)
            self.assertFalse(restored.json()["archived"])

        self.assertEqual(self.desktop.current, tracked_id)
        self.assertEqual(self.desktop.writes, [
            ("POST", f"tasks/{target_id}/archive"), ("POST", f"tasks/{target_id}/restore"),
        ])

    async def test_archive_reports_unconfirmed_children_even_on_retry(self):
        self.enable("archive")
        parent = self.desktop.add_task()
        self.desktop.add_task(parent_id=parent["id"])
        self.desktop.archive_ignores_children = True
        async with self.bridge() as (_, rest):
            for _ in range(2):
                response = await rest.post(f"/tasks/{parent['id']}/archive")
                self.assertEqual(response.status_code, 502)
                self.assertEqual(response.json()["error"]["code"], "ARCHIVE_OUTCOME_UNKNOWN")
                self.assertTrue(response.json()["error"]["outcome_unknown"])
        self.assertEqual(len(self.desktop.writes), 1)

    async def test_restore_reports_children_that_remain_in_archive(self):
        self.enable("archive")
        parent = self.desktop.add_task()
        child = self.desktop.add_task(parent_id=parent["id"])
        self.desktop.archived_tasks.update((parent["id"], child["id"]))
        self.desktop.restore_leaves_archived_children = True
        async with self.bridge() as (_, rest):
            for _ in range(2):
                response = await rest.post(f"/tasks/{parent['id']}/restore")
                self.assertEqual(response.json()["error"]["code"], "ARCHIVE_OUTCOME_UNKNOWN")
            self.assertEqual((await rest.get(f"/tasks/{child['id']}")).status_code, 200)
            self.assertEqual((await rest.get(f"/tasks/{child['id']}", params={"source": "archived"})).status_code, 200)
        self.assertEqual(self.desktop.writes, [("POST", f"tasks/{parent['id']}/restore")])

    async def test_day_time_tracks_buckets_and_preserves_running_timer(self):
        task_id = self.desktop.add_task()["id"]
        self.desktop.current = task_id
        self.desktop.today = "2026-12-01"
        path = f"/tasks/{task_id}/time"
        day = "2026-11-30"
        async with self.mcp_session() as (session, rest):
            zero = await rest.get(path, params={"day": day})
            self.assertEqual(zero.json(), {"task_id": task_id, "day": day, "day_total_ms": 0, "task_total_ms": 0})
            command = {"task_id": task_id, "day": day, "duration_ms": 1800000, "request_id": "time-a"}
            for _ in range(2):
                added = await session.call_tool("log_time", command)
                self.assertFalse(added.is_error, added.content)
                assert added.structured_content is not None
                self.assertEqual(added.structured_content["day_total_ms"], 1800000)
            mismatch = await rest.post(path, json={"day": day, "duration_ms": 3, "request_id": "time-a"})
            self.assertEqual(mismatch.json()["error"]["code"], "REQUEST_ID_REUSED")
            second_day = await rest.put(path, json={"day": self.desktop.today, "duration_ms": 60000})
            self.assertEqual(second_day.json()["task_total_ms"], 1860000)
            cleared = await session.call_tool("set_day_time", {"task_id": task_id, "day": day, "duration_ms": 0})
            self.assertFalse(cleared.is_error, cleared.content)
            self.assertEqual(cleared.structured_content, {
                "task_id": task_id, "day": day, "day_total_ms": 0, "task_total_ms": 60000,
            })
            self.assertEqual((await rest.get("/status")).json()["current_task_id"], task_id)
        self.assertEqual(self.desktop.writes, [("POST", f"tasks/{task_id}/time"), ("PUT", f"tasks/{task_id}/time"), ("PUT", f"tasks/{task_id}/time")])

    async def test_set_task_time_spent_replaces_and_clears_one_date(self):
        day, other_day = "2026-11-30", "2026-11-28"
        task = self.desktop.add_task(notes="- [x] Review API")
        task.update(
            timeSpentOnDay={day: 300000, other_day: 900000}, timeSpent=1200000,
            timeEstimate=5400000, dueDay="2026-12-03", isDone=True,
        )
        task_id = task["id"]
        self.desktop.today = "2026-12-01"
        self.desktop.current = task_id
        async with self.mcp_session() as (session, rest):
            async def read_task():
                result = await session.call_tool("get_task", {"task_id": task_id})
                self.assertFalse(result.is_error, result.content)
                assert result.structured_content is not None
                return result.structured_content

            original = await read_task()
            self.assertEqual(original["time_spent_on_day"], {day: 300000, other_day: 900000})
            command = {"task_id": task_id, "date": day, "duration_ms": 1800000}
            for _ in range(2):
                saved = await session.call_tool("set_task_time_spent", command)
                self.assertFalse(saved.is_error, saved.content)
                self.assertEqual(saved.structured_content, {
                    "task_id": task_id, "day": day, "day_total_ms": 1800000, "task_total_ms": 2700000,
                })
                self.assertEqual(await read_task(), {
                    **original, "time_spent_on_day": {day: 1800000, other_day: 900000}, "time_spent_ms": 2700000,
                })
            for _ in range(2):
                cleared = await session.call_tool("set_task_time_spent", {**command, "duration_ms": 0})
                self.assertFalse(cleared.is_error, cleared.content)
                self.assertEqual(cleared.structured_content, {
                    "task_id": task_id, "day": day, "day_total_ms": 0, "task_total_ms": 900000,
                })
                self.assertEqual(await read_task(), {
                    **original, "time_spent_on_day": {other_day: 900000}, "time_spent_ms": 900000,
                })
            self.assertEqual((await rest.get("/status")).json()["current_task_id"], task_id)
        self.assertEqual(self.desktop.writes, [("PUT", f"tasks/{task_id}/time")] * 4)

    async def test_set_task_time_spent_reports_date_task_and_version_errors(self):
        archived = self.desktop.add_task()
        self.desktop.archived_tasks.add(archived["id"])
        parent = self.desktop.add_task()
        child = self.desktop.add_task(parent_id=parent["id"])
        self.desktop.today = "2026-11-30"
        valid = {"task_id": child["id"], "date": self.desktop.today, "duration_ms": 300000}
        async with self.mcp_session() as (session, _):
            for changes, code in (
                ({"date": "2026-12-01"}, "INVALID_TIME_DAY"),
                ({"task_id": "missing"}, "TASK_NOT_FOUND"),
                ({"task_id": archived["id"]}, "TASK_ARCHIVED"),
                ({"task_id": parent["id"]}, "LOG_TIME_ON_SUBTASK"),
            ):
                result = await session.call_tool("set_task_time_spent", {**valid, **changes})
                self.assertTrue(result.is_error)
                message = result.content[0]
                assert isinstance(message, TextContent)
                self.assertIn(code, message.text)
            for changes in ({"date": "2026-02-30"}, {"duration_ms": -1}, {"duration_ms": "300000"}):
                self.assertTrue((await session.call_tool("set_task_time_spent", {**valid, **changes})).is_error)
            self.assertEqual(self.desktop.writes, [])
            self.desktop.time_available = False
            unsupported = await session.call_tool("set_task_time_spent", valid)
            self.assertTrue(unsupported.is_error)
            message = unsupported.content[0]
            assert isinstance(message, TextContent)
            self.assertIn("DESKTOP_FEATURE_UNAVAILABLE", message.text)

    async def test_day_time_validates_limits_and_retries_unknown_additions_safely(self):
        parent = self.desktop.add_task()
        task = self.desktop.add_task(parent_id=parent["id"])
        self.desktop.today = "2026-12-01"
        day = "2026-12-01"
        task.update(timeSpentOnDay={day: 86_399_000}, timeSpent=86_399_000)
        path = f"/tasks/{task['id']}/time"
        command = {"day": day, "duration_ms": 1000, "request_id": "uncertain-time"}
        async with self.bridge() as (_, rest):
            for invalid in (
                {**command, "day": "2026-02-30"}, {**command, "day": "2026-12-02"},
                {**command, "duration_ms": "1000"}, {**command, "duration_ms": 1001},
                {**command, "duration_ms": 0}, {**command, "duration_ms": 86_400_001},
            ):
                self.assertEqual((await rest.post(path, json=invalid)).status_code, 422)
            blocked = await rest.post(f"/tasks/{parent['id']}/time", json=command)
            self.assertEqual(blocked.json()["error"]["code"], "LOG_TIME_ON_SUBTASK")
            self.assertEqual(self.desktop.writes, [])
            self.desktop.time_loses_response = True
            response = await rest.post(path, json=command)
            self.assertEqual(response.json()["error"]["code"], "TIME_LOG_OUTCOME_UNKNOWN")
        self.desktop.time_loses_response = False
        async with self.bridge() as (_, rest):
            replay = await rest.post(path, json=command)
            self.assertEqual(replay.json()["error"]["code"], "TIME_LOG_OUTCOME_UNKNOWN")
            observed = await rest.get(path, params={"day": day})
            self.assertEqual(observed.json()["day_total_ms"], 86_400_000)
            self.assertEqual(len(self.desktop.writes), 1)
            self.desktop.time_loses_response = True
            correction = await rest.put(path, json={"day": day, "duration_ms": 1800000})
            self.assertEqual(correction.json()["error"]["code"], "TIME_SET_OUTCOME_UNKNOWN")

    async def test_repeat_rule_creation_pause_resume_and_end_preserves_instances(self):
        self.enable("recurrence")
        task = self.desktop.add_task(project="WORK", notes="- [ ] Review SSO")
        repeat = {
            "task_id": task["id"], "request_id": "weekly-a",
            "schedule": {"quick_setting": "CUSTOM", "repeat_cycle": "WEEKLY", "repeat_every": 2,
                         "weekdays": ["thursday", "tuesday"], "start_date": "2026-12-03",
                         "repeat_until_day": "2027-01-28"},
        }
        async with self.mcp_session() as (session, rest):
            created = await session.call_tool("create_repeat_rule", repeat)
            self.assertFalse(created.is_error, created.content)
            assert created.structured_content is not None
            rule = created.structured_content
            self.assertEqual(rule["repeat_every"], 2)
            self.assertTrue(rule["thursday"] and rule["tuesday"])
            self.assertFalse(rule["wednesday"])
            rule_id = rule["id"]
            reversed_days = {**repeat, "schedule": {**repeat["schedule"], "weekdays": ["tuesday", "thursday"]}}
            replay = await rest.post("/repeat-rules", json=reversed_days)
            self.assertEqual(replay.json()["id"], rule_id)
            path = f"/repeat-rules/{rule_id}"
            bad = await rest.patch(path, json={"start_date": "2026-12-04"})
            self.assertEqual(bad.status_code, 422)
            paused = await rest.patch(path, json={"is_paused": True})
            self.assertTrue(paused.json()["is_paused"])
            listed = await rest.get("/repeat-rules", params={"project_id": "WORK"})
            self.assertEqual([item["id"] for item in listed.json()], [rule_id])
            self.assertTrue(listed.json()[0]["is_paused"])
            self.desktop.repeat_response_omits_pause_state = True
            unconfirmed = await rest.patch(path, json={"is_paused": False})
            self.assertEqual(unconfirmed.status_code, 502)
            self.assertTrue(unconfirmed.json()["error"]["outcome_unknown"])
            self.desktop.repeat_response_omits_pause_state = False
            resumed = await session.call_tool("update_repeat_rule", {
                "rule_id": rule_id, "changes": {"is_paused": False, "repeat_until_day": None},
            })
            self.assertFalse(resumed.is_error, resumed.content)
            assert resumed.structured_content is not None
            self.assertFalse(resumed.structured_content["is_paused"])
            self.assertIsNone(resumed.structured_content["repeat_until_day"])
            instance = self.desktop.add_task("Generated", notes="- [x] Review")
            instance["repeatCfgId"] = rule_id
            ended = await session.call_tool("end_repeat_rule", {"rule_id": rule_id})
            self.assertEqual(ended.structured_content, {"id": rule_id, "deleted": True})
            for saved in (task, instance):
                readback = await rest.get(f"/tasks/{saved['id']}")
                self.assertEqual(readback.json()["notes"], saved["notes"])
            self.assertEqual((await rest.get("/repeat-rules")).json(), [])
            self.assertEqual(self.desktop.writes.count(("POST", "task-repeat-cfgs")), 1)

    async def test_time_write_without_saved_bucket_is_unconfirmed(self):
        self.desktop.time_response_omits_buckets = True
        task_id = self.desktop.add_task()["id"]
        path = f"/tasks/{task_id}/time"
        day = "2026-12-01"
        command = {"day": day, "duration_ms": 1000, "request_id": "missing-bucket"}
        async with self.bridge() as (_, rest):
            for _ in range(2):
                added = await rest.post(path, json=command)
                self.assertEqual(added.json()["error"]["code"], "TIME_LOG_OUTCOME_UNKNOWN")
            for duration in (2000, 0):
                corrected = await rest.put(path, json={"day": day, "duration_ms": duration})
                self.assertEqual(corrected.json()["error"]["code"], "TIME_SET_OUTCOME_UNKNOWN")
            observed = await rest.get(path, params={"day": day})
            self.assertEqual(observed.json()["day_total_ms"], 0)
        route = f"tasks/{task_id}/time"
        self.assertEqual(self.desktop.writes, [("POST", route), ("PUT", route), ("PUT", route)])

    async def test_recurrence_version_and_unknown_create_are_distinct_from_missing_rule(self):
        self.enable("recurrence")
        task = self.desktop.add_task()
        command = {"task_id": task["id"], "request_id": "uncertain-repeat"}
        async with self.bridge() as (_, rest):
            self.desktop.recurrence_available = False
            for method, path, data in (
                ("GET", "/repeat-rules", None), ("POST", "/repeat-rules", command),
                ("PATCH", "/repeat-rules/rule-1", {"is_paused": True}), ("DELETE", "/repeat-rules/rule-1", None),
            ):
                unavailable = await rest.request(method, path, json=data)
                self.assertEqual(unavailable.json()["error"]["code"], "DESKTOP_FEATURE_UNAVAILABLE")
            self.desktop.recurrence_available = True
            missing = await rest.patch("/repeat-rules/missing", json={"is_paused": True})
            self.assertEqual(missing.json()["error"]["code"], "REPEAT_RULE_NOT_FOUND")
            self.desktop.repeat_create_loses_response = True
            unknown = await rest.post("/repeat-rules", json=command)
            self.assertEqual(unknown.json()["error"]["code"], "REPEAT_CREATE_OUTCOME_UNKNOWN")
        self.desktop.repeat_create_loses_response = False
        async with self.bridge() as (_, rest):
            retry = await rest.post("/repeat-rules", json=command)
            self.assertEqual(retry.json()["error"]["code"], "REPEAT_CREATE_OUTCOME_UNKNOWN")
            listed = await rest.get("/repeat-rules")
            self.assertEqual([rule["id"] for rule in listed.json()], [task["repeatCfgId"]])
            self.assertEqual(self.desktop.writes.count(("POST", "task-repeat-cfgs")), 2)

    async def test_planning_reads_tags_today_archive_and_paging(self):
        self.desktop.today = "2026-12-01"
        today = self.desktop.add_task("Plan review")
        today.update(tagIds=["FOCUS"], dueDay=self.desktop.today, timeEstimate=1800000)
        archived = self.desktop.add_task("Archived review", notes="Archived notes")
        archived["isDone"] = True
        self.desktop.archived_tasks.add(archived["id"])
        hidden = self.desktop.add_task("Hidden review", project="ARCHIVED_PROJECT")
        self.desktop.archived_projects.add("ARCHIVED_PROJECT")
        for _ in range(20):
            self.desktop.add_task("Another review")

        async with self.mcp_session() as (session, rest):
            tags = await session.call_tool("list_tags", {})
            self.assertFalse(tags.is_error, tags.content)
            self.assertEqual((await rest.get("/tags")).json(), [{"id": "FOCUS", "title": "Focus"}])
            status = await session.call_tool("get_status", {})
            assert status.structured_content is not None
            self.assertEqual(status.structured_content["today_str"], self.desktop.today)

            for filters in ({"tag_id": "FOCUS"}, {"today_only": True}):
                result = await session.call_tool("list_tasks", filters)
                self.assertFalse(result.is_error, result.content)
                assert result.structured_content is not None
                [saved] = result.structured_content["tasks"]
                self.assertEqual(saved["id"], today["id"])
                self.assertEqual(saved["estimate_ms"], 1800000)

            self.assertEqual((await rest.get("/tasks", params={"tag_id": "FOCUS", "today_only": True})).status_code, 422)
            page = (await rest.get("/tasks")).json()
            self.assertEqual(len(page["tasks"]), 20)
            self.assertEqual(page["next_offset"], 20)
            tail = (await rest.get("/tasks", params={"offset": 20})).json()
            self.assertEqual(len(tail["tasks"]), 1)
            self.assertIsNone(tail["tasks"][0]["planned_day"])
            self.assertIsNone(tail["next_offset"])

            archived_id = archived["id"]
            self.assertEqual((await rest.get(f"/tasks/{archived_id}")).status_code, 404)
            result = await session.call_tool("get_task", {"task_id": archived_id, "source": "archived"})
            self.assertFalse(result.is_error, result.content)
            assert result.structured_content is not None
            self.assertEqual(result.structured_content["notes"], "Archived notes")
            combined = await rest.get("/tasks", params={"query": "Archived", "source": "all", "include_done": True})
            self.assertEqual([task["id"] for task in combined.json()["tasks"]], [archived_id])
            self.assertEqual((await rest.get(f"/tasks/{hidden['id']}", params={"source": "archived"})).status_code, 404)
            self.assertEqual((await rest.get(f"/tasks/{hidden['id']}", params={"source": "all"})).json()["id"], hidden["id"])

    async def test_get_task_issue_link_is_opt_in_across_transports(self):
        self.settings = replace(self.settings, profile=Profile(name="read-only", enabled_capabilities=()))
        task_id = self.desktop.add_task(notes="Issue details")["id"]
        unlinked_id = self.desktop.add_task()["id"]
        link = "https://issues.example.test/browse/DEMO-1"
        self.desktop.issue_urls[task_id] = link
        self.desktop.tasks[task_id]["issueUrl"] = "https://issues.example.test/stale"
        path = f"/tasks/{task_id}"

        async with self.mcp_session() as (session, rest):
            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            tool = tools["get_task"]
            self.assertIs(tool.input_schema["properties"]["include_issue_url"]["default"], False)
            assert tool.output_schema is not None
            self.assertIn("issue_url", tool.output_schema["properties"])
            self.assertNotIn("issue_url", tool.output_schema["required"])

            basic = await session.call_tool("get_task", {"task_id": task_id})
            self.assertFalse(basic.is_error, basic.content)
            assert basic.structured_content is not None
            self.assertNotIn("issue_url", basic.structured_content)
            self.assertEqual((await rest.get(path, params={"include_issue_url": "false"})).json(), basic.structured_content)
            self.assertNotIn("issue_url", (await rest.get("/tasks")).json()["tasks"][0])
            self.assertEqual(self.desktop.issue_url_lookups, [])

            linked = await session.call_tool("get_task", {"task_id": task_id, "include_issue_url": True})
            self.assertFalse(linked.is_error, linked.content)
            self.assertEqual(linked.structured_content, {**basic.structured_content, "issue_url": link})
            self.assertEqual((await rest.get(path, params={"include_issue_url": "true"})).json(), linked.structured_content)

            unlinked = await session.call_tool("get_task", {"task_id": unlinked_id, "include_issue_url": True})
            self.assertFalse(unlinked.is_error, unlinked.content)
            assert unlinked.structured_content is not None
            self.assertEqual(unlinked.structured_content["id"], unlinked_id)
            self.assertNotIn("issue_url", unlinked.structured_content)
        self.assertEqual(self.desktop.issue_url_lookups, [task_id, task_id, unlinked_id])
        self.assertEqual(self.desktop.writes, [])

    async def test_get_task_issue_link_preserves_archive_scope(self):
        archived = self.desktop.add_task(notes="Saved in archive")["id"]
        self.desktop.archived_tasks.add(archived)
        hidden = self.desktop.add_task(project="ARCHIVED_PROJECT")["id"]
        self.desktop.archived_projects.add("ARCHIVED_PROJECT")
        link = "https://issues.example.test/browse/DEMO-2"
        self.desktop.issue_urls.update({hidden: link, archived: link})
        self.desktop.tasks[archived]["issueUrl"] = "https://issues.example.test/stale"
        options = {"include_issue_url": "true"}

        async with self.bridge() as (_, rest):
            missing = await rest.get("/tasks/missing", params=options)
            self.assertEqual(missing.json()["error"]["code"], "TASK_NOT_FOUND")
            self.assertEqual((await rest.get(f"/tasks/{hidden}", params=options)).status_code, 404)
            wrong_source = await rest.get(f"/tasks/{hidden}", params={**options, "source": "archived"})
            self.assertEqual(wrong_source.status_code, 404)
            self.assertEqual(self.desktop.issue_url_lookups, [])

            for source in ("archived", "all"):
                result = await rest.get(f"/tasks/{archived}", params={**options, "source": source})
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()["notes"], "Saved in archive")
                self.assertNotIn("issue_url", result.json())
            result = await rest.get(f"/tasks/{hidden}", params={**options, "source": "all"})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["issue_url"], link)
        self.assertEqual(self.desktop.issue_url_lookups, [hidden])
        self.assertEqual(self.desktop.writes, [])

    async def test_project_notes_are_read_only_and_scoped_across_transports(self):
        profile = Profile(name="notes-only", enabled_capabilities=("project_notes",))
        self.settings = replace(self.settings, profile=profile)
        content = "# Release checklist\n\n- [ ] Validate export"
        self.desktop.notes = {
            "note-1": {"id": "note-1", "projectId": "WORK", "content": content, "isPinnedToToday": True},
            "note-2": {"id": "note-2", "projectId": "WORK", "content": ""},
            "note-3": {"id": "note-3", "projectId": "OTHER", "content": "Other project's note"},
            "note-4": {"id": "note-4", "projectId": None, "content": "Today only", "isPinnedToToday": True},
        }
        expected = [
            {"id": "note-1", "project_id": "WORK", "content": content, "is_pinned_to_today": True},
            {"id": "note-2", "project_id": "WORK", "content": "", "is_pinned_to_today": False},
        ]
        async with self.mcp_session() as (session, rest):
            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            for name, argument in (("list_notes", "project_id"), ("get_note", "note_id")):
                tool = tools[name]
                self.assertEqual(tool.input_schema["required"], [argument])
                annotations = tool.annotations
                assert annotations is not None
                self.assertIs(annotations.read_only_hint, True)
            self.assertNotIn("create_task", tools)
            self.assertTrue((await session.call_tool("list_notes", {})).is_error)
            self.assertEqual((await rest.get("/notes")).status_code, 422)
            self.assertEqual((await rest.get("/notes/note-1", headers={"Authorization": ""})).status_code, 401)
            self.assertEqual(self.desktop.requests, [])

            listed = await session.call_tool("list_notes", {"project_id": "WORK"})
            self.assertFalse(listed.is_error, listed.content)
            self.assertEqual(listed.structured_content, {"result": expected})
            self.assertEqual((await rest.get("/notes", params={"project_id": "WORK"})).json(), expected)
            self.assertEqual((await rest.get("/notes", params={"project_id": "EMPTY"})).json(), [])

            selected = await session.call_tool("get_note", {"note_id": "note-1"})
            self.assertFalse(selected.is_error, selected.content)
            self.assertEqual(selected.structured_content, expected[0])
            self.assertEqual((await rest.get("/notes/note-1")).json(), expected[0])
            today_only = await session.call_tool("get_note", {"note_id": "note-4"})
            self.assertEqual(today_only.structured_content, {
                "id": "note-4", "project_id": None, "content": "Today only", "is_pinned_to_today": True,
            })
        self.assertEqual(self.desktop.writes, [])

    async def test_project_notes_errors_distinguish_capability_version_and_missing_note(self):
        async with self.mcp_session() as (session, rest):
            tools = {tool.name for tool in (await session.list_tools()).tools}
            self.assertTrue({"list_notes", "get_note"}.isdisjoint(tools))
            for path in ("/notes?project_id=WORK", "/notes/note-1"):
                denied = await rest.get(path)
                self.assertEqual(denied.status_code, 403)
                self.assertEqual(denied.json()["error"]["code"], "CAPABILITY_DISABLED")
            self.assertEqual(self.desktop.requests, [])

        self.enable("project_notes")
        async with self.mcp_session() as (session, rest):
            missing = await rest.get("/notes/missing")
            self.assertEqual(missing.status_code, 404)
            self.assertEqual(missing.json()["error"]["code"], "NOTE_NOT_FOUND")
            result = await session.call_tool("get_note", {"note_id": "missing"})
            self.assertTrue(result.is_error)
            message = result.content[0]
            assert isinstance(message, TextContent)
            self.assertIn("NOTE_NOT_FOUND", message.text)

            self.desktop.notes_available = False
            for path in ("/notes?project_id=WORK", "/notes/note-1"):
                unsupported = await rest.get(path)
                self.assertEqual(unsupported.status_code, 422)
                self.assertEqual(unsupported.json()["error"]["code"], "DESKTOP_FEATURE_UNAVAILABLE")
        self.assertEqual(self.desktop.writes, [])

    async def test_project_notes_reject_mismatched_desktop_responses(self):
        self.enable("project_notes")
        self.desktop.notes_ignore_project_filter = True
        self.desktop.notes["wrong-id"] = {"id": "note-1", "projectId": "OTHER", "content": "Wrong project"}
        async with self.bridge() as (_, rest):
            for path in ("/notes?project_id=WORK", "/notes/wrong-id"):
                response = await rest.get(path)
                self.assertEqual(response.status_code, 502)
                self.assertEqual(response.json()["error"]["code"], "DESKTOP_RESPONSE_INVALID")

    async def test_simple_counters_preserve_history_and_disabled_state_across_transports(self):
        self.enable("simple_counters")
        history = {"2026-11-30": 0, "2026-12-01": 1800000}
        self.desktop.counters = {
            "watch": {"id": "watch", "title": "Exercise", "type": "StopWatch", "isEnabled": False, "countOnDay": history},
            "habit": {"id": "habit", "title": "Water", "type": "ClickCounter", "isEnabled": True, "countOnDay": {}},
        }
        expected = [
            {"id": "watch", "title": "Exercise", "type": "StopWatch", "is_enabled": False, "count_on_day": history},
            {"id": "habit", "title": "Water", "type": "ClickCounter", "is_enabled": True, "count_on_day": {}},
        ]
        async with self.mcp_session() as (session, rest):
            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            for name in ("list_simple_counters", "get_simple_counter"):
                annotations = tools[name].annotations
                assert annotations is not None
                self.assertIs(annotations.read_only_hint, True)
            self.assertEqual(tools["get_simple_counter"].input_schema["required"], ["counter_id"])
            self.assertEqual((await rest.get("/simple-counters", headers={"Authorization": ""})).status_code, 401)
            self.assertEqual(self.desktop.requests, [])

            listed = await session.call_tool("list_simple_counters", {})
            self.assertFalse(listed.is_error, listed.content)
            self.assertEqual(listed.structured_content, {"result": expected})
            selected = await session.call_tool("get_simple_counter", {"counter_id": "watch"})
            self.assertFalse(selected.is_error, selected.content)
            self.assertEqual(selected.structured_content, expected[0])
            self.assertEqual((await rest.get("/simple-counters")).json(), expected)
            self.assertEqual((await rest.get("/simple-counters/watch")).json(), expected[0])
        self.assertEqual(self.desktop.writes, [])

    async def test_simple_counter_errors_distinguish_permission_version_and_missing_id(self):
        async with self.mcp_session() as (session, rest):
            tools = {tool.name for tool in (await session.list_tools()).tools}
            self.assertTrue({"list_simple_counters", "get_simple_counter"}.isdisjoint(tools))
            for path in ("/simple-counters", "/simple-counters/missing"):
                response = await rest.get(path)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json()["error"]["code"], "CAPABILITY_DISABLED")
            self.assertEqual(self.desktop.requests, [])

        self.enable("simple_counters")
        async with self.bridge() as (_, rest):
            missing = await rest.get("/simple-counters/missing")
            self.assertEqual(missing.status_code, 404)
            self.assertEqual(missing.json()["error"]["code"], "SIMPLE_COUNTER_NOT_FOUND")
            self.desktop.counters["wrong-id"] = {
                "id": "habit", "title": "Water", "type": "ClickCounter", "isEnabled": True, "countOnDay": {},
            }
            mismatch = await rest.get("/simple-counters/wrong-id")
            self.assertEqual(mismatch.status_code, 502)
            self.assertEqual(mismatch.json()["error"]["code"], "DESKTOP_RESPONSE_INVALID")
            self.desktop.counters_available = False
            for path in ("/simple-counters", "/simple-counters/missing"):
                unsupported = await rest.get(path)
                self.assertEqual(unsupported.status_code, 422)
                self.assertEqual(unsupported.json()["error"]["code"], "DESKTOP_FEATURE_UNAVAILABLE")
        self.assertEqual(self.desktop.writes, [])

    async def test_planning_updates_clear_and_preserve_fields_across_transports(self):
        profile = Profile(name="planning-only", enabled_capabilities=("planning_write",))
        self.settings = replace(self.settings, profile=profile)
        task = self.desktop.add_task(notes="Prior notes")
        task.update(dueWithTime=1796140800000, deadlineDay="2026-12-10", tagIds=["FOCUS"])
        path = f"/tasks/{task['id']}"
        async with self.mcp_session() as (session, rest):
            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            fields = tools["update_task"].input_schema["properties"]
            self.assertIn("clear_fields", fields)
            self.assertNotIn("title", fields)
            self.assertNotIn("create_task", tools)
            prompt = await session.get_prompt("task_workflow")
            guidance = prompt.messages[0].content
            assert isinstance(guidance, TextContent)
            self.assertNotIn("create_task", guidance.text)
            self.assertIn("update_task", guidance.text)
            for changes in (
                {"planned_day": "2026-02-30"}, {"planned_at_ms": "1796140800000"},
                {"planned_day": "2026-12-02", "planned_at_ms": 1796140800000}, {"tag_ids": None},
                {"deadline_day": "2026-12-02", "deadline_at_ms": 1796140800000},
            ):
                self.assertEqual((await rest.patch(path, json=changes)).status_code, 422)
            self.assertEqual(self.desktop.writes, [])
            result = await session.call_tool("update_task", {
                "task_id": task["id"], "planned_day": "2026-12-02", "estimate_ms": 1800000, "project_id": "WORK",
            })
            self.assertFalse(result.is_error, result.content)
            assert result.structured_content is not None
            self.assertEqual(result.structured_content["planned_day"], "2026-12-02")
            self.assertIsNone(result.structured_content["planned_at_ms"])
            self.assertEqual(result.structured_content["deadline_day"], "2026-12-10")
            self.assertEqual(result.structured_content["tag_ids"], ["FOCUS"])
            self.assertEqual(result.structured_content["estimate_ms"], 1800000)
            self.assertEqual(result.structured_content["project_id"], "WORK")
            cleared = await session.call_tool("update_task", {
                "task_id": task["id"], "clear_fields": ["planned_day"], "tag_ids": [], "estimate_ms": 0,
            })
            self.assertFalse(cleared.is_error, cleared.content)
            assert cleared.structured_content is not None
            self.assertIsNone(cleared.structured_content["planned_day"])
            self.assertEqual(cleared.structured_content["tag_ids"], [])
            self.assertEqual(cleared.structured_content["estimate_ms"], 0)
            response = await rest.patch(path, json={"deadline_day": None})
            self.assertEqual(response.status_code, 200)
            self.assertIsNone(response.json()["deadline_day"])
            self.assertEqual(response.json()["notes"], "Prior notes")
            self.desktop.today = "2026-12-03"
            result = await rest.patch(path, json={"planned_at_ms": 1796140800000, "deadline_day": self.desktop.today})
            self.assertEqual(result.json()["planned_day"], self.desktop.today)
            self.assertIsNone(result.json()["planned_at_ms"])
            self.assertEqual(len(self.desktop.writes), 4)

    async def test_recurring_project_move_requires_intent_and_children_reject_org_edits(self):
        self.settings = replace(self.settings, profile=Profile(name="planning"))
        parent = self.desktop.add_task()
        parent["repeatCfgId"] = "series-123"
        child = self.desktop.add_task(parent_id=parent["id"])
        async with self.bridge() as (_, rest):
            for changes in ({"project_id": "WORK"}, {"tag_ids": ["FOCUS"]}):
                denied = await rest.patch(f"/tasks/{child['id']}", json=changes)
                self.assertEqual(denied.status_code, 422)
            path = f"/tasks/{parent['id']}"
            result = await rest.patch(path, json={"project_id": "WORK"})
            self.assertEqual(result.status_code, 409)
            self.assertEqual(result.json()["error"]["code"], "SERIES_MOVE_REQUIRED")
            self.assertEqual(self.desktop.writes, [])
            result = await rest.patch(path, json={"project_id": "WORK", "allow_series_move": True})
            self.assertEqual(result.json()["project_id"], "WORK")
            self.assertEqual(result.json()["repeat_config_id"], "series-123")

    async def test_create_task_with_planning_saves_fields_and_replays_after_restart(self):
        self.enable("planning_write")
        task = self.desktop.add_task()
        self.desktop.current = task["id"]
        self.desktop.today = "2026-12-01"
        command = {
            "title": "بررسی API", "notes": "- [ ] بررسی پاسخ API", "project_id": "WORK",
            "planned_day": "2026-11-30", "deadline_day": self.desktop.today, "estimate_ms": 1800000,
            "tag_ids": ["FOCUS"], "request_id": "create-with-planning",
        }
        async with self.mcp_session() as (session, rest):
            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            self.assertIn("estimate_ms", tools["create_task"].input_schema["properties"])
            created = await session.call_tool("create_task", command)
            self.assertFalse(created.is_error, created.content)
            saved = created.structured_content
            assert saved is not None
            task_id = saved["id"]
            self.assertEqual(saved, (await rest.get(f"/tasks/{task_id}")).json())
            for name in ("title", "notes", "project_id", "deadline_day", "estimate_ms", "tag_ids"):
                self.assertEqual(saved[name], command[name])
            self.assertEqual(saved["planned_day"], self.desktop.today)
            self.assertEqual(self.desktop.current, task["id"])

        async with self.bridge() as (_, rest):
            replay = await rest.post("/tasks", json=command)
            self.assertEqual(replay.json(), saved)
            for changes in ({"estimate_ms": 0}, {"estimate_ms": None}):
                rejected = await rest.post("/tasks", json={**command, **changes})
                self.assertEqual(rejected.json()["error"]["code"], "REQUEST_ID_REUSED")
            self.assertEqual(self.desktop.writes, [("POST", "tasks")])
            child = await rest.post("/tasks", json={
                "title": "زیرکار", "notes": "- [ ] بررسی", "parent_task_id": task_id,
                "planned_at_ms": 1796320800000, "deadline_at_ms": 1796407200000, "estimate_ms": 0,
                "request_id": "planned-child",
            })
            self.assertEqual(child.status_code, 200, child.text)
            self.assertEqual(child.json()["planned_at_ms"], 1796320800000)
            self.assertEqual(child.json()["deadline_at_ms"], 1796407200000)
            self.assertEqual(child.json()["estimate_ms"], 0)
            self.assertEqual(child.json()["project_id"], "WORK")
            self.assertEqual(child.json()["parent_id"], task_id)

    async def test_create_task_planning_validates_before_write_and_preserves_conflict_id(self):
        parent = self.desktop.add_task(project="WORK")
        command = {"title": "Review", "notes": "- [ ] Review", "request_id": "planned"}
        async with self.bridge() as (_, rest):
            blocked = await rest.post("/tasks", json={**command, "estimate_ms": 0})
            self.assertEqual(blocked.json()["error"]["code"], "CAPABILITY_DISABLED")
            self.assertEqual(self.desktop.writes, [])

        self.enable("planning_write")
        async with self.bridge() as (_, rest):
            for planning in (
                {"planned_day": "2026-12-01", "planned_at_ms": 1796320800000},
                {"deadline_day": "2026-12-01", "deadline_at_ms": 1796407200000},
                {"parent_task_id": parent["id"], "tag_ids": []},
            ):
                self.assertEqual((await rest.post("/tasks", json={**command, **planning})).status_code, 422)
            self.assertEqual(self.desktop.writes, [])
            self.desktop.create_ignores_planning = True
            result = await rest.post("/tasks", json={**command, "estimate_ms": 1000})
            error = result.json()["error"]
            self.assertEqual(error["code"], "CREATED_TASK_DIFFERS")
            self.assertIn(error["task_id"], self.desktop.tasks)
            self.desktop.create_loses_response = True
            uncertain = {**command, "estimate_ms": 1000, "request_id": "planned-timeout"}
            for _ in range(2):
                result = await rest.post("/tasks", json=uncertain)
                self.assertEqual(result.json()["error"]["code"], "CREATE_OUTCOME_UNKNOWN")
            self.assertEqual(self.desktop.writes, [("POST", "tasks")] * 2)

    async def test_focus_state_preserves_native_timer_states_and_reports_api_errors(self):
        self.settings = replace(self.settings, profile=Profile(name="read-only", enabled_capabilities=()))
        async with self.mcp_session() as (session, rest):
            idle = await session.call_tool("get_focus_state", {})
            self.assertEqual(idle.structured_content, {
                "mode": "Flowtime", "cycle": 1, "is_session_done": False, "timer": None,
            })
            self.assertEqual(self.desktop.requests, [("GET", "focus")])
            self.desktop.focus = {"mode": "Pomodoro", "cycle": 2, "isSessionDone": True, "timer": None}
            completed_work = await session.call_tool("get_focus_state", {})
            assert completed_work.structured_content is not None
            self.assertTrue(completed_work.structured_content["is_session_done"])
            self.assertIsNone(completed_work.structured_content["timer"])

            timer = {
                "purpose": "break", "status": "paused", "isOvertime": False, "isLongBreak": True,
                "elapsedMs": 180000, "remainingMs": 120000, "durationMs": 300000,
            }
            self.desktop.focus["timer"] = timer
            response = await rest.get("/focus")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["timer"], {
                "purpose": "break", "status": "paused", "is_overtime": False, "is_long_break": True,
                "elapsed_ms": 180000, "remaining_ms": 120000, "duration_ms": 300000,
            })
            timer.update(status="done", remainingMs=0, elapsedMs=300000)
            completed_break = await session.call_tool("get_focus_state", {})
            assert completed_break.structured_content is not None
            self.assertEqual(completed_break.structured_content["timer"]["status"], "done")

            self.desktop.focus["mode"] = "Flowtime"
            timer.update(purpose="work", status="running", elapsedMs=1000, durationMs=0)
            flowtime = await session.call_tool("get_focus_state", {})
            assert flowtime.structured_content is not None
            self.assertEqual(flowtime.structured_content["timer"]["remaining_ms"], 0)
            self.assertEqual(flowtime.structured_content["timer"]["status"], "running")
            self.assertEqual((await rest.get("/focus", headers={"Authorization": ""})).status_code, 401)
            self.desktop.focus = {}
            self.assertEqual((await rest.get("/focus")).json()["error"]["code"], "DESKTOP_RESPONSE_INVALID")
            self.desktop.focus = None
            self.assertEqual((await rest.get("/focus")).json()["error"]["code"], "DESKTOP_FEATURE_UNAVAILABLE")
            self.assertEqual(self.desktop.writes, [])

    async def test_read_only_profile_at_both_entry_points(self):
        self.settings = replace(self.settings, profile=Profile(name="read-only", enabled_capabilities=()))
        task_id = self.desktop.add_task()["id"]
        async with self.mcp_session() as (session, rest):
            self.assertEqual({tool.name for tool in (await session.list_tools()).tools}, {
                "list_tags", "list_projects", "list_tasks", "get_task", "get_status", "get_focus_state",
            })
            self.assertTrue((await session.call_tool("start_timer", {"task_id": task_id})).is_error)
            for method, path, data in (
                ("POST", "/tasks", {"title": "Denied", "request_id": "denied"}),
                ("PATCH", f"/tasks/{task_id}", {"title": "Denied"}),
                ("PATCH", f"/tasks/{task_id}", {"planned_day": "2026-12-02"}),
                ("PUT", f"/tasks/{task_id}/done", {"is_done": True}),
                ("POST", "/work/start", {"task_id": task_id}),
                ("POST", f"/tasks/{task_id}/archive", None),
                ("POST", f"/tasks/{task_id}/restore", None),
                ("POST", f"/tasks/{task_id}/time", {"day": "2026-12-01", "duration_ms": 1000, "request_id": "denied"}),
                ("PUT", f"/tasks/{task_id}/time", {"day": "2026-12-01", "duration_ms": 0}),
                ("GET", f"/tasks/{task_id}/time?day=2026-12-01", None),
                ("GET", "/repeat-rules", None),
                ("POST", "/repeat-rules", {"task_id": task_id, "request_id": "denied"}),
                ("PATCH", "/repeat-rules/rule-1", {"is_paused": True}),
                ("DELETE", "/repeat-rules/rule-1", None),
            ):
                result = await rest.request(method, path, json=data)
                self.assertEqual(result.status_code, 403, result.text)
                self.assertEqual(result.json()["error"]["code"], "CAPABILITY_DISABLED")
            self.assertEqual(self.desktop.writes, [])

    async def test_inbox_capture_exposes_only_creation_and_retries_without_reading(self):
        profile = Profile(name="inbox-capture", default_project_id="WORK", enabled_capabilities=("capture_inbox",))
        self.settings = replace(self.settings, profile=profile)
        existing = self.desktop.add_task(notes="Existing private notes")["id"]
        self.desktop.current = existing
        command = {"title": "Capture a #literal title", "notes": "New notes", "request_id": "capture-one"}
        async with self.mcp_session() as (session, rest):
            tools = (await session.list_tools()).tools
            self.assertEqual([tool.name for tool in tools], ["create_task"])
            self.assertEqual((await session.list_prompts()).prompts, [])
            self.assertEqual(set((await rest.get("/openapi.json")).json()["paths"]), {"/health", "/tasks"})
            for method, path in (
                ("GET", "/status"), ("GET", "/projects"), ("GET", "/tags"), ("GET", "/focus"),
                ("GET", "/tasks"), ("GET", f"/tasks/{existing}"), ("GET", "/notes?project_id=WORK"),
                ("GET", "/simple-counters"), ("GET", "/repeat-rules"), ("PATCH", f"/tasks/{existing}"),
                ("POST", f"/tasks/{existing}/archive"), ("DELETE", f"/tasks/{existing}"),
            ):
                response = await rest.request(method, path)
                self.assertIn(response.status_code, (404, 405), response.text)
            self.assertEqual((await rest.post("/tasks", json=command, headers={"Authorization": ""})).status_code, 401)
            bad = {**command, "project_id": "WORK"}
            self.assertEqual((await rest.post("/tasks", json=bad)).status_code, 422)
            self.assertTrue((await session.call_tool("create_task", {"command": bad})).is_error)
            self.assertTrue((await session.call_tool("get_task", {"task_id": existing})).is_error)
            self.assertEqual(self.desktop.requests, [])

            saved = await session.call_tool("create_task", {"command": command})
            self.assertFalse(saved.is_error, saved.content)
            self.assertEqual(saved.structured_content, {"created": True})
            captured = self.desktop.tasks["task-2"]
            self.assertEqual(captured["projectId"], "INBOX_PROJECT")
            self.assertEqual(captured["title"], command["title"])
            self.assertEqual(captured["notes"], command["notes"])
            self.assertEqual(self.desktop.current, existing)

        async with self.bridge() as (_, rest):
            self.assertEqual((await rest.post("/tasks", json=command)).json(), {"created": True})
            conflict = await rest.post("/tasks", json={**command, "title": "Different title"})
            self.assertEqual(conflict.json()["error"]["code"], "REQUEST_ID_REUSED")
        self.settings = replace(self.settings, profile=Profile(name="default"))
        async with self.bridge() as (_, rest):
            conflict = await rest.post("/tasks", json=command)
            self.assertEqual(conflict.json()["error"]["code"], "REQUEST_ID_REUSED")
        self.assertEqual(self.desktop.requests, [("POST", "tasks")])

    async def test_inbox_capture_holds_uncertain_or_mismatched_creations(self):
        profile = Profile(name="inbox-capture", enabled_capabilities=("capture_inbox",))
        self.settings = replace(self.settings, profile=profile)
        for request_id in ("capture-timeout", "capture-mismatch"):
            command = {"title": "Capture test", "request_id": request_id}
            self.desktop.create_loses_response = request_id == "capture-timeout"
            self.desktop.create_response_project = "WORK" if request_id == "capture-mismatch" else None
            for _ in range(2):
                async with self.bridge() as (_, rest):
                    response = await rest.post("/tasks", json=command)
                    self.assertEqual(response.status_code, 409)
                    error = response.json()["error"]
                    self.assertEqual(error["code"], "CAPTURE_OUTCOME_UNKNOWN")
                    self.assertTrue(error["outcome_unknown"])
                    self.assertNotIn("task_id", error)
        self.assertEqual(self.desktop.requests, [("POST", "tasks")] * 2)

    async def test_migrated_requests_and_new_replays_keep_the_original_destination(self):
        old = self.desktop.add_task("Old", notes="- [ ] Keep")
        fields = ["create_task", "Old", "INBOX_PROJECT", "- [ ] Keep"]
        with closing(sqlite3.connect(self.settings.journal_path)) as db, db:
            db.execute(
                "CREATE TABLE creations (request_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, "
                "task_id TEXT, started INTEGER NOT NULL DEFAULT 0)"
            )
            db.execute(
                "INSERT INTO creations (request_id, fingerprint, task_id) VALUES (?, ?, ?)",
                ("legacy", sha256(json.dumps(fields).encode()).hexdigest(), old["id"]),
            )

        self.settings = replace(self.settings, profile=Profile(name="markdown", default_project_id="WORK"))
        original = {"title": "New", "request_id": "new"}
        async with self.bridge() as (_, rest):
            replay = await rest.post("/tasks", json={"title": "Old", "notes": "- [ ] Keep", "request_id": "legacy"})
            self.assertEqual(replay.json()["id"], old["id"])
            created = (await rest.post("/tasks", json=original)).json()
            self.assertEqual(created["project_id"], "WORK")
            path = f"/tasks/{created['id']}"
            updated = await rest.patch(path, json={"notes": "Markdown notes"})
            self.assertEqual(updated.json()["notes"], "Markdown notes")
            self.assertEqual((await rest.patch(path, json={"notes": ""})).json()["notes"], "")

        current = persian_checklist().model_copy(update={"default_project_id": "MISSING"})
        self.settings = replace(self.settings, profile=current)
        async with self.bridge() as (_, rest):
            replay = await rest.post("/tasks", json=original)
            self.assertEqual(replay.json()["id"], created["id"])
            self.assertEqual(replay.json()["project_id"], "WORK")
            missing = await rest.post("/tasks", json={**original, "request_id": "newer", "notes": "- [ ] Review"})
            self.assertEqual(missing.json()["error"]["code"], "PROFILE_PROJECT_UNAVAILABLE")
        self.assertEqual(len(self.desktop.tasks), 2)

    async def test_mcp_starts_and_finishes_same_task_rest_can_read(self):
        async with self.mcp_session() as (session, rest):
            tools = await session.list_tools()
            self.assertEqual(len(tools.tools), 18)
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
                "current_task_id": task["id"], "tracking_on_other_device": None, "today_str": None,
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
                self.assertEqual(stop.structured_content, {
                    "current_task_id": None, "tracking_on_other_device": None, "today_str": None,
                })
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
                "today_str": None,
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

    async def test_pending_start_checks_original_project_across_profile_changes(self):
        self.settings = replace(self.settings, profile=Profile(name="work", default_project_id="WORK"))
        self.desktop.reject_start = True
        request = {"title": "New", "request_id": "pending-start"}
        async with self.bridge() as (_, client):
            failed = await client.post("/work/start", json=request)
            self.assertEqual(failed.json()["error"]["code"], "DESKTOP_NOT_READY")
        task_id = failed.json()["error"]["task_id"]

        self.settings = replace(self.settings, profile=persian_checklist())
        self.desktop.reject_start = False
        async with self.bridge() as (_, client):
            self.desktop.tasks[task_id]["projectId"] = "INBOX_PROJECT"
            moved = await client.post("/work/start", json=request)
            self.assertEqual(moved.json()["error"]["code"], "CREATED_TASK_DIFFERS")
            self.assertIsNone(self.desktop.current)

            self.desktop.tasks[task_id]["projectId"] = "WORK"
            replay = await client.post("/work/start", json=request)
            self.assertTrue(replay.json()["tracking"])
            self.assertEqual(replay.json()["task"]["project_id"], "WORK")
        self.assertEqual(self.desktop.writes.count(("POST", "tasks")), 1)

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
