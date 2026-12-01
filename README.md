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

For a named task, the assistant searches first, asks you to select a match when needed, and reads the selected task before editing it. New tasks go to the Inbox unless you ask for a named project. [Task workflow prompt](sp_bridge/agent.py)

To create a child, pass `parent_task_id` to `create_task` in place of `project_id`. The result includes the child's `id`, `parent_id`, and inherited `project_id`. Use `get_task` on the parent to see the child in `subtask_ids`. To mark a task done or reopen it, use `set_task_done` with `is_done: true` or `is_done: false`. An already running timer continues, as it does with the app's Done button. [Super Productivity task API](https://super-productivity.com/docs/reference/api/#task-endpoints) · [Time tracking on completion](https://super-productivity.com/docs/explanation/how-time-is-logged/#marking-tasks-complete)

Use `start_timer(task_id)` and `stop_timer(task_id)` for an existing task. Both return the same status fields as `get_status`. A repeat start returns the current status, and another task's local or reported SuperSync timer blocks startup. To stop a timer running on another device, use Super Productivity's live-tracking indicator. [Desktop task control](https://super-productivity.com/docs/reference/api/#task-control-endpoints) · [SuperSync tracking presence](https://super-productivity.com/docs/reference/sync-integration-comparison/)

The agent writes titles and checklist items in Persian, even when the brief is in English. Technical terms and acronyms such as `SSO`, `API`, and `Session` stay in English, and code identifiers, commands, filenames, and links retain their original spelling. Each action uses its own checkbox. Use `- [ ]` for open items and `- [x]` for work already completed. Super Productivity lets you toggle the rendered checkboxes in the task notes. [Super Productivity task notes](https://super-productivity.com/docs/explanation/task-notes/)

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

The MCP URL is for assistants running on the same machine. You can keep using the browser app to view synced tasks. Clients configured with `stdio --task-only` get task tools and direct timer control for existing tasks. HTTP and plain `stdio` also expose the combined work-session tools.

## Development

- [Kiro requirements](.kiro/specs/work-session-mcp/requirements.md), [design](.kiro/specs/work-session-mcp/design.md), and [task list](.kiro/specs/work-session-mcp/tasks.md).
- Run the integration suite with `uv run --locked python -m unittest discover -s tests -v`. It uses a fresh SQLite database and a simulated desktop API with fake credentials.
