import json
import os
import sqlite3
import sys
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

from mcp.client import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.types import TextContent

from sp_bridge import cli
from sp_bridge.desktop import BridgeError
from sp_bridge.profiles import persian_checklist


class CliTest(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.config_dir = Path(temporary.name) / "settings dir"
        self.settings_path = self.config_dir / "settings.json"
        variables = patch.dict(os.environ, {"SP_BRIDGE_CONFIG_DIR": str(self.config_dir)}, clear=True)
        self.addCleanup(variables.stop)
        variables.start()

    def run_cli(self, *args, interactive=False):
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr), patch.object(sys.stdin, "isatty", return_value=interactive):
            result = cli.main(list(args))
        return result, stdout.getvalue(), stderr.getvalue()

    def test_first_run_prompts_and_reuses_saved_credentials(self):
        with (
            patch.object(cli, "getpass", return_value="fake-desktop-token") as hidden_prompt,
            patch("builtins.input", return_value=""),
            patch.object(cli, "check_connection", new_callable=AsyncMock) as check,
            patch.object(cli.uvicorn, "run") as server,
        ):
            status, output, _ = self.run_cli(interactive=True)
            self.assertEqual(status, 0)
            self.assertIn("Starting HTTP MCP at http://127.0.0.1:8765/mcp", output)
            self.assertNotIn("fake-desktop-token", output)
            hidden_prompt.assert_called_once()
            server.assert_called_once()
            saved = json.loads(self.settings_path.read_text())
            self.assertEqual(saved["desktop_token"], "fake-desktop-token")
            self.assertGreaterEqual(len(saved["bridge_token"]), 24)

            status, _, _ = self.run_cli("check")
            self.assertEqual(status, 0)
            settings_call = check.await_args
            assert settings_call is not None
            self.assertEqual(settings_call.args[0].desktop_token, saved["desktop_token"])
            self.assertEqual(settings_call.args[0].journal_path, self.config_dir / "creations.sqlite3")
            hidden_prompt.assert_called_once()

    def test_environment_overrides_saved_auth_without_rewriting_it_on_check(self):
        cli.write_json(self.settings_path, {
            "desktop_token": "old-token", "bridge_token": "fake-bridge-token-0123456789",
        })
        original = self.settings_path.read_bytes()
        os.environ["SP_API_TOKEN"] = "new-token"
        with patch.object(cli, "check_connection", new_callable=AsyncMock) as check:
            self.assertEqual(self.run_cli("check")[0], 0)
        settings_call = check.await_args
        assert settings_call is not None
        self.assertEqual(settings_call.args[0].desktop_token, "new-token")
        self.assertEqual(self.settings_path.read_bytes(), original)

    def test_rejected_credentials_are_not_saved(self):
        failure = BridgeError(502, "DESKTOP_AUTH_FAILED", "Check SP_API_TOKEN.")
        with (
            patch.object(cli, "getpass", return_value="bad-token"),
            patch.object(cli, "check_connection", side_effect=failure),
        ):
            result, _, stderr = self.run_cli("setup", interactive=True)
        self.assertEqual(result, 1)
        self.assertIn("setup", stderr)
        self.assertFalse(self.settings_path.exists())

    def test_setup_merges_json_and_leaves_existing_entry_conflicts_alone(self):
        path = self.config_dir.parent / "mcp.json"
        cli.write_json(path, {"mcpServers": {"other": {"command": "other"}}, "hostOption": True})
        os.environ["SP_API_TOKEN"] = "fake-desktop-token"
        with patch.object(cli, "check_connection", new_callable=AsyncMock):
            self.assertEqual(self.run_cli("setup", "--mcp-json", str(path))[0], 0)
            self.assertEqual(self.run_cli("setup", "--mcp-json", str(path))[0], 0)
        result = json.loads(path.read_text())
        self.assertEqual(result["mcpServers"]["other"], {"command": "other"})
        self.assertTrue(result["hostOption"])
        self.assertEqual(result["mcpServers"][cli.SERVER_NAME]["args"][-2:], ["stdio", "--task-only"])
        self.assertEqual(result["mcpServers"][cli.SERVER_NAME]["env"], {"SP_BRIDGE_CONFIG_DIR": str(self.config_dir)})
        self.assertNotIn("fake-desktop-token", path.read_text())
        self.assertNotIn(json.loads(self.settings_path.read_text())["bridge_token"], path.read_text())

        result["mcpServers"][cli.SERVER_NAME] = {"url": "http://127.0.0.1:9999/mcp"}
        cli.write_json(path, result)
        with patch.object(cli, "check_connection", new_callable=AsyncMock):
            self.assertEqual(self.run_cli("setup", "--mcp-json", str(path))[0], 1)
        self.assertEqual(json.loads(path.read_text()), result)

    def test_stdio_requires_setup_on_stderr_when_credentials_are_absent(self):
        with patch.object(cli, "getpass", new_callable=Mock) as prompt:
            status, stdout, stderr = self.run_cli("stdio", interactive=True)
        self.assertEqual(status, 1)
        self.assertEqual(stdout, "")
        self.assertIn("super-productivity-mcp setup", stderr)
        prompt.assert_not_called()

    def test_new_install_gets_neutral_default_and_selection_survives_bootstrap(self):
        self.assertIn("default (default)", self.run_cli("profile", "list")[1])
        self.assertEqual(json.loads(self.run_cli("profile", "show")[1])["notes_format"], "markdown")
        cli.write_json(self.settings_path, {"desktop_token": "fake-desktop-token"})
        self.assertIn("default (default)", self.run_cli("profile", "list")[1])
        self.assertEqual(self.run_cli("profile", "use", "persian-checklist")[0], 0)
        self.assertIn("persian-checklist (default)", self.run_cli("profile", "list")[1])

    def test_legacy_selection_and_cli_override_for_stdio_and_http(self):
        self.config_dir.mkdir()
        (self.config_dir / "creations.sqlite3").touch()
        os.environ["SP_API_TOKEN"] = "fake-desktop-token"
        with (
            patch.object(cli, "serve_stdio", new_callable=AsyncMock) as stdio,
            patch.object(cli, "check_connection", new_callable=AsyncMock),
            patch.object(cli, "create_app") as app,
            patch.object(cli.uvicorn, "run"),
        ):
            self.assertEqual(self.run_cli("stdio", "--task-only")[0], 0)
            call = stdio.await_args
            assert call is not None
            self.assertEqual(call.args[0].profile.name, "persian-checklist")
            self.assertEqual(self.run_cli("serve", "--profile", "default")[0], 0)
            call = app.call_args
            assert call is not None
            self.assertEqual(call.args[0].profile.name, "default")
            status, _, error = self.run_cli("stdio", "--profile", "missing")
            self.assertEqual(status, 1)
            self.assertIn("Unknown profile", error)
        self.assertIn("persian-checklist (default)", self.run_cli("profile", "list")[1])

    def test_portable_profile_export_and_import_round_trip(self):
        cli.write_json(self.settings_path, {"desktop_token": "fake-desktop-token"})
        path = self.config_dir.parent / "preset.json"
        self.assertEqual(self.run_cli(
            "profile", "edit", "persian-checklist", "--default-project-id", "WORK", "--enable", "planning_write",
            "--enable", "project_notes",
        )[0], 0)
        self.assertEqual(self.run_cli("profile", "export", "persian-checklist", str(path))[0], 0)
        exported = path.read_text(encoding="utf-8")
        self.assertNotIn("fake-desktop-token", exported)
        data = json.loads(exported)
        self.assertIsNone(data["default_project_id"])
        self.assertIn("planning_write", data["enabled_capabilities"])
        self.assertIn("project_notes", data["enabled_capabilities"])
        self.assertEqual(self.run_cli("profile", "import", str(path))[0], 1)
        data["name"] = "my-preset"
        cli.write_json(path, data)
        self.assertEqual(self.run_cli("profile", "import", str(path))[0], 0)
        self.assertEqual(self.run_cli("profile", "use", "my-preset")[0], 0)
        shown = self.run_cli("profile", "show")[1]
        self.assertTrue(shown.isascii())
        self.assertEqual(json.loads(shown), data)
        self.assertEqual(self.run_cli(
            "profile", "export", "persian-checklist", str(path), "--include-project-id",
        )[0], 0)
        self.assertEqual(cli.read_json(path)["default_project_id"], "WORK")
        self.assertEqual(self.run_cli("profile", "export", "persian-checklist", str(self.settings_path))[0], 1)

    def test_original_persian_profile_upgrades_once_and_allows_opt_out(self):
        self.config_dir.mkdir()
        old = persian_checklist().model_copy(update={"enabled_capabilities": ("tasks_write", "timers")})
        with closing(sqlite3.connect(self.config_dir / "profiles.sqlite3")) as db, db:
            db.execute("CREATE TABLE profiles (name TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("INSERT INTO profiles VALUES (?, ?)", (old.name, old.model_dump_json()))
        self.assertEqual(self.run_cli("profile", "use", old.name)[0], 0)
        self.assertEqual(json.loads(self.run_cli("profile", "show")[1]), persian_checklist().model_dump(mode="json"))
        self.assertEqual(self.run_cli("profile", "edit", old.name, "--disable", "manual_time")[0], 0)
        self.assertEqual(json.loads(self.run_cli("profile", "show")[1]), old.model_dump(mode="json"))

    def test_inbox_capture_profile_rejects_combined_permissions(self):
        status, output, _ = self.run_cli("profile", "show", "inbox-capture")
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output)["enabled_capabilities"], ["capture_inbox"])
        status, _, error = self.run_cli("profile", "edit", "inbox-capture", "--enable", "project_notes")
        self.assertEqual(status, 1)
        self.assertIn("Use capture_inbox on its own", error)
        self.assertIn("default (default)", self.run_cli("profile", "list")[1])


