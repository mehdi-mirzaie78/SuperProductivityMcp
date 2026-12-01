import sqlite3
from collections.abc import Callable
from contextlib import closing
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .models import Identifier, Notes, Title

Capability = Literal[
    "tasks_write", "timers", "planning_write", "archive", "manual_time", "recurrence",
    "project_notes", "simple_counters", "capture_inbox",
]
Language = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z]{2,8}(-[a-zA-Z0-9]{2,8})*$")]


class Example(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    title: Title
    notes: Notes


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: Literal[1] = 1
    name: Identifier
    task_language: Language | None = None
    technical_terms_language: Language | None = None
    notes_format: Literal["markdown", "checklist"] = "markdown"
    default_project_id: Identifier | None = None
    enabled_capabilities: tuple[Capability, ...] = ("tasks_write", "timers", "planning_write")
    drafting_guidance: tuple[str, ...] = Field(default=(), max_length=16)
    example: Example | None = None

    @model_validator(mode="after")
    def validate_capture_permissions(self) -> Self:
        if self.allows("capture_inbox") and self.enabled_capabilities != ("capture_inbox",):
            raise ValueError("Use capture_inbox on its own. Inbox capture cannot grant other capabilities.")
        return self

    def allows(self, *capabilities: Capability) -> bool:
        return all(capability in self.enabled_capabilities for capability in capabilities)


def persian_checklist() -> Profile:
    preset = files("sp_bridge").joinpath("presets", "persian-checklist.json")
    return Profile.model_validate_json(preset.read_text(encoding="utf-8"))


class ProfileStore:
    def __init__(self, directory: Path, *, legacy: bool) -> None:
        self.path = directory / "profiles.sqlite3"
        directory.mkdir(parents=True, exist_ok=True)
        default = Profile(name="default")
        preset = persian_checklist()
        capture = Profile(name="inbox-capture", enabled_capabilities=("capture_inbox",))
        initial = preset if legacy else default
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS profiles (name TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS selection (id INTEGER PRIMARY KEY CHECK(id = 1), name TEXT NOT NULL)")
            for profile in (default, preset, capture):
                db.execute("INSERT OR IGNORE INTO profiles VALUES (?, ?)", (profile.name, profile.model_dump_json()))
            db.execute("INSERT OR IGNORE INTO selection VALUES (1, ?)", (initial.name,))
            if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                # Upgrade the original preset once and retain customized profiles.
                previous = preset.model_copy(update={"enabled_capabilities": ("tasks_write", "timers")})
                db.execute(
                    "UPDATE profiles SET data = ? WHERE name = ? AND data = ?",
                    (preset.model_dump_json(), preset.name, previous.model_dump_json()),
                )
                db.execute("PRAGMA user_version = 1")

    def names(self) -> list[str]:
        with closing(sqlite3.connect(self.path)) as db:
            return [row[0] for row in db.execute("SELECT name FROM profiles ORDER BY name")]

    def load(self, name: str | None = None) -> Profile:
        with closing(sqlite3.connect(self.path)) as db:
            return self._load(db, name)

    @staticmethod
    def _load(db: sqlite3.Connection, name: str | None) -> Profile:
        if name is None:
            row = db.execute("SELECT data FROM profiles JOIN selection USING (name) WHERE selection.id = 1").fetchone()
        else:
            row = db.execute("SELECT data FROM profiles WHERE name = ?", (name,)).fetchone()
        if row is None:
            raise ValueError(f"Unknown profile: {name!r}" if name is not None else "The selected profile is missing.")
        return Profile.model_validate_json(row[0])

    def save(self, profile: Profile, *, replace: bool) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            result = db.execute("INSERT OR IGNORE INTO profiles VALUES (?, ?)", (profile.name, profile.model_dump_json()))
            if not result.rowcount:
                if not replace:
                    raise ValueError(f"Profile {profile.name!r} already exists. Use --replace to import over it.")
                db.execute("UPDATE profiles SET data = ? WHERE name = ?", (profile.model_dump_json(), profile.name))

    def edit(self, name: str, change: Callable[[Profile], Profile]) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            profile = change(self._load(db, name))
            db.execute("UPDATE profiles SET data = ? WHERE name = ?", (profile.model_dump_json(), name))

    def use(self, name: str) -> None:
        self.load(name)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE selection SET name = ? WHERE id = 1", (name,))
