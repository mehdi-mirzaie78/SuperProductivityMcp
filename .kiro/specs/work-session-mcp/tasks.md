# Implementation tasks

- [x] **1.** Implement desktop API access and task, project and status contracts. Covers 1.1–1.3, 3.4, 4.3. Verify upstream request shapes, auth and output projections.
- [x] **2.** Implement shared start, pause, update and finish workflows, with request ID recovery. Depends on 1. Covers 2.1–2.3, 3.2–3.4, 4.1–4.2. Verify native timer calls, preserved notes, conflicts and partial failures.
- [x] **3.** Serve authenticated FastAPI and MCP entry points and include the assistant workflow prompt. Depends on 1–2. Covers 3.1, 4.3. Verify real requests through both entry points against a simulated upstream.
- [x] **4.** Document Windows setup, assistant configuration, the existing integration options and how to verify browser sync. Depends on 3. Covers 4.4.
- [ ] **5.** Open the live test task in the synced browser profile and verify its title, notes and zero tracked time. Depends on 10.
- [x] **6.** Package the console entry point and implement interactive setup, persistent settings, and a read-only check. Covers 5.1–5.2 and 5.4. Verify use from an unrelated directory.
- [x] **7.** Expose the shared MCP catalog over stdio and generate a token-free config entry with cross-process mutation locking. Depends on 6. Covers 5.3 and 5.5. Verify client discovery and that an existing MCP config keeps its other entries.
- [x] **8.** Document installing and operating the CLI, connecting agents, and the SuperSync account check. Depends on 6–7. Covers 5.4.
- [x] **9.** Implement timer-free task creation, retry handling, and guidance for polishing an existing task. Covers 6.1–6.3. Verify exact field persistence and no timer writes in simulation.
- [x] **10.** Add task-only stdio, configure Codex and Hermes Agent, and verify the registered tool catalog. Covers 6.4. Exercise a single live Inbox task through create, search, read and polish.
- [x] **11.** Enforce checklist descriptions and teach the same rules to both agents. Covers 7.1–7.3. Verified Persian text, checked items, links, validation errors, and title-only edits of tasks with older notes. The installed task-only MCP and Hermes both exposed the updated rules.
- [x] **12.** Require Persian titles and checklist prose with English technical terminology in the shared agent instructions. Covers 7.4. Verified the instructions in task-only MCP, the tool descriptions in Hermes, and mixed Persian and English notes round-trip.
- [x] **13.** Add explicit completion and reopening with verified saved state and native timer behavior. Covers 8.1–8.2. Verified tool discovery in Codex and Hermes and simulated transitions, retries, and timer preservation.
- [x] **14.** Create direct child tasks with inherited projects, parent validation, and request ID recovery. Covers 8.3–8.5. Verified the relationship through `get_task`, including reuse across restarts, unknown creation outcomes, and invalid-parent cases against the simulator.
- [x] **15.** Add direct start and stop tools to the task-only MCP catalog. Covers 9.1–9.3. Codex and Hermes discovered both tools. The simulator verified saved timer state, same-task no-ops, local and SuperSync conflicts, and unconfirmed writes.

The tests cover the v20.2 desktop contract simulation, CLI setup, and MCP discovery. Previous smoke tests verified the installed command outside the checkout, saved-token reuse, generated config, and the Uvicorn listener. The live task-only test verified creation, retry reuse, search, full notes retrieval, and title and notes polishing on one open Inbox task. Desktop reported zero tracked time on the task and the same timer state before and after. Chrome did not expose a targetable app window, so browser readback remains open.
