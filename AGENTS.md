# Repository Guidelines

## Project Structure

- `sp_bridge/` contains the Python bridge. `agent.py` registers MCP tools, `app.py` exposes FastAPI routes, and `cli.py` handles local setup and launch.
- `workflow.py` coordinates task and timer operations, including locking and request deduplication. `desktop.py` calls the Super Productivity Desktop API, and `models.py` validates inputs and responses.
- `tests/` contains CLI, REST, and MCP integration tests. `.kiro/specs/work-session-mcp/` holds the requirements, design, and implementation checklist.

## Build, Test, and Run

Use Python 3.11 or later and run these commands from the repository root.

- `uv sync --locked` installs dependencies from `uv.lock`.
- `uv run --locked python -m unittest discover -s tests -v` runs the test suite.
- `uvx ruff check --extend-select I,TRY004 sp_bridge tests` checks lint, import order, and exception types.
- `uvx ty check --python .venv sp_bridge tests` checks types in the project environment.
- `uv run --locked super-productivity-mcp` starts FastAPI and HTTP MCP. Run the CLI with `setup` to configure credentials and `check` to verify the Desktop connection. Use `stdio --task-only` for a local MCP client.
- `uv build` builds the source distribution and wheel.

## Coding Style and Tests

Use four spaces, `snake_case` for Python functions and fields, and `PascalCase` for classes. Put Desktop API field aliases in the models and share workflow logic across REST and MCP. Follow `test_*.py` and `test_*` naming with `unittest`. Use the simulated Desktop API and temporary SQLite journal for tests. Cover regressions at the public entry point, including conflicts and retries when relevant.

## Commits and Pull Requests

Write short, imperative commit subjects such as `Expose task-specific MCP timer controls`. In the PR, summarize the behavior change, list the checks run, and link the relevant issue or Kiro spec when available. Update the spec and README when a public workflow changes. Keep tokens and local settings out of Git. Use `.env.example` for configuration placeholders.
