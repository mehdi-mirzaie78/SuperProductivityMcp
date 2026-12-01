import argparse
import asyncio
import json
import os
import sqlite3
import sys
import warnings
from getpass import GetPassWarning, getpass
from pathlib import Path
from secrets import token_urlsafe
from tempfile import NamedTemporaryFile
from typing import Any, get_args

import uvicorn
from platformdirs import user_config_path

from . import __version__
from .agent import create_mcp
from .app import Settings, create_app
from .desktop import BridgeError, desktop_session
from .profiles import Capability, Profile, ProfileStore
from .workflow import CreationJournal, Workflow

COMMAND = "super-productivity-mcp"
SERVER_NAME = "super-productivity-work"


def read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (ValueError, UnicodeError):
        raise ValueError(f"Expected a JSON object in {path}.") from None
    if not isinstance(data, dict):
        raise TypeError(f"Expected a JSON object in {path}.")
    return data


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # The temporary file is private on POSIX and inherits the directory ACL on Windows.
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(data, file, indent=2, ensure_ascii=False)
            file.write("\n")
            file.close()
            temporary.replace(path)
        finally:
            file.close()
            temporary.unlink(missing_ok=True)


def write_mcp_config(path: Path, config_dir_override: Path | None) -> None:
    launch_path = Path(sys.argv[0]).resolve()
    if launch_path.name in {COMMAND, f"{COMMAND}.exe"}:
        command, args = str(launch_path), ["stdio"]
    else:
        command, args = sys.executable, ["-m", "sp_bridge.cli", "stdio"]
    entry: dict[str, Any] = {"command": command, "args": args}
    if config_dir_override is not None:
        entry["env"] = {"SP_BRIDGE_CONFIG_DIR": str(config_dir_override)}
    task_entry = {**entry, "args": [*args, "--task-only"]}

    config = read_json(path)
    servers = config.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise TypeError(f"Expected mcpServers to be an object in {path}.")
    if servers.get(SERVER_NAME) == task_entry:
        return
    if SERVER_NAME in servers and servers[SERVER_NAME] != entry:
        raise ValueError(f"An entry named {SERVER_NAME} already exists in {path}. Rename it or choose another file.")
    servers[SERVER_NAME] = task_entry
    write_json(path, config)


def saved_token(data: dict[str, Any], key: str) -> str:
    value = data.get(key, "")
    if not isinstance(value, str):
        raise TypeError(f"The saved {key} must be a string. Check settings.json.")
    return value


def prompt_for_token(existing_token: str) -> str:
    print("In Super Productivity Desktop, open Settings > Misc > Enable local REST API.", file=sys.stderr)
    prompt = "Desktop REST access token"
    if existing_token:
        prompt += " (Enter to keep the saved token)"
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            provided = getpass(f"{prompt}: ").strip()
    except GetPassWarning:
        raise ValueError("Hidden token input is unavailable. Set SP_API_TOKEN and rerun setup.") from None
    return provided or existing_token


async def check_connection(settings: Settings) -> None:
    async with desktop_session(settings.desktop_token) as desktop:
        await desktop.status()


async def serve_stdio(settings: Settings, *, task_only: bool) -> None:
    assert settings.profile is not None
    journal = CreationJournal(settings.journal_path)
    async with desktop_session(settings.desktop_token) as desktop:
        workflow = Workflow(desktop, journal, settings.profile)
        await create_mcp(lambda: workflow, settings.profile, task_only=task_only).run_stdio_async()


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=COMMAND, description="Connect a local assistant to Super Productivity Desktop.")
    parser.add_argument("--version", action="version", version=f"{COMMAND} {__version__}")
    commands = parser.add_subparsers(dest="mode")
    serve = commands.add_parser("serve", help="Check Desktop and serve local FastAPI and MCP HTTP (default).")
    serve.add_argument("--port", default=8765, type=int, help="Loopback port (default 8765).")
    serve.add_argument("--profile", help="Override the selected profile for this server.")
    setup = commands.add_parser("setup", help="Connect Desktop and save settings for later runs.")
    setup.add_argument("--mcp-json", type=Path, metavar="PATH", help="Add an agent entry to this JSON file.")
    commands.add_parser("check", help="Check the connection to Desktop with a read-only request.")
    stdio = commands.add_parser("stdio", help="Run MCP over stdio for a local assistant.")
    stdio.add_argument("--task-only", action="store_true", help="Expose task tools and timers for existing tasks.")
    stdio.add_argument("--profile", help="Override the selected profile for this server.")
    profile = commands.add_parser("profile", help="Manage local SQLite profiles.")
    actions = profile.add_subparsers(dest="profile_action", required=True)
    actions.add_parser("list", help="List profile names and the selected default.")
    actions.add_parser("show", help="Show a profile or the selected default.").add_argument("name", nargs="?")
    actions.add_parser("use", help="Select the default profile.").add_argument("name")
    importer = actions.add_parser("import", help="Import a versioned JSON preset.")
    importer.add_argument("path", type=Path)
    importer.add_argument("--replace", action="store_true")
    exporter = actions.add_parser("export", help="Export a portable JSON preset.")
    exporter.add_argument("name")
    exporter.add_argument("path", type=Path)
    exporter.add_argument("--include-project-id", action="store_true")
    editor = actions.add_parser("edit", help="Edit preferences on a saved profile.")
    editor.add_argument("name")
    editor.add_argument("--task-language", help="Language code or auto.")
    editor.add_argument("--technical-terms-language", help="Language code or auto.")
    editor.add_argument("--notes-format", choices=("markdown", "checklist"))
    editor.add_argument("--default-project-id", help="Project ID or an empty value to use Inbox.")
    editor.add_argument("--enable", action="append", default=[], choices=get_args(Capability))
    editor.add_argument("--disable", action="append", default=[], choices=get_args(Capability))
    parser.set_defaults(mode="serve", port=8765, mcp_json=None, profile=None)
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    return args


