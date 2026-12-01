# Repository Guidelines

## Project Structure

- `sp_bridge/cli.py` handles setup and launch. `agent.py` registers MCP tools, and `app.py` exposes FastAPI routes in the same package.
- `sp_bridge/workflow.py` coordinates mutations, locking, and safe retries. `desktop.py` calls the Desktop API, `models.py` validates inputs and responses, and `profiles.py` stores profiles in SQLite. Bundled presets live in `sp_bridge/presets/`.
- `tests/` contains CLI, REST, and MCP integration tests. `.kiro/specs/work-session-mcp/` holds requirements, design, and implementation tasks. The [README](README.md#quick-start-on-windows) covers user setup.

## Build, Test, and Run

Use Python 3.11 or later and run these commands from the repository root.

- `uv sync --locked` installs dependencies from `uv.lock`.
- `uv run --locked python -m unittest discover -s tests -v` runs the test suite.
- `uvx ruff check --extend-select I,TRY004 sp_bridge tests` checks lint, import order, and exception types.
- `uvx ty check --python .venv sp_bridge tests` checks types in the project environment.
- `uv run --locked super-productivity-mcp serve` starts FastAPI and HTTP MCP. Follow the README for Desktop credentials and stdio client setup.
- `uv build` builds the source distribution and wheel.

## Coding Style and Tests

Use four spaces, `snake_case` for Python functions and fields, and `PascalCase` for classes. Put Desktop API field aliases in the models and share workflow logic across REST and MCP. Use `unittest` with `test_*.py` files and `test_*` methods. Run regression tests through the public CLI, REST, or MCP entry point with the simulated Desktop API and temporary SQLite state. Cover conflicts and retries where relevant.

## Commits and Pull Requests

Write short, imperative commit subjects such as `Expose task-specific MCP timer controls`. In the PR, summarize the behavior change, list the checks run, and link the relevant issue or Kiro spec when available. Update the spec and README when a public workflow or setup command changes. Keep tokens, generated client configs, and local SQLite files out of Git. Use `.env.example` for configuration placeholders.
