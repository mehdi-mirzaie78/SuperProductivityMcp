# Design

## Integration research

| Option | Fit |
| --- | --- |
| [SuperSync hosted MCP](https://super-productivity.com/docs/reference/api/#agent-task-capture-mcp) | Captures new Inbox tasks over cloud MCP. Full task edits and timer control require a different integration. |
| [Official desktop MCP](https://super-productivity.com/docs/reference/api/#assistant-access-mcp) | Supports active task reads and Inbox creation, with separate permissions for notes. |
| [SP Local Go Bridge](https://github.com/CameronBrooks11/super-productivity-local-gobridge) | Ready-made individual task and timer operations backed by the desktop REST API. An agent can compose these today. The Python bridge adds explicit start and finish workflows and a shared REST API. |
| [Amorem MCP](https://github.com/Amorem/super-productivity-mcp) | Provides explicit task selection, planning, timers and completion over desktop REST. Its documented tools lack a general title-and-notes update. |
| [PirAhmedShah MCP](https://github.com/PirAhmedShah/Super-Productivity-MCP) | Offers editing and timer control through a separate desktop plugin. The official desktop REST API already provides the underlying operations this project needs. |

The reference target is the authenticated Super Productivity Desktop v20.2 API. The desktop app uses its configured sync provider to publish task and recorded-time changes back to browser and other clients. Timer presence depends on SuperSync and its current state. The bridge uses desktop timer endpoints even when the user primarily views tasks in the browser. [Desktop API reference](https://super-productivity.com/docs/reference/api/#3-local-rest-api) · [Web versus desktop](https://super-productivity.com/docs/reference/web-app-vs-desktop/) · [v20.2.0 task routes](https://github.com/super-productivity/super-productivity/blob/v20.2.0/src/app/features/tasks/local-rest-api-task-routes.service.ts)

## Contract

FastAPI and the MCP Python SDK share one workflow service in a single local process. FastAPI generates the OpenAPI document. MCP tool descriptions and the `work_session` prompt guide the assistant through capturing context and drafting the final entry.

| FastAPI | MCP tool | Purpose |
| --- | --- | --- |
| `GET /health` | | Bridge liveness |
| `GET /status` | `get_status` | Current local task and remote tracking presence |
| `GET /focus` | `get_focus_state` | Read-only Focus Mode and its optional interval timer |
| `GET /projects` | `list_projects` | Find an active project ID |
| `GET /notes` | `list_notes` | Read the notes for a supplied project ID |
| `GET /notes/{note_id}` | `get_note` | Read one standalone note by ID |
| `GET /simple-counters` | `list_simple_counters` | Read habits and counters, including disabled ones |
| `GET /simple-counters/{counter_id}` | `get_simple_counter` | Read one counter and its history |
| `GET /tasks` | `list_tasks` | Search active tasks, optional project and completed filters |
| `POST /tasks` | `create_task` | Create a task in a project or under a parent |
| `GET /tasks/{task_id}` | `get_task` | Read title, notes, duration and an opt-in issue link for a selected task |
| `PATCH /tasks/{task_id}` | `update_task` | Set title, notes or both |
| `PUT /tasks/{task_id}/done` | `set_task_done` | Set completion or reopen with an explicit boolean |
| `PUT /tasks/{task_id}/time` | `set_task_time_spent`, `set_day_time` | Set or clear the total for one date |
| `POST /work/start` | `start_work` | Start an existing task or create and start one |
| `POST /work/pause` | `pause_work` | Stop the timer for the selected task |
| `POST /work/finish` | `finish_work` | Stop this task if running, append summary and save |

The desktop adapter uses `GET /status`, `GET /projects`, `GET /tasks`, `GET/PATCH /tasks/{id}`, `POST /tasks`, `POST /tasks/{id}/start` and `POST /task-control/stop`. It validates the upstream response envelope, forwards only supported fields, and projects the task data used by callers. Search results omit notes and use bounded pagination. The bridge uses `isIgnoreShortSyntax: true` for title writes. The `/health` endpoint is a local liveness check. Use `/status` to check desktop connectivity and credentials.

## State and recovery

- Serialize bridge mutations in one process. A start checks desktop and remote tracking again after creating a task, then confirms the selected ID in desktop status after starting its timer. Starting a task with unfinished subtasks requires a concrete subtask ID or a task without subtasks because the desktop app can redirect tracking from a parent to a child. Desktop UI changes or cross-device updates can still race the read and write because upstream provides no atomic compare-and-set timer operation.
- For a newly created task, store its request ID and payload fingerprint in SQLite before sending the upstream POST. Record the returned task ID before starting the timer. After confirmed start, record that milestone as well. A retry before that milestone can recover the ID and start the same task when tracking is idle. A retry after the milestone returns the task and its current timer state. A pending creation with an unknown outcome requires locating the task in Super Productivity before proceeding. The database retains request IDs, hashes, task IDs and whether start was confirmed.
- Finish validates the task, checks tracking, conditionally stops the local timer, and then patches the title, notes and optional completion state. A same-summary retry finds the existing paragraph-delimited summary and avoids adding a duplicate. A finish with `mark_done: false` preserves the existing done state. If the patch fails, the timer stays stopped and recovery uses the same task ID. Confirm timer state before reporting success.
- The bridge binds to `127.0.0.1` in the documented setup. REST and MCP share a required bearer token, except liveness, and block browser-origin requests. Upstream tokens are read via environment variables. Configure the API client for the loopback desktop port and use one Uvicorn worker.

## Verification

Use a stateful HTTP simulation of the documented desktop responses for normal work sessions, conflicts, upstream errors and partial writes. Exercise FastAPI requests and an SDK MCP client against the application. Validate a single real task and its browser sync only when a synced desktop profile is available.

## Installed command and assistant discovery

The package installs a console script named `super-productivity-mcp`. With no arguments it checks the desktop connection and serves existing FastAPI and MCP HTTP endpoints. `setup` verifies and saves the desktop REST token and creates a bridge token. It optionally merges a stdio entry into an MCP client's JSON configuration. `check` performs the same authenticated read without changing tasks. `stdio` loads the configuration and runs the existing MCP catalog with stdout reserved for the protocol. The CLI uses the per-user application configuration directory for settings and the journal. `SP_API_TOKEN` and `SP_BRIDGE_TOKEN` override saved values. Native SuperSync sign-in and sync settings stay in Super Productivity Desktop.

The generated JSON stores the installed command path and `stdio` argument. Each local agent can launch a process on demand. A lock file next to the journal serializes mutations across processes. The existing in-process lock also serializes concurrent requests sharing one service instance.

## Task creation without tracking

`create_task` and `POST /tasks` share the same desktop `POST /tasks` adapter and journal as `start_work`. The new request fingerprint includes the operation and notes, with the original `start_work` fingerprint kept for persisted retries. Creating or editing a task uses task endpoints and never requests a timer change. Literal titles keep markers such as issue numbers visible in the title. The `task_workflow` prompt asks the agent to search, retrieve and preserve existing details when polishing a task.

`stdio --task-only` exposes task tools and direct start and stop operations for an existing task. Generated MCP config and the Codex and Hermes Agent registrations use that option. Plain stdio and HTTP also offer combined work-session operations. Hermes uses the installed executable's absolute path and reads the same per-user bridge settings. [Hermes MCP documentation](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp)

## Checklist descriptions

The current bridge hard-codes checklist validation in `models.py` and Persian drafting instructions in `agent.py`. The profile work below moves those rules to the selected profile. Existing free-form notes remain readable and eligible for title-only edits. The task notes editor renders checklist items as toggleable checkboxes. [Super Productivity task notes](https://super-productivity.com/docs/explanation/task-notes/)

## Completion and child creation

`set_task_done` gets the active task and PATCHes only `isDone` when the saved state differs. The desktop route and the UI's Done button use the same task update, so the timer continues if it was already running. The bridge verifies the returned completion state and leaves tracking to the desktop app. [Desktop API](https://super-productivity.com/docs/reference/api/#task-endpoints) · [Time tracking on completion](https://super-productivity.com/docs/explanation/how-time-is-logged/#marking-tasks-complete)

Child creation validates an active top-level parent and sends `parentId` in the native `POST /tasks` call so Super Productivity links the child and assigns its project. The child request fingerprint contains the supplied parent ID and preserves the existing fingerprint for top-level requests. The bridge verifies the returned `parent_id` and accepts the project assigned by the desktop app, including when the parent changes projects between validation and creation. Reading the parent uses the existing `subtask_ids` field. [Desktop task creation contract](https://super-productivity.com/docs/reference/api/#task-endpoints)

## Direct timer tools

`start_timer` and `stop_timer` take a task ID and return the same `Status` model as `get_status`. They use the shared native timer workflow and mutation lock. A start that finds the same task running remotely returns its SuperSync presence alongside the local `current_task_id`. Other remote presence blocks startup. A stop matches the selected task ID against the current local timer, which also lets it stop a task hidden from the active task list. When the selected task is running on another device, the user can stop it via Super Productivity's live-tracking indicator. [Desktop task control](https://super-productivity.com/docs/reference/api/#task-control-endpoints) · [SuperSync tracking presence](https://super-productivity.com/docs/reference/sync-integration-comparison/)

## Planning and archive tools

`get_task` and the matching REST route forward `include=issueUrl` to Desktop's task-detail endpoint only when `include_issue_url` is true. The adapter maps the returned link to `issue_url` and omits the field when Desktop supplies no link. Archive-aware reads use the collection endpoint to validate the requested source before requesting the link. If Desktop can list an archived task but returns `TASK_NOT_FOUND` on the detail endpoint, the bridge returns the archived task without a link. [Desktop task detail API](https://super-productivity.com/docs/reference/api/#task-endpoints)

Extend the existing FastAPI and MCP contracts together. Add `list_tags` over `GET /tags` and extend `list_tasks` with `tag_id`, `today_only`, and `source`. Desktop uses `tagId=TODAY`, so reject a simultaneous tag filter and `today_only` until the bridge supports an intersection. Keep existing filters, paging defaults, and compact search results. Add planning metadata to task results and read `todayStr` from Desktop as `today_str` in `get_status`. Old payloads may omit added data. [Desktop task filters](https://super-productivity.com/docs/reference/api/#task-endpoints) · [Desktop task control](https://super-productivity.com/docs/reference/api/#task-control-endpoints)

`update_task` uses typed fields and tracks which inputs were supplied. Map `planned_day` and `planned_at_ms` to `dueDay` and `dueWithTime`, keep deadlines separate, and validate date-only strings and timestamps before dispatch. Reject conflicting non-null values for either date/time pair. When changing a timed schedule to day-only, send `dueDay` and an explicit `dueWithTime: null` in the same patch. Use Desktop's native deadline transition for deadline type changes. Use explicit nulls for supported date clears, `[]` for clearing tags, and `0` for clearing an estimate. Treat supplied tag IDs as the full desired set. For an add/remove request, the agent reads the existing tags and retains unrelated IDs. Reject child project and tag edits. Use an explicit `allow_series_move` for a recurring project move and disclose the effects on related tasks. Let Desktop apply reminders and Today behavior. Return the saved fields without issuing a compensating patch for native side effects. [Desktop task update contract](https://super-productivity.com/docs/reference/api/#task-endpoints)

`create_task` shares the planning field types and date-pair validation. Omit null planning values and check both write capabilities before reserving a creation ID with planning fields. Send the supplied fields in the original Desktop POST. Include them in a new fingerprint version while retaining the existing fingerprints for basic creation. Record the returned task ID before verifying the saved fields. Accept a native deadline-driven move of an overdue schedule to Desktop's logical day. [Desktop task creation contract](https://super-productivity.com/docs/reference/api/#task-endpoints)

`archive_task` and `restore_task` use Desktop's native endpoints under the `archive` capability. Verify the parent and its known children are present in the requested location and absent from the original one. A task hidden because its project is archived is distinct from a task in the task archive. Keep default reads active-only and regular writes scoped to active tasks. Use native archive and restore for top-level tasks and report the affected child IDs when available. [Desktop archive and restore](https://super-productivity.com/docs/reference/api/#task-endpoints)

Desktop v20.2.0 clears its local timer on a native archive event, even when the archived task differs from the task being tracked. Under the shared mutation lock, read Desktop status immediately before a new archive write. Return `409 LOCAL_TIMER_ACTIVE` with `active_task_id` when a local timer is running. If status fails, propagate the read error before dispatching any archive write. A repeat call can verify an already archived task without a write. Restore proceeds through its existing path. The mutation lock serializes bridge writes that share a journal. Status and archive are separate Desktop requests, so a timer started directly in Desktop between the requests can still race the archive. [Upstream timer behavior report](https://github.com/super-productivity/super-productivity/issues/6929)

## Profile storage and agent instructions

Store named profiles and the selected default in `profiles.sqlite3` under the existing per-user config directory. Use typed, versioned profile records and transactional updates. Keep `settings.json` for the current connection bootstrap and credentials. Keep the creation journal and mutation lock shared across profiles connected to the same Desktop. SQLite is the source of truth for preferences. A versioned JSON preset is useful for backup, sharing, and import, with opt-in export of installation-specific project IDs. Exports contain no credentials, task content, or journal entries.

Provide `profile list`, `show`, `import`, `export`, `edit`, and `use` through the CLI. `serve` and `stdio` can select a named profile with `--profile`, then fall back to the stored default. Resolve the effective profile at process startup and document that changes take effect on reconnect. Use an idempotent migration that recognizes existing installations from their pre-existing bridge settings or journal before setup creates those files. Seed the current behavior for those installs; seed a neutral profile for new installs. Document an explicit compatibility preset selection for stateless upgrades that have no persisted marker. Keep the current `--task-only` launch option as a catalog filter for combined work-session tools.

Build MCP instructions from shared workflow guidance and the effective profile. Keep schema and tool descriptions useful on their own because hosts decide how to apply server instructions and expose prompts. Use the named preset's writing rules for drafting, validate note format at the shared workflow boundary, and leave language and terminology to the agent. Preserve the currently accepted behavior of combined work-session calls, including appending a recap to existing notes, while applying profile language guidance to drafted text. Use `null` or omission to preserve existing notes on an update, `""` to clear notes in Markdown mode, and the current non-empty checklist rules in checklist mode. [MCP server instructions](https://blog.modelcontextprotocol.io/posts/2025-11-03-using-server-instructions/)

The [Persian checklist preset](../../../sp_bridge/presets/persian-checklist.json) captures the current writing rules and Inbox fallback in a portable example. Capabilities group task writes, timers, planning writes, archive, manual time, and recurrence. The bundled Persian preset enables task writes, timers, and manual time. Other capabilities can be enabled individually. Check guards at the workflow boundary across HTTP and stdio, and advertise only callable MCP tools. Combined operations require every capability they may exercise. Use an empty write-capability list for read-only.

For create retries, preserve existing fingerprint compatibility and check known journal entries before applying newly selected defaults or formatting rules. The create schema allows omitted notes so a known request made under a Markdown profile can replay under a checklist profile. For new top-level creations, save the resolved project separately from the fingerprint of the caller's inputs. Before retrying a pending timer start, verify that the task is still in its original project. For pre-profile requests, use the explicit project or Inbox to recover the original destination.

## Manual time and recurrence

Use `get_day_time` to read the requested bucket from the task and `log_time` and `set_day_time` over Desktop's per-day time routes. Validate calendar dates and integer milliseconds against the native limits. Return the requested day's bucket and task total. Require the saved bucket to account for the added duration or requested replacement total. Active tracking can increase that value before readback. Journal additive writes before dispatch and retain an unknown-outcome record after an ambiguous response. Store confirmed time receipts in the existing SQLite journal so retries can return the original totals. For corrections, use an explicit day total and report ambiguous outcomes so the caller can re-read the day before retrying. [Desktop time logging](https://super-productivity.com/docs/reference/api/#task-endpoints)

`get_task` exposes `timeSpentOnDay` as `time_spent_on_day`. `set_task_time_spent` takes `date` and delegates to the same locked, `manual_time`-gated workflow as `set_day_time`. Desktop's authenticated PUT updates only the requested date and recalculates the totals. The bridge checks the active task, distinguishes task archive entries when the active lookup fails, compares with `todayStr` when available, and verifies the returned date bucket. A clear succeeds when the bucket is absent, or Desktop has already accumulated time from a running timer on that day. The bundled Persian preset enables manual time. A one-time profile database migration updates stored copies that match the original preset.

Use the repeat-config endpoints for `list_repeat_rules`, `create_repeat_rule`, `update_repeat_rule`, and `end_repeat_rule`. Pausing and resuming use an explicit update and require Desktop to return the requested pause state. Report version-dependent availability and preserve generated tasks when ending a rule. Journal creation by request ID and store the confirmed rule ID for retries. When the outcome is unknown, direct the caller to the task's recurrence reference and rule list. [Desktop repeat configurations](https://super-productivity.com/docs/reference/api/#repeat-config-endpoints)

## Optional Docker deployment

Compose runs the existing `serve` command with host networking so the container can reach Desktop at `127.0.0.1:3876`. The HTTP server keeps its `127.0.0.1:8765` listener and bearer authentication. On Windows this requires Docker Desktop’s opt-in host networking for Linux containers. Use native stdio for the ordinary local assistant setup. [Docker host networking](https://docs.docker.com/engine/network/drivers/host/) · [Desktop REST API](https://super-productivity.com/docs/reference/api/#3-local-rest-api)

Build a non-editable installation from `uv.lock` and copy its virtual environment into the runtime image. Run as an unprivileged user and mount `/data` as the bridge’s configuration directory. The build context contains the package and dependency files. Compose receives the two tokens at runtime and keeps container profiles and request history in its own named volume.

## Focus Mode

Map Desktop's authenticated `GET /focus` response to typed snake_case fields. The read-only MCP tool and bridge REST route call the same adapter without a mutation lock. Preserve the null timer for a completed work interval, the done timer for a completed break, and zero remaining time for a running Flowtime timer. [Desktop Focus Mode contract](https://github.com/super-productivity/super-productivity/blob/v20.2.0/docs/wiki/3.01-API.md#focus-state-endpoint)

## Project notes

The opt-in `project_notes` capability makes the two read tools discoverable and enables the matching REST routes. Require a project ID for listing and pass it to Desktop as `projectId`. Check that every row belongs to that project before returning the list. Read a note by its ID and verify the returned ID. Desktop's `NOTE_NOT_FOUND` remains a 404, while an unsupported route uses `DESKTOP_FEATURE_UNAVAILABLE`. [Desktop notes contract](https://super-productivity.com/docs/reference/api/#note-endpoints)

## Habits and counters

Map Desktop's authenticated `GET /simple-counters` and `GET /simple-counters/{counter_id}` to read-only `list_simple_counters` and `get_simple_counter`. Normalize `isEnabled` and `countOnDay` to snake case, preserve the native type and units, and include disabled counters. Enforce the opt-in `simple_counters` capability in the shared workflow and check the returned ID on lookup. Separate missing counters from unsupported routes. Verify catalog visibility, values and errors with the simulated Desktop API. [Desktop counter contract](https://super-productivity.com/docs/reference/api/#simple-counter-endpoints)

## Inbox capture

Seed a named `inbox-capture` preset with only `capture_inbox`, and reject combinations of that capability and other permissions during profile validation. Register a limited `create_task` tool that validates a `command` object and an authenticated `POST /tasks` route that validates the same object as its body. Both return the same minimal receipt. Omit other data routes and tools for this profile, including status, projects, existing tasks, and write operations that require task inspection. A capture uses Desktop's literal-title creation with the Inbox project ID. The creation journal stores a capture-specific fingerprint and confirms the original task ID internally. A retry reads that journal only. A mismatched response or an uncertain write leaves the request pending and returns an error without task data. Test captures, rejected fields, repeat safety, profile conflicts, and both MCP and REST surfaces with mocks. [Desktop assistant capture permissions](https://super-productivity.com/docs/reference/api/#assistant-access-mcp)

## Task removal and recurrence

Use archive and restore for reversible task removal. Keep recurrence as a separate operation on an existing task so each write has its own verifiable result.
