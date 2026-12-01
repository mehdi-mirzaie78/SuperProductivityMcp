# Super Productivity work sessions

## Scope and assumptions

The assistant starts work from a short instruction and closes it with a title and notes drafted from the conversation. The first version assumes the user can run Super Productivity Desktop alongside the browser app and configure both to use the same sync account or provider. The assistant supplies written content and asks for missing facts. Super Productivity owns task storage and native time tracking.

## 1. Find and select work

As a user, I want the assistant to identify the intended task or project before it makes a change.

- **1.1** The bridge SHALL search active tasks by title, return stable IDs, and fetch details for a task by its ID.
- **1.2** The bridge SHALL list projects available for assignment. The assistant SHALL ask the user to choose if the intended task or project is ambiguous.
- **1.3** The bridge SHALL report the current desktop task ID and any known SuperSync tracking on another device.
- **1.4** WHEN `get_task` receives `include_issue_url=true`, the bridge SHALL request the provider link from Desktop and return it as `issue_url` when available. A missing link SHALL leave the task readable. Ordinary task reads SHALL omit the issue lookup and preserve source filtering.

## 2. Start and pause work

As a user, I want one instruction to start tracking an existing task or create a new task and begin tracking it.

- **2.1** WHEN provided an existing task ID or a provisional title and request ID, the bridge SHALL start the native timer and return the task ID and verified tracking state. A new task SHALL use the project selection rules in 11.3.
- **2.2** IF a different task is tracked on the desktop or another device is known to be tracking, THEN the bridge SHALL report a conflict before creating or starting work. WHEN the selected task already tracks locally, the bridge SHALL report it as running without restarting it.
- **2.3** WHEN a pause names the locally tracked task ID, the bridge SHALL stop its native timer and report the resulting state. Pausing an already stopped task SHALL be harmless. A pause targeting a different or remotely tracked task SHALL leave the running timer alone and report a conflict.

## 3. Edit and finish work

As a user, I want the assistant to produce a useful work log from what I actually did.

- **3.1** The assistant SHALL draft a specific final title and notes based on facts the user supplied or work the assistant observed. It SHALL ask for missing facts that affect the record.
- **3.2** WHEN asked to edit a task, the bridge SHALL apply only supplied fields and preserve Desktop's documented side effects.
- **3.3** WHEN asked to finish a selected task with a final title and summary, the bridge SHALL stop its timer if it is tracked locally, preserve existing notes, append the summary once, and mark the task done unless the caller requests it remain open. It SHALL return the updated task, including Super Productivity's recorded duration. Finishing a task tracked on another device SHALL return a conflict if its ID matches or the other device's task ID is unknown.
- **3.4** WHEN a create or update provides a title, the bridge SHALL pass it as literal text after trimming surrounding whitespace.

## 4. Recover and operate locally

- **4.1** WHEN a create-and-start call is retried with the same request ID and input, the bridge SHALL reuse the recorded task ID if known. IF creation may have succeeded and its ID is unknown, THEN the bridge SHALL report the uncertainty and avoid another create with that request ID. Reusing a request ID with different input SHALL return a conflict.
- **4.2** IF an operation fails after a task was created or its timer was stopped, THEN the bridge SHALL return the known task ID and any confirmed progress so the assistant can recover. IF a timer or task write may have succeeded, THEN the bridge SHALL surface that uncertainty.
- **4.3** The bridge SHALL expose a local FastAPI interface and a Streamable HTTP MCP endpoint with a bridge token distinct from the desktop API token. It SHALL use the desktop API's bearer authentication and sanitize upstream failures.
- **4.4** The project SHALL document setup and the conversational workflow, including the role of the running desktop app, how to check sync from the browser, and the limits of the hosted integration.

## 5. Run from any directory