def manage_profile(args: argparse.Namespace, store: ProfileStore) -> None:
    action = args.profile_action
    if action == "list":
        selected = store.load().name
        for name in store.names():
            print(f"{name} (default)" if name == selected else name)
    elif action == "show":
        print(json.dumps(store.load(args.name).model_dump(mode="json"), indent=2))
    elif action == "use":
        store.use(args.name)
    elif action == "import":
        store.save(Profile.model_validate(read_json(args.path)), replace=args.replace)
    elif action == "export":
        path = args.path.expanduser().resolve()
        state_paths = ("settings.json", "profiles.sqlite3", "creations.sqlite3", "creations.lock")
        if any(path == store.path.with_name(name).resolve() for name in state_paths):
            raise ValueError("Choose a separate destination for the exported preset.")
        data = store.load(args.name).model_dump(mode="json")
        if not args.include_project_id:
            data["default_project_id"] = None
        write_json(path, data)
    else:
        def edit(profile: Profile) -> Profile:
            data = profile.model_dump()
            for field_name in ("task_language", "technical_terms_language", "notes_format", "default_project_id"):
                value = getattr(args, field_name)
                if value is not None:
                    data[field_name] = None if value == "" or (field_name.endswith("language") and value == "auto") else value
            enabled = dict.fromkeys((*profile.enabled_capabilities, *args.enable))
            data["enabled_capabilities"] = [name for name in enabled if name not in args.disable]
            return Profile.model_validate(data)

        store.edit(args.name, edit)


def run(args: argparse.Namespace) -> None:
    override = os.environ.get("SP_BRIDGE_CONFIG_DIR")
    config_dir_override = Path(override).expanduser().resolve() if override else None
    config_dir = config_dir_override or user_config_path(COMMAND, appauthor=False)
    settings_path = config_dir / "settings.json"
    journal_path = config_dir / "creations.sqlite3"
    if args.mode == "profile":
        manage_profile(args, ProfileStore(config_dir, legacy=settings_path.exists() or journal_path.exists()))
        return
    saved = read_json(settings_path)
    environment_desktop = os.environ.get("SP_API_TOKEN", "").strip()
    environment_bridge = os.environ.get("SP_BRIDGE_TOKEN", "").strip()
    stored_desktop = saved_token(saved, "desktop_token")
    stored_bridge = saved_token(saved, "bridge_token")
    desktop_token = environment_desktop or stored_desktop
    interactive = args.mode != "stdio" and sys.stdin.isatty()
    prompted = interactive and not environment_desktop and (args.mode == "setup" or not desktop_token)
    if prompted:
        desktop_token = prompt_for_token(stored_desktop)
    if not desktop_token:
        raise ValueError(f"Run '{COMMAND} setup' in a terminal or set SP_API_TOKEN to the desktop REST token.")

    profile = None
    if args.mode != "check":
        store = ProfileStore(config_dir, legacy=settings_path.exists() or journal_path.exists())
        profile = store.load(args.profile)
    settings = Settings(desktop_token, environment_bridge or stored_bridge or token_urlsafe(32), journal_path, profile)
    if args.mode == "stdio":
        asyncio.run(serve_stdio(settings, task_only=args.task_only))
        return

    asyncio.run(check_connection(settings))
    print("Connected to Super Productivity Desktop.")
    if prompted or args.mode == "setup":
        saved["desktop_token"] = settings.desktop_token
    if not environment_bridge and (prompted or args.mode in {"setup", "serve"}):
        saved["bridge_token"] = settings.bridge_token
    if prompted or args.mode == "setup" or (args.mode == "serve" and not stored_bridge and not environment_bridge):
        write_json(settings_path, saved)
        print(f"Settings saved to {settings_path}.")

    mcp_json = args.mcp_json
    if mcp_json is None and interactive and (args.mode == "setup" or (args.mode == "serve" and prompted)):
        chosen_path = input("MCP client config path (Enter to skip): ").strip()
        if chosen_path:
            mcp_json = Path(chosen_path)
    if mcp_json is not None:
        mcp_json = mcp_json.expanduser().resolve()
        if mcp_json == settings_path.resolve():
            raise ValueError("Choose a separate file for the MCP client configuration.")
        write_mcp_config(mcp_json, config_dir_override)
        print(f"MCP client configuration saved to {mcp_json}.")

    if args.mode == "serve":
        print(f"Starting HTTP MCP at http://127.0.0.1:{args.port}/mcp.", flush=True)
        uvicorn.run(create_app(settings), host="127.0.0.1", port=args.port, proxy_headers=False, access_log=False)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        run(args)
    except BridgeError as error:
        print(error.detail.message, file=sys.stderr)
        if error.detail.code == "DESKTOP_AUTH_FAILED":
            print(f"Run '{COMMAND} setup' to update the saved token.", file=sys.stderr)
        return 1
    except (TypeError, ValueError, OSError, sqlite3.Error) as error:
        print(f"{COMMAND}: {error}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