class InstalledStdioTest(IsolatedAsyncioTestCase):
    async def test_mcp_inbox_capture_discovers_only_create_task(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir = root / "config"
            cli.write_json(config_dir / "settings.json", {"desktop_token": "fake-desktop-token"})
            executable = "super-productivity-mcp.exe" if os.name == "nt" else "super-productivity-mcp"
            params = StdioServerParameters(
                command=str(Path(sys.executable).with_name(executable)),
                args=["stdio", "--task-only", "--profile", "inbox-capture"], cwd=str(root),
                env={"SP_BRIDGE_CONFIG_DIR": str(config_dir), "SP_API_TOKEN": "", "SP_BRIDGE_TOKEN": ""},
            )
            async with (
                stdio_client(params) as (read, write),
                ClientSession(read, write, read_timeout_seconds=8) as session,
            ):
                await session.initialize()
                tools = (await session.list_tools()).tools
                self.assertEqual([tool.name for tool in tools], ["create_task"])
                schema = tools[0].output_schema
                assert schema is not None
                self.assertEqual(set(schema["properties"]), {"created"})

    async def test_mcp_client_launches_from_outside_project(self):
        with TemporaryDirectory() as directory:
            directory = Path(directory)
            config_dir = directory / "isolated config"
            cli.write_json(config_dir / "settings.json", {"desktop_token": "fake-desktop-token"})
            executable = "super-productivity-mcp.exe" if os.name == "nt" else "super-productivity-mcp"
            params = StdioServerParameters(
                command=str(Path(sys.executable).with_name(executable)),
                args=["stdio", "--task-only", "--profile", "persian-checklist"],
                cwd=str(directory),
                env={"SP_BRIDGE_CONFIG_DIR": str(config_dir), "SP_API_TOKEN": "", "SP_BRIDGE_TOKEN": ""},
            )
            async with (
                stdio_client(params) as (read, write),
                ClientSession(read, write, read_timeout_seconds=8) as session,
            ):
                initialized = await session.initialize()
                instructions = initialized.instructions
                assert instructions is not None
                self.assertIn("Write task titles and notes in Persian", instructions)
                self.assertIn("Keep technical terms and acronyms", instructions)
                tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                self.assertEqual(set(tools), {
                    "get_status", "list_tasks", "list_projects", "get_task", "create_task", "update_task", "set_task_done",
                    "start_timer", "stop_timer", "list_tags", "get_focus_state",
                    "set_task_time_spent", "get_day_time", "log_time", "set_day_time",
                })
                time_tool = tools["set_task_time_spent"]
                self.assertEqual(set(time_tool.input_schema["required"]), {"task_id", "date", "duration_ms"})
                self.assertIn("time_spent_on_day", (tools["get_task"].output_schema or {})["properties"])
                self.assertEqual(set(tools["set_task_done"].input_schema["required"]), {"task_id", "is_done"})
                for name in ("start_timer", "stop_timer"):
                    self.assertEqual(tools[name].input_schema["required"], ["task_id"])
                annotations = tools["get_status"].annotations
                assert annotations is not None
                self.assertIs(annotations.read_only_hint, True)
                self.assertIs(annotations.open_world_hint, False)
                create_task = tools["create_task"]
                self.assertIn("notes", create_task.input_schema["properties"])
                self.assertIn("parent_task_id", create_task.input_schema["properties"])
                self.assertNotIn("estimate_ms", create_task.input_schema["properties"])
                description = create_task.description
                assert description is not None
                self.assertIn("Access Token in English", description)
                invalid = await session.call_tool("create_task", {
                    "title": "Checklist test", "notes": "A paragraph", "request_id": "invalid-checklist",
                })
                self.assertTrue(invalid.is_error)
                self.assertTrue((await session.call_tool("create_task", {
                    "title": "Checklist test", "request_id": "missing-checklist",
                })).is_error)
                message = invalid.content[0]
                assert isinstance(message, TextContent)
                self.assertIn("Markdown checklist", message.text)