- **5.1** The package SHALL install a `super-productivity-mcp` command that starts the local bridge from any working directory and uses a stable per-user configuration and creation journal.
- **5.2** WHEN connection settings are missing in an interactive run, the CLI SHALL request the desktop REST token without echoing it, check connectivity with a read-only request, and remember the verified configuration for subsequent runs. Environment tokens SHALL override saved values.
- **5.3** WHEN asked to write `mcp.json`, the CLI SHALL add a local stdio entry that launches the installed command and uses the saved configuration. It SHALL preserve existing entries and exclude credential values. A non-interactive host lacking credentials SHALL see setup instructions on stderr.
- **5.4** The CLI SHALL provide a read-only connectivity check and document how to confirm that a disposable tracked task appears in both the user's SuperSync desktop and browser sessions.
- **5.5** The HTTP and stdio entry points SHALL coordinate writes when they share a journal.

## 6. Draft and polish tasks

- **6.1** WHEN an agent supplies a title, notes as required by the profile, an optional project ID and a request ID, the bridge SHALL create an open task and return its ID. It SHALL use the project selection rules in 11.3 and leave timer state untouched, including while another task is tracked.
- **6.2** The bridge SHALL reuse the creation journal to recover a retried create request. A request ID used for `create_task` SHALL remain distinct from a request for `start_work`.
- **6.3** WHEN the user asks to polish a specific task, the assistant SHALL search for that task, read its full notes, resolve ambiguous matches with the user and update the requested fields using the selected task ID. The assistant SHALL preserve facts, links and checklist state unless the user asks to change them.
- **6.4** A task-only stdio server SHALL expose task search, detail and project selection, plus creation, editing, completion and timer controls for existing tasks where the active profile allows them. Set up Codex and Hermes Agent with this catalog.

## 7. Apply task-writing preferences

- **7.1** WHERE the active profile uses checklist notes, the bridge SHALL require at least one Markdown checklist item when creating a task through `create_task` or replacing its description. Each nonblank line SHALL begin with `- [ ] ` or `- [x] ` and contain item text. Invalid descriptions SHALL be rejected before any upstream write.
- **7.2** WHERE the active profile uses checklist notes, the assistant SHALL write one actionable item per checkbox, default new work to unchecked, and preserve verified completion and relevant links during a rewrite.
- **7.3** The task tools SHALL continue to read existing free-form notes and allow title-only edits of those tasks.
- **7.4** WHEN the Persian checklist preset is active, the assistant SHALL write titles and checklist items in Persian regardless of the brief's language. Technical terms and acronyms SHALL remain in English. Literal identifiers, commands, filenames, and URLs SHALL retain their spelling and case.

## 8. Set completion and create child tasks

- **8.1** WHEN the caller supplies a task ID and an explicit `is_done` boolean, the bridge SHALL set that state and return the saved `is_done`. IF the task is already in that state, THEN the bridge SHALL return it without another write.
- **8.2** The bridge SHALL use the native task completion path so marking a task done or reopening it has the same timer behavior as the app's Done button.
- **8.3** WHEN `create_task` receives a valid `parent_task_id`, the bridge SHALL create a direct child through the desktop API, inherit the parent's project, and return the child ID and parent ID. `get_task` on the parent SHALL show the child in `subtask_ids`.
- **8.4** IF the parent is missing, inactive, or itself a child, or both `parent_task_id` and `project_id` are supplied, THEN the bridge SHALL return an error before creating a task.
- **8.5** The bridge SHALL use the existing request journal for child creation. Retrying with the same request ID and inputs SHALL return the same child when the outcome is known. Changing the parent or other creation input under the same ID SHALL return a conflict.

## 9. Start and stop a selected task's timer

- **9.1** WHEN a caller specifies an existing task ID through `start_timer`, the bridge SHALL start that exact task's native timer and return the verified `current_task_id`. WHEN that task is already tracked, the bridge SHALL return the observed status without starting another timer, including when SuperSync identifies the selected task as running on another device.
- **9.2** IF Desktop reports another locally tracked task or SuperSync reports an active timer for a different or unknown task, THEN `start_timer` SHALL return a conflict before sending a write.
- **9.3** WHEN `stop_timer` targets the active local task, the bridge SHALL stop it and return the verified local and remote states. IF Desktop is idle, THEN it SHALL return status without a write. IF a different local task is tracked or the selected timer may be running remotely, THEN it SHALL report a conflict without stopping another timer.

