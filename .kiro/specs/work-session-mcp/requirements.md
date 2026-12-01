# Super Productivity work sessions

## Scope and assumptions

The assistant starts work from a short instruction and closes it with a title and notes drafted from the conversation. The first version assumes the user can run Super Productivity Desktop alongside the browser app and configure both to use the same sync account or provider. The assistant supplies written content and asks for missing facts. Super Productivity owns task storage and native time tracking.

## 1. Find and select work

As a user, I want the assistant to identify the intended task or project before it makes a change.

- **1.1** The bridge SHALL search active tasks by title, return stable IDs, and fetch details for a task by its ID.
- **1.2** The bridge SHALL list projects available for assignment. The assistant SHALL ask the user to choose if the intended task or project is ambiguous.
- **1.3** The bridge SHALL report the current desktop task ID and any known SuperSync tracking on another device.

## 2. Start and pause work

As a user, I want one instruction to start tracking an existing task or create a new task and begin tracking it.

- **2.1** WHEN provided an existing task ID or a provisional title and request ID, the bridge SHALL start the native timer and return the task ID and verified tracking state. A new task SHALL default to the Inbox unless an explicit project ID is supplied.
- **2.2** IF a different task is tracked on the desktop or another device is known to be tracking, THEN the bridge SHALL report a conflict before creating or starting work. WHEN the selected task already tracks locally, the bridge SHALL report it as running without restarting it.
- **2.3** WHEN a pause names the locally tracked task ID, the bridge SHALL stop its native timer and report the resulting state. Pausing an already stopped task SHALL be harmless. A pause targeting a different or remotely tracked task SHALL leave the running timer alone and report a conflict.

## 3. Edit and finish work

As a user, I want the assistant to produce a useful work log from what I actually did.

- **3.1** The assistant SHALL draft a specific final title and notes based on facts the user supplied or work the assistant observed. It SHALL ask for missing facts that affect the record.
- **3.2** WHEN asked to edit a task, the bridge SHALL change only the supplied title or checklist notes.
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

- **6.1** WHEN an agent supplies a title, checklist notes, an optional project ID and a request ID, the bridge SHALL create an open task and return its ID. It SHALL use the Inbox by default and leave timer state untouched, including while another task is tracked.
- **6.2** The bridge SHALL reuse the creation journal to recover a retried create request. A request ID used for `create_task` SHALL remain distinct from a request for `start_work`.
- **6.3** WHEN the user asks to polish a specific task, the assistant SHALL search for that task, read its full notes, resolve ambiguous matches with the user and update the requested fields using the selected task ID. The assistant SHALL preserve facts, links and checklist state unless the user asks to change them.
- **6.4** A task-only stdio server SHALL expose task search, detail, project selection, creation, editing, explicit completion and timer controls for an existing task. Set up Codex and Hermes Agent with this catalog.

## 7. Use checklists in task descriptions

- **7.1** WHEN a task is created or its description is replaced through the task tools, the bridge SHALL require at least one Markdown checklist item. Each nonblank line SHALL begin with `- [ ] ` or `- [x] ` and contain item text. Invalid descriptions SHALL be rejected before any upstream write.
- **7.2** WHEN the assistant drafts or polishes notes, it SHALL write one actionable item per checkbox. It SHALL default new work to unchecked and preserve verified completion and relevant links during a rewrite.
- **7.3** The task tools SHALL continue to read existing free-form notes and allow title-only edits of those tasks.
- **7.4** WHEN the assistant drafts or polishes task text, it SHALL write titles and checklist items in Persian regardless of the brief's language. Technical terms and acronyms SHALL remain in English. Literal identifiers, commands, filenames, and URLs SHALL retain their spelling and case.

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
