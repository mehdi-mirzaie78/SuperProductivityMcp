# Super Productivity MCP

Connect a local AI assistant to Super Productivity Desktop. Give it a short brief to draft a task, polish a title and notes, create a subtask, or organize existing work. Creating a task preserves the current timer state. The bridge also supports planning, manual time logging, archive and restore, and recurring tasks.

## Quick start on Windows

Install **Super Productivity Desktop** and **uv**, then use PowerShell on the same computer. Your assistant launches the bridge, which connects to Desktop’s local REST API. This project is tested with Desktop v20.2.0 and requires Python 3.11 or later. SuperSync is optional and lets you see your Desktop changes in the browser. [Desktop downloads](https://github.com/super-productivity/super-productivity/releases) · [Install uv](https://docs.astral.sh/uv/getting-started/installation/)

### 1. Install the command

Download or clone this repository to a folder you can keep. Open PowerShell in that folder, where `pyproject.toml` is located. Run the following commands.

```powershell
uv tool install --editable .
uv tool update-shell
```

Open a **new PowerShell window**, then run `super-productivity-mcp --version` to confirm the command is available. You can now use it from any folder. The editable install loads the bridge from this checkout, so keep the folder in place. [uv tool installation](https://docs.astral.sh/uv/guides/tools/)

### 2. Connect Desktop

1. Open Super Productivity Desktop and leave it running. Go to **Settings → Misc**, enable **Local REST API**, and copy the access token shown for that switch. [Desktop REST API settings](https://super-productivity.com/docs/reference/api/#3-local-rest-api)
2. Run `super-productivity-mcp setup`. Paste the token into the hidden prompt and press Enter. At **MCP client config path**, press Enter to continue to the client-specific steps below.
3. Run `super-productivity-mcp check`. You should see `Connected to Super Productivity Desktop.` This check reads status. Setup saves the credentials for future MCP launches.

### 3. Connect one assistant

These examples use **stdio**, so the assistant launches the local bridge on demand. `--task-only` exposes task tools and individual timer controls, subject to the active profile. The separate HTTP server is optional.

#### Codex

With the Codex CLI installed, run these commands and start a new Codex session. `codex mcp list` should show `super-productivity-work`. [Codex MCP setup](https://developers.openai.com/codex/mcp)

```powershell
$spCommand = (Get-Command super-productivity-mcp -CommandType Application).Source
codex mcp add super-productivity-work -- $spCommand stdio --task-only
codex mcp list
```

#### Hermes Agent

With the local Hermes CLI installed, run these commands. The test should report a connection and list the tools available to your profile. [Hermes MCP setup](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp)

```powershell
$spCommand = (Get-Command super-productivity-mcp -CommandType Application).Source
hermes mcp add super-productivity-work --command $spCommand --args stdio --task-only
hermes mcp test super-productivity-work
```

#### Other local MCP clients

If your client accepts an `mcpServers` JSON object, substitute the configuration path your client expects. If prompted for a token again, press Enter to keep the saved one. The generated entry includes the launch command and arguments and contains no tokens.

```powershell
super-productivity-mcp setup --mcp-json .\mcp.json
```

The command preserves other entries in the file and reports a conflict if the server name belongs to a different configuration. Reopen or reconnect the client so it reads the entry.

### 4. Verify with a test task

1. Ask your assistant “Use Super Productivity to list my projects.” This verifies that the assistant can call the MCP and read Desktop data.
2. Ask “Create an open Inbox task for an MCP setup check. Draft two checklist items and keep the current timer state.”
3. Open the test task in Desktop and verify its title and notes. If Desktop and Chrome use the same SuperSync account, wait for sync and check that the same task appears in Chrome with zero tracked time. [Set up SuperSync](https://super-productivity.com/docs/tutorials/configure-data-synchronization/)

## Troubleshooting

| What you see | What to check |
| --- | --- |
| PowerShell can’t find `super-productivity-mcp` | Run `uv tool update-shell` and open a new PowerShell window. Check with `Get-Command super-productivity-mcp`. |
| PowerShell can’t find `codex` or `hermes` | Install that assistant’s CLI and confirm its command works in PowerShell before registering the MCP. |
| `check` can’t connect to Desktop | Keep Desktop running with **Local REST API** enabled. If you regenerated the token in Desktop, rerun `super-productivity-mcp setup` with the new token. |
| The assistant has an older tool list after a code or profile change | Reconnect the MCP. Start a fresh Codex CLI session or run `/reload-mcp` in a standalone Hermes CLI session. In Hermes Desktop, turn `super-productivity-work` off and back on in **Connectors** to replace the running process. |
| A tool such as `archive_task` is missing | Run `super-productivity-mcp profile show`, check the enabled capabilities, and reconnect after editing the profile. |

## Profiles and local files

A fresh installation uses the `default` profile. It drafts in the language of the brief, accepts Markdown notes, and enables task editing, timers, and planning writes. The bundled `persian-checklist` profile drafts Persian titles and checkbox descriptions with English technical terms. Older installations with saved settings or a creation journal use that preset on their first profile-enabled launch. [Bundled Persian checklist preset](sp_bridge/presets/persian-checklist.json)

```powershell
super-productivity-mcp profile list
super-productivity-mcp profile show
super-productivity-mcp profile use persian-checklist
```

Use `profile use default` to switch back. To enable additional capabilities, edit your selected profile by name. Replace `default` below if you’ve selected another profile. The Persian preset includes task editing, timers, and manual time. The bridge upgrades stored copies of the original preset once. For a customized copy, use `super-productivity-mcp profile edit persian-checklist --enable manual_time` if that capability is absent. Enable `planning_write` to set planning fields during task creation or updates.

```powershell
super-productivity-mcp profile edit default --enable archive --enable manual_time --enable recurrence
```

Reconnect the MCP or restart the HTTP bridge after editing or switching profiles. Use `stdio --profile NAME` or `serve --profile NAME` to select a profile for one process. To share or back up a profile, use `profile export NAME my-preset.json`. Give the exported profile a different `name` before importing it with `profile import my-preset.json`. Use `--replace` if you intend to replace an existing profile, or `--include-project-id` on export to include its project ID. A profile with an empty `enabled_capabilities` list provides read-only task access.

On Windows, these files live under `%LOCALAPPDATA%\super-productivity-mcp` by default. `SP_BRIDGE_CONFIG_DIR` can select another folder.

| File | Contents |
| --- | --- |
| `settings.json` | Desktop connection token and the bridge’s HTTP token. Keep this file private. |
| `profiles.sqlite3` | Profiles, enabled capabilities, and the default profile selection. |
| `creations.sqlite3` | Request IDs and receipts used to prevent duplicate writes on retries. |

## Task workflows

- **Draft, edit, and complete tasks.** Ask “Find my duplicate-invoice task and polish its title and notes. Keep the checked items and links.” A new top-level task goes to the requested project, the profile’s default project, or Inbox in that order. To create a child, use `parent_task_id` and read the parent’s `subtask_ids` to verify the relationship. Use `set_task_done` with an explicit `is_done` value to mark a task done or reopen it. [Task workflow prompt](sp_bridge/agent.py) · [Desktop task API](https://super-productivity.com/docs/reference/api/#task-endpoints)
- **Find a linked issue.** Call `get_task` with `{"task_id": "example-task-id", "include_issue_url": true}`, or add `?include_issue_url=true` to `GET /tasks/{task_id}`. Desktop may contact the issue provider and returns `issue_url` when it can resolve a link. An ordinary read skips the lookup. [Desktop task API](https://super-productivity.com/docs/reference/api/#task-endpoints)
- **Plan tasks.** Ask “Which tasks are planned for Today?” or “Find completed tasks tagged Focus in the archive.” Use `list_tags` to find tag IDs and `get_status.today_str` for Desktop’s logical date. With `planning_write`, `create_task` and `update_task` accept schedules, deadlines, estimates, and tags. For example, add `planned_day: "2026-12-04"` and `estimate_ms: 1800000` to a new task for December 4 with a 30-minute estimate. Use `YYYY-MM-DD` for days, Unix milliseconds for times, and milliseconds for estimates. On creation, `null` has the same effect as omission. Desktop can schedule a task for Today when its deadline is today. For date clears on updates, use `clear_fields` in MCP or explicit `null` in REST. A tag list replaces the current set. An empty list clears tags. Zero clears an estimate. Parent project moves include their children. Recurring moves require `allow_series_move: true`. [Desktop planning fields](https://super-productivity.com/docs/reference/api/#task-endpoints)
- **Track time with a timer.** Use `start_timer` or `stop_timer` for an existing task. Starting the same task again returns its status. Starting is blocked if another task is running or if SuperSync reports remote tracking without a task ID. Use Super Productivity’s live-tracking indicator for a timer running on another device. [Desktop task control](https://super-productivity.com/docs/reference/api/#task-control-endpoints) · [SuperSync tracking presence](https://super-productivity.com/docs/reference/sync-integration-comparison/)
- **Check Focus Mode.** Use `get_focus_state` to see the current mode and whether the work or break timer is running, paused, or done. The read-only tool also reports elapsed and remaining milliseconds. The matching REST route is `GET /focus`. [Desktop Focus Mode API](https://github.com/super-productivity/super-productivity/blob/v20.2.0/docs/wiki/3.01-API.md#focus-state-endpoint)
- **Read habits and counters.** Enable `simple_counters` with `profile edit NAME --enable simple_counters` and reconnect. Use `list_simple_counters` to find IDs and `get_simple_counter` with a `counter_id` to read one. Both include disabled counters and `count_on_day`. Stopwatch values are in milliseconds. The REST routes are `GET /simple-counters` and `GET /simple-counters/{counter_id}`. [Desktop counter API](https://super-productivity.com/docs/reference/api/#simple-counter-endpoints)
- **Archive and restore.** Ask “Archive my completed export task and its subtasks.” `archive_task` and `restore_task` return the verified state and child IDs. A local timer blocks new archive writes with `LOCAL_TIMER_ACTIVE`. Restore remains available during tracking. A task restored into an archived project stays hidden from active search until the project is restored. [Desktop archive API](https://super-productivity.com/docs/reference/api/#task-endpoints)
- **Log time manually.** Use `log_time` with a request ID to add milliseconds to the recorded total. Use `set_task_time_spent` to set the total for one date. Read `get_task.time_spent_on_day` to see existing entries before changing them and to verify the saved date afterward. The `get_day_time` and `set_day_time` tools also accept a `day` argument. [Desktop time logging API](https://super-productivity.com/docs/reference/api/#task-endpoints)
- **Manage recurring tasks.** Ask “Repeat this task every second week on Tuesday and Thursday.” Use `create_repeat_rule` with the task ID, a request ID, and a schedule containing `quick_setting: "CUSTOM"`, `repeat_cycle: "WEEKLY"`, `repeat_every: 2`, and `weekdays: ["tuesday", "thursday"]`. Find rules with `list_repeat_rules` and pass `is_paused` in `update_repeat_rule` changes to pause or resume. `end_repeat_rule` preserves generated tasks. After an uncertain create, check the task’s `repeat_config_id` and the rule list. [Desktop repeat configurations API](https://super-productivity.com/docs/reference/api/#repeat-config-endpoints)

Use a fresh request ID for every new task, additive time log, or repeat rule. Reuse that ID with the original fields on retry. If the bridge reports `CREATE_OUTCOME_UNKNOWN`, look up the title and verify the outcome before creating another task.

### Enable project notes

```powershell
super-productivity-mcp profile edit persian-checklist --enable project_notes
```

Reconnect your MCP client after enabling the capability. Find a project ID with `list_projects`, then call `list_notes` with `{"project_id": "example-project-id"}`. To read a particular note, call `get_note` with `{"note_id": "example-note-id"}`. A Today-only note can have a null `project_id`. Use `get_task` for notes attached to a task.

The matching read-only REST routes are `GET /notes?project_id=...` and `GET /notes/{note_id}`. [Desktop notes API](https://super-productivity.com/docs/reference/api/#note-endpoints)

### Capture tasks into the Inbox

Launch a dedicated MCP connection with `super-productivity-mcp stdio --task-only --profile inbox-capture`. This profile exposes one tool, `create_task`. Pass the title, request ID, and optional notes inside `command`.

```json
{"command": {"title": "Review exporter logs", "request_id": "capture-example-1"}}
```

The receipt is `{"created": true}`. Reuse the original request ID and input on retry. If the bridge reports `CAPTURE_OUTCOME_UNKNOWN`, verify the Inbox in Desktop before submitting a new request. For HTTP mode, run `serve --profile inbox-capture` and send the inner object to authenticated `POST /tasks`.

### Set time already worked on a date

Launch the MCP client with `super-productivity-mcp stdio --task-only --profile persian-checklist` as its server command. To set the export task’s November 30 total to 25 minutes, call `set_task_time_spent` with the following arguments. Replace the example ID with the ID from `get_task`.

```json
{"task_id": "export-task-id", "date": "2026-11-30", "duration_ms": 1500000}
```

The result contains `day_total_ms` and `task_total_ms`. Repeating the same call sets the same total. Use `duration_ms: 0` to remove the date’s entry. Dates can be as recent as Desktop’s logical day (`get_status.today_str`), and one task can hold up to 24 hours per date. Use an active subtask ID if Desktop totals the selected task from its children. A running timer can continue adding time to today’s total.

## Optional HTTP mode

For a local HTTP MCP or REST client, start the server and leave it running.

```powershell
super-productivity-mcp serve
```

Connect Streamable HTTP MCP to `http://127.0.0.1:8765/mcp`. Send `Authorization: Bearer <token>` using the `bridge_token` from `settings.json` or the value of `SP_BRIDGE_TOKEN` if set. `SP_API_TOKEN` overrides the Desktop token the bridge uses to connect to Super Productivity. `/health` checks the bridge process, authenticated `/status` checks the Desktop connection, and `/openapi.json` describes REST routes. Plain `stdio` and HTTP can also expose `start_work`, `pause_work`, and `finish_work` when the profile enables task writes and timers.

### Run HTTP mode with Docker

Docker is useful when you want a packaged HTTP service. For Codex or Hermes on your Windows computer, the [native stdio setup](#quick-start-on-windows) is simpler.

1. Keep Super Productivity Desktop running with its local REST API enabled. Run Docker on that computer. Use Linux Docker Engine with host networking, or Docker Desktop 4.34 or later in Linux container mode with **Settings → Resources → Network → Enable host networking** enabled. Host networking gives the container access to Desktop on loopback. [Docker host networking](https://docs.docker.com/engine/network/drivers/host/)
2. If `.env` is missing, copy `.env.example` to `.env`. Set `SP_API_TOKEN` to the Desktop REST access token and `SP_BRIDGE_TOKEN` to a separate random URL-safe token of at least 24 characters. Keep `.env` private.
3. From the repository directory, start the service.

```powershell
docker compose up --build -d
```

Once the container is ready, check `http://127.0.0.1:8765/health` in your browser or with `Invoke-RestMethod` in PowerShell. An `ok` status confirms the bridge is running. Connect your HTTP MCP client to `http://127.0.0.1:8765/mcp` with `SP_BRIDGE_TOKEN` as its bearer token. If startup fails, check `docker compose logs bridge` and confirm that Docker host networking can reach Desktop. [Docker Compose command reference](https://docs.docker.com/reference/cli/docker/compose/)

The `bridge-data` volume starts with a fresh profile selection and keeps the container’s profiles and request journal across rebuilds and `docker compose down`. To see the bundled profiles, run `docker compose exec bridge super-productivity-mcp profile list`. The native installation has its own journal, so finish outstanding retries in the installation that received them.

## Development

See [AGENTS.md](AGENTS.md) for contributor guidance and the [Kiro spec](.kiro/specs/work-session-mcp/requirements.md) for the bridge’s behavior. Run the integration suite with `uv run --locked python -m unittest discover -s tests -v`. It uses fake credentials, a simulated Desktop API, and temporary SQLite state.