## 10. Plan and organize tasks

- **10.1** The bridge SHALL list tags and allow task search by tag, Today, and source (`active`, `archived`, or `all`). IF a request combines a tag with Today, THEN the bridge SHALL ask for one filter per call. Existing calls SHALL continue to search active tasks by default. The bridge SHALL allow explicit archive-aware reads by task ID.
- **10.2** The bridge SHALL return available planning dates, deadlines, tag IDs, estimates and recurrence references in task results. `get_status` SHALL expose Desktop's logical date when available. The assistant SHALL use that date for relative scheduling or ask for a calendar date when it is unavailable.
- **10.3** WHEN updating a task, the bridge SHALL accept typed project, tag, planned date or time, deadline, and estimate fields. Omitted fields SHALL be left to Desktop's existing state and rules. Clearable fields SHALL accept explicit clear values. Invalid dates, conflicting schedule inputs, and unsupported edits on child tasks SHALL produce actionable errors.
- **10.4** WHEN a move would affect a recurring task series, the bridge SHALL require explicit series-wide intent. The bridge SHALL explain that moving a parent also moves its children. Reparenting SHALL remain outside the Desktop REST workflow.
- **10.5** WHERE task and planning writes are enabled, `create_task` SHALL accept tags, a planned day or time, a deadline day or time, and an estimate in the initial create request. `null` SHALL behave like omission. The bridge SHALL reject tags on a subtask, honor Desktop's deadline scheduling behavior, and retain request ID compatibility for creates without planning fields.

## 11. Store and select reusable profiles

- **11.1** The bridge SHALL persist named profiles and the selected default in local SQLite. Each profile SHALL support an output language, technical terminology preference, note format, default project, and enabled capabilities. The CLI SHALL support listing, showing, importing, exporting, editing and selecting profiles without exposing credentials or task data.
- **11.2** WHEN the bridge starts, it SHALL resolve the explicit launch profile, then the saved default, then the installation's initial preset. Fresh installs SHALL use the brief's language and accept Markdown notes. Existing installs SHALL retain Persian checklist behavior on upgrade until the owner selects a different profile. An unknown explicitly selected profile SHALL fail visibly.
- **11.3** WHEN creating a top-level task, the bridge SHALL use an explicit project ID, then the profile's default project, then Inbox. IF the configured project is unavailable, THEN it SHALL report the configuration error. A child SHALL inherit its parent's project.
- **11.4** The bridge SHALL deliver concise shared usage instructions and guidance for the effective profile. Tool descriptions and write validation SHALL reflect the same profile. Markdown profiles SHALL support optional notes on create and explicit clearing on edit. The checklist profile SHALL preserve current create, edit and legacy-note behavior.
- **11.5** The bridge SHALL enforce disabled capabilities across the callable MCP and REST surfaces. A read-only profile SHALL prevent task, timer, planning, archive, time-log and recurrence writes. Profile changes SHALL preserve the creation journal, and replaying an existing request SHALL preserve its original destination even after profile defaults change.

## 12. Manage archived tasks

- **12.1** WHERE archiving is enabled, the bridge SHALL archive and restore top-level tasks using Desktop's native routes and return the observed state. The assistant SHALL disclose that these operations include children. A child-only request SHALL return an actionable error.
- **12.2** Repeating a completed archive or restore request SHALL be harmless. IF Desktop cannot confirm the resulting state, THEN the bridge SHALL report uncertainty. The bridge SHALL keep existing active-only mutation guards and exclude task deletion from this feature.
- **12.3** IF Desktop reports an active local timer before an archive write, THEN the bridge SHALL return a conflict with the tracked task ID and SHALL leave the archive and timer state untouched. IF the status read fails, THEN the bridge SHALL return the read error before issuing an archive write. An archived task can still be verified without issuing a write. Restore SHALL remain available during tracking. An archive write SHALL remain available when tracking is remote-only.

## 13. Log time and configure recurrence

