# Super Productivity Work Sessions

Give your assistant a short brief to create an open Super Productivity task with a clear title and Markdown checklist. You can also ask it to find and polish an existing task, add a child task, mark it done, or reopen it.

## Install the command

From a checkout, install with Python 3.11 or later and `uv`. Open a new terminal after updating PATH. [uv tool installation](https://docs.astral.sh/uv/guides/tools/)

```powershell
uv tool install --editable .
uv tool update-shell
```

After installation, run `super-productivity-mcp` from any directory. On the first interactive run it asks for the desktop REST token, verifies the connection, and offers to write an MCP client config. It then starts FastAPI and Streamable HTTP MCP at `http://127.0.0.1:8765/mcp`. Use `super-productivity-mcp setup` to save or replace credentials without serving HTTP, and `super-productivity-mcp check` to check the desktop connection.

On Windows, the CLI keeps `settings.json` and its creation journal in `%LOCALAPPDATA%\super-productivity-mcp`. `SP_API_TOKEN` and `SP_BRIDGE_TOKEN` override the saved desktop and bridge tokens. For direct HTTP clients, use the generated bridge token from `settings.json` as `Authorization: Bearer <token>`. Keep that file private. Local stdio clients can launch the command without copying either token into their own configuration.

## Connect an assistant

For Codex CLI, save the desktop token with `super-productivity-mcp setup`, then register the local stdio command. Open a new chat after adding it. The agent starts the MCP process as needed. [Codex MCP configuration](https://developers.openai.com/codex/mcp)

```powershell
codex mcp add super-productivity-work -- super-productivity-mcp stdio --task-only
```

For local Hermes Agent, register the same tool set with the installed executable path. In an existing Hermes chat, run `/reload mcp` to pick up the change. [Hermes Agent MCP guide](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp)

```powershell
$spCommand = (Get-Command super-productivity-mcp).Source
hermes mcp add super-productivity-work --command $spCommand --args stdio --task-only
hermes mcp test super-productivity-work
```

When the bridge is installed in editable mode, a fresh MCP connection loads code from this checkout. After updating it, open a new local Codex chat or run `/reload-mcp` in Hermes.

For a local client that reads an `mcpServers` JSON object, pass the path it expects. The command adds the server entry and preserves other entries. It includes the executable path and arguments so the client can launch the command from any directory.

```powershell
super-productivity-mcp setup --mcp-json .\mcp.json
```

Try these messages in either assistant.

- “Create a Super Productivity task in Work. Investigate why invoice retries create duplicates. Include steps to reproduce it and verify the fix.”
- “Find my duplicate-invoice task and polish its title and description. Keep the existing links and checklist state.”
- “Find the tax export task in Work and add this to its description. Confirm the Canadian export includes GST and HST.”
- “Create a child task under my SSO integration task to test Session expiration.”
- “Mark my tax export task done” or “Reopen my tax export task.”
- “Start the timer for Phase 7” or “Stop the timer for Phase 7.”

For a named task, the assistant searches first, asks you to select a match when needed, and reads the selected task before editing it. A new top-level task goes to the requested project, the selected profile's default project, or the Inbox in that order. [Task workflow prompt](sp_bridge/agent.py)

To create a child, pass `parent_task_id` to `create_task` in place of `project_id`. The result includes the child's `id`, `parent_id`, and inherited `project_id`. Use `get_task` on the parent to see the child in `subtask_ids`. To mark a task done or reopen it, use `set_task_done` with `is_done: true` or `is_done: false`. An already running timer continues, as it does with the app's Done button. [Super Productivity task API](https://super-productivity.com/docs/reference/api/#task-endpoints) · [Time tracking on completion](https://super-productivity.com/docs/explanation/how-time-is-logged/#marking-tasks-complete)

Use `start_timer(task_id)` and `stop_timer(task_id)` for an existing task. Both return the same status fields as `get_status`. A repeat start returns the current status, and another task's local or reported SuperSync timer blocks startup. To stop a timer running on another device, use Super Productivity's live-tracking indicator. [Desktop task control](https://super-productivity.com/docs/reference/api/#task-control-endpoints) · [SuperSync tracking presence](https://super-productivity.com/docs/reference/sync-integration-comparison/)

## Profiles

Existing installations with saved settings or a creation journal automatically select `persian-checklist` on first launch after upgrading. This preset drafts Persian titles and one Markdown checkbox per item, with technical terms such as `SSO`, `API`, and `Session` kept in English. Fresh installations use the language of the brief and accept Markdown notes. To select the compatibility preset on an installation without saved state, run `super-productivity-mcp profile use persian-checklist`. [Bundled Persian checklist preset](sp_bridge/presets/persian-checklist.json)

```powershell
super-productivity-mcp profile list
super-productivity-mcp profile show
super-productivity-mcp profile edit persian-checklist --enable planning_write
super-productivity-mcp profile export persian-checklist my-preset.json
super-productivity-mcp profile import my-preset.json --replace
```

Preferences and the default selection live in `profiles.sqlite3` alongside the bridge settings. Exports contain profile preferences and any configured drafting example. Project IDs are omitted by default and can be included with `--include-project-id`. For a separate profile, change the exported JSON's `name` before importing it, then use `profile use NAME`. Either `serve` or `stdio` can override that selection with `--profile NAME`. Reconnect the MCP client or restart the HTTP bridge after editing or switching profiles.

On migrated profiles, planning reads are available immediately. Enable `planning_write` to let the agent edit planning fields. To create a read-only profile, import a preset with an empty `enabled_capabilities` list.

## Planning tasks

Ask the agent “Which tasks are planned for Today?” or “Find completed tasks tagged Focus in the archive.” The MCP can use `list_tags` to resolve a tag, then call `list_tasks` with a tag or `today_only` and optionally `source: "archived"` or `source: "all"`. Use `get_status.today_str` for Desktop's logical date. [Desktop's task and Today filters](https://super-productivity.com/docs/reference/api/#task-endpoints)

With planning writes enabled, ask the agent to schedule a task, set a separate deadline or estimate, update tags, or move the task to a project. Use `YYYY-MM-DD` for days and Unix milliseconds for times and estimates. Omitted fields follow existing Desktop behavior. For MCP date clears, list the fields in `clear_fields`, such as `["deadline_day", "deadline_at_ms"]`. REST clients can send explicit `null` for those fields. Use an empty tag list to clear tags and zero to clear the estimate. Tag lists replace the current set. Parent project moves include their children, and recurring moves require `allow_series_move: true` because they affect the whole series. [Desktop's task update behavior](https://super-productivity.com/docs/reference/api/#task-endpoints)

## Archive, time logging, and recurrence

Enable the capabilities you want on your profile, then reconnect the MCP client. For the Persian checklist profile, the following command enables all three.

```powershell
super-productivity-mcp profile edit persian-checklist --enable archive --enable manual_time --enable recurrence
```

- **Archive and restore.** Ask “Archive my completed export task and its subtasks” or “Restore the export task from the archive.” `archive_task` and `restore_task` take a top-level task ID and return the verified state and child IDs. Before an archive write, the bridge returns `LOCAL_TIMER_ACTIVE` if Desktop reports a local timer. Retry after tracking ends. Restore remains available during tracking. A task restored into an archived project remains hidden from active search. Restore the project in Desktop to make it visible. [Desktop task archive API](https://super-productivity.com/docs/reference/api/#task-endpoints)
- **Manual time.** Ask “Add 25 minutes to the export task for November 30” or “Set the recorded time that day to 45 minutes.” Use `get_day_time` to check a `YYYY-MM-DD` bucket, `log_time` to add milliseconds with a fresh request ID, and `set_day_time` to replace the total or clear it with zero. Desktop allows up to 24 hours per day and totals parent tasks from their children. The native timer can keep running. If an add times out, read that day before correcting it and reuse the same request ID for a retry. [Desktop time logging API](https://super-productivity.com/docs/reference/api/#task-endpoints)
- **Recurrence.** Ask “Repeat this task every second week on Tuesday and Thursday.” Give `create_repeat_rule` the task ID, a request ID, and a schedule with `quick_setting: "CUSTOM"`, `repeat_cycle: "WEEKLY"`, `repeat_every: 2`, and `weekdays: ["tuesday", "thursday"]`. Use `list_repeat_rules` to find the rule. Pass `changes: {"is_paused": true}` to pause or `changes: {"is_paused": false}` to resume. `end_repeat_rule` stops future copies and preserves existing tasks. If create times out, check the task's `repeat_config_id` and the rule list before retrying. If Desktop reports that recurrence is unavailable, update Desktop. [Desktop repeat configurations API](https://super-productivity.com/docs/reference/api/#repeat-config-endpoints)

The same capabilities apply to the REST endpoints. Use `POST /tasks/{task_id}/archive` or `/restore`, `GET /tasks/{task_id}/time?day=YYYY-MM-DD` with `POST` to add or `PUT` to set time, and `/repeat-rules` to list or create rules. Use `PATCH` or `DELETE /repeat-rules/{rule_id}` to update or end a rule. [Bridge OpenAPI schema](http://127.0.0.1:8765/openapi.json)

## Test with your SuperSync account

1. Open [Super Productivity Desktop](https://github.com/super-productivity/super-productivity/releases). The bridge targets the authenticated desktop API in v20.2.0. Under **Settings → Sync & Backup**, sign in to the same SuperSync account you use in the browser. Enter your existing encryption password if prompted. If Desktop asks which data to use, choose **Use my account’s tasks** to pull your current cloud tasks onto Desktop. Confirm an existing task appears in both apps. [Super Productivity sync setup](https://super-productivity.com/docs/tutorials/configure-data-synchronization/)
2. In Desktop, open **Settings → Misc → Enable local REST API** and copy the displayed access token. Run `super-productivity-mcp setup` and paste that desktop token into the hidden prompt. Run `super-productivity-mcp check` and look for `Connected to Super Productivity Desktop.` [Local REST API settings](https://super-productivity.com/docs/reference/api/#3-local-rest-api)
3. Connect your assistant using the steps above. Ask it to create an open task titled `SuperSync smoke test` with a short description. Ask it to find that task and polish its title and notes.
4. After sync, open the task in the browser. Compare its title and notes with Desktop, and check that it remains open with zero tracked time. [Sync behavior by provider](https://super-productivity.com/docs/reference/sync-integration-comparison/)

For HTTP users, `/health` checks the bridge process, authenticated `/status` checks the desktop connection, and `/openapi.json` describes the REST interface.

Agents should use a fresh request ID for each task and reuse that ID with the original fields on retry. If the bridge reports `CREATE_OUTCOME_UNKNOWN`, search for the title and inspect the result before creating another task.

## Existing integrations

- SuperSync’s hosted MCP captures new Inbox tasks. The official desktop MCP additionally supports reading tasks and notes. For this workflow, task edits and timer control are available through the desktop REST API. [Super Productivity API reference](https://super-productivity.com/docs/reference/api/)
- SP Local Go Bridge is a ready-made desktop alternative with individual task, notes, and timer operations. An assistant can compose those operations. This project provides `start_work` and `finish_work` as single calls and exposes the same operations through FastAPI. [SP Local Go Bridge](https://github.com/CameronBrooks11/super-productivity-local-gobridge)

The MCP URL is for assistants running on the same machine. You can keep using the browser app to view synced tasks. Clients configured with `stdio --task-only` get task tools and direct timer control when their profile permits those operations. HTTP and plain `stdio` can also expose the combined work-session tools.

## Development

- [Kiro requirements](.kiro/specs/work-session-mcp/requirements.md), [design](.kiro/specs/work-session-mcp/design.md), and [task list](.kiro/specs/work-session-mcp/tasks.md).
- Run the integration suite with `uv run --locked python -m unittest discover -s tests -v`. It uses a fresh SQLite database and a simulated desktop API with fake credentials.