- **13.1** WHERE manual time logging is enabled, the bridge SHALL read the recorded total for a calendar day, add time to that day, or explicitly set its total. It SHALL return the recorded day and task totals and preserve native timer state. Additive requests SHALL require a request ID. IF the outcome is uncertain, THEN a retry SHALL avoid adding time again and provide recovery guidance.
- **13.2** WHERE recurrence is enabled and supported, the bridge SHALL list repeat configurations and allow creating, changing, pausing, resuming and ending a schedule. Ending recurrence SHALL preserve generated tasks. The bridge SHALL surface unsupported Desktop versions and ambiguous write outcomes without reporting success or blindly replaying a create.
- **13.3** `get_task` SHALL include a date-to-milliseconds map. Where manual time is enabled, `set_task_time_spent` SHALL set the total for the supplied `date` and return the saved date and task totals. Identical calls SHALL be safe to repeat. Zero SHALL remove the date's entry. The bridge SHALL use Desktop's logical date to reject future dates and report a missing or archived task, a parent that requires subtask logging, or an unsupported Desktop version. The operation SHALL preserve other dates and task fields, including the estimate, notes, plan, and completion.
- **13.4** The bundled Persian checklist profile SHALL enable manual time in task-only mode. The bridge SHALL upgrade stored copies of the original preset once and retain customized profiles.

## 14. Run the HTTP bridge in Docker

- **14.1** WHERE Docker host networking can reach Desktop on loopback, the project SHALL provide an optional Linux container that runs the existing HTTP MCP and REST server on the same host as Desktop. The server SHALL use its loopback listener and existing authentication.
- **14.2** The image SHALL install dependencies from `uv.lock` and receive tokens at runtime. The Compose deployment SHALL store profiles and the request journal in a named volume that survives container replacement.

## 15. Read Focus Mode

- **15.1** `get_focus_state` and authenticated `GET /focus` SHALL report the native Focus Mode, cycle, completion flag, and nullable timer. The timer SHALL include work or break, status, overtime, long break, and millisecond fields. The MCP tool SHALL be callable in task-only, full, and read-only profiles. Unsupported routes and malformed payloads SHALL produce distinct errors.

## 16. Read project notes

- **16.1** WHERE the `project_notes` capability is enabled, the bridge SHALL expose read-only `list_notes` for one required project ID and `get_note` for a required note ID. The response SHALL include the note's ID, content, optional project ID, and Today pin state.
- **16.2** The bridge SHALL enforce the capability in MCP and REST, preserve the project filter, and distinguish a missing note from a Desktop version without the notes routes.

## 17. Read habits and counters

As a user, I want to inspect my counters and their history without changing their values.

- **17.1** WHERE `simple_counters` is enabled, the bridge SHALL list counters and retrieve a counter by ID in MCP and REST. Reads SHALL include disabled counters and preserve each counter's ID, title, type, enabled state, and per-day values. Stopwatch values SHALL remain in milliseconds.
- **17.2** The bridge SHALL hide these MCP tools when the capability is disabled and reject their REST calls. It SHALL distinguish a missing counter from an unsupported Desktop route and expose only read operations.

## 18. Capture tasks into the Inbox

As a user, I want an assistant to capture a task without giving it access to existing task data.

- **18.1** WHERE the exclusive `capture_inbox` capability is selected, MCP SHALL expose only `create_task`. Authenticated REST SHALL expose only the matching task-create operation, in addition to bridge liveness and schema. The operation SHALL accept a title, optional notes, and a request ID and SHALL use the Inbox regardless of the profile's default project. Other profiles SHALL retain their existing behavior.
- **18.2** WHEN capture is confirmed, the bridge SHALL return only `{"created": true}`. Repeating the same request with the same ID SHALL use the saved receipt without querying or creating a task. A changed request SHALL return a conflict. IF the outcome is uncertain, the bridge SHALL report uncertainty and hold the request ID to prevent duplicates.

## 19. Keep task removal reversible

- **19.1** The bridge SHALL keep archive and restore as its task removal workflow.
- **19.2** Task creation and recurrence SHALL continue to use the separate `create_task` and `create_repeat_rule` operations.
