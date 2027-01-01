from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
import json
from pathlib import Path
import sqlite3
from time import time_ns

from app.core.events import Event, PlaybackOptions, validate_sequence

EVENT_FIELDS = Event.field_names()
OPTION_FIELDS = tuple(field.name for field in fields(PlaybackOptions))
COLORS = ("", "#8d7aff", "#44c8ac", "#efab61", "#f277a3", "#64a6fa", "#ee7672")


def encode_events(events):
    if any(left.t_ns > right.t_ns for left, right in zip(events, events[1:])):
        raise ValueError("Event timestamps must be in ascending order")
    return json.dumps(
        [[e.t_ns, e.kind, e.code, e.scan, e.extended, e.x, e.y, e.dx, e.dy]
         + ([e.text, True] if e.at_cursor else [e.text] if e.kind == "text" else []) for e in events],
        separators=(",", ":"),
    )


def decode_events(raw):
    events = [Event(*row) for row in json.loads(raw)]
    validate_sequence(events)
    return events


def encode_options(options):
    return json.dumps(asdict(options), separators=(",", ":"))


@dataclass(frozen=True, slots=True)
class Macro:
    id: int
    name: str
    folder: int | None
    description: str
    tags: str
    color: str
    favorite: bool
    hotkey: str
    created: int
    played: int | None
    deleted: int | None
    duration: int
    count: int
    options: PlaybackOptions

    @classmethod
    def from_row(cls, row):
        values = dict(row)
        values["options"] = PlaybackOptions(**json.loads(values["options"]))
        return cls(**values)


SCHEMA = """
CREATE TABLE IF NOT EXISTS folders (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL,
    parent INTEGER REFERENCES folders(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS folder_name ON folders(ifnull(parent, -1), name COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS macros (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, folder INTEGER REFERENCES folders(id),
    description TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '',
    color TEXT NOT NULL DEFAULT '', favorite INTEGER NOT NULL DEFAULT 0,
    hotkey TEXT NOT NULL DEFAULT '', created INTEGER NOT NULL, played INTEGER,
    deleted INTEGER, duration INTEGER NOT NULL, count INTEGER NOT NULL, options TEXT NOT NULL,
    events TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS macro_folder ON macros(folder, deleted);
CREATE INDEX IF NOT EXISTS macro_recent ON macros(played, created);
CREATE TABLE IF NOT EXISTS recovered (journal TEXT PRIMARY KEY, macro INTEGER NOT NULL);
"""
SUMMARY = ", ".join(field.name for field in fields(Macro))


class Repository:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    @contextmanager
    def transaction(self):
        with self.db:
            yield

    def folders(self):
        return list(self.db.execute("SELECT id, name, parent FROM folders ORDER BY name COLLATE NOCASE"))

    def folder(self, name, parent=None, folder_id=None):
        name = self._name(name)
        if folder_id is not None:
            self.db.execute("UPDATE folders SET name=? WHERE id=?", (name, folder_id))
            return folder_id
        return self.db.execute("INSERT INTO folders(name, parent) VALUES(?, ?)", (name, parent)).lastrowid

    def move_folder(self, folder, parent):
        chain = parent
        while chain is not None:
            if chain == folder:
                raise ValueError("A folder cannot be moved inside itself")
            row = self.db.execute("SELECT parent FROM folders WHERE id=?", (chain,)).fetchone()
            if row is None:
                raise ValueError("Folder does not exist")
            chain = row[0]
        self.db.execute("UPDATE folders SET parent=? WHERE id=?", (parent, folder))

    def remove_folder(self, folder):
        row = self.db.execute("SELECT parent FROM folders WHERE id=?", (folder,)).fetchone()
        if row is None:
            return
        parent = row["parent"]
        self.db.execute("UPDATE folders SET parent=? WHERE parent=?", (parent, folder))
        self.db.execute("UPDATE macros SET folder=? WHERE folder=?", (parent, folder))
        self.db.execute("DELETE FROM folders WHERE id=?", (folder,))

    @staticmethod
    def _name(name):
        name = name.strip()
        if not name or len(name) > 160:
            raise ValueError("Name must contain 1–160 characters")
        return name

    def create(self, name, events=(), folder=None, options=None, description="", tags="", color="",
               favorite=False, hotkey="", journal=None):
        if color not in COLORS:
            raise ValueError("Unknown color")
        name = self._name(name)
        if journal:
            saved = self.db.execute("SELECT macro FROM recovered WHERE journal=?", (journal,)).fetchone()
            if saved is not None:
                return saved[0]
        cursor = self.db.execute(
            """INSERT INTO macros(name, folder, options, description, tags, color, favorite, hotkey,
                                   created, duration, count, events) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (name, folder, encode_options(options or PlaybackOptions()), description, tags, color,
             favorite, hotkey, time_ns(), events[-1].t_ns if events else 0, len(events), encode_events(events)),
        )
        if journal:
            self.db.execute("INSERT INTO recovered VALUES(?,?)", (journal, cursor.lastrowid))
        return cursor.lastrowid

    def is_recovered(self, journal):
        return bool(self.db.execute("SELECT 1 FROM recovered WHERE journal=?", (journal,)).fetchone())

    def macro(self, macro_id):
        row = self.db.execute(f"SELECT {SUMMARY} FROM macros WHERE id=?", (macro_id,)).fetchone()
        return Macro.from_row(row) if row else None

    def events(self, macro_id):
        return self._events(self.db, macro_id)

    @classmethod
    def read_events(cls, path, macro_id):
        connection = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            return cls._events(connection, macro_id)
        finally:
            connection.close()

    @staticmethod
    def _events(db, macro_id):
        row = db.execute("SELECT events FROM macros WHERE id=?", (macro_id,)).fetchone()
        if row is None:
            raise ValueError("Macro does not exist")
        return decode_events(row[0])

    def list(self, section="all", query="", sort="new", folder=None):
        orders = {"new": "created DESC", "name": "name COLLATE NOCASE", "duration": "duration DESC",
                  "events": "count DESC", "recent": "max(ifnull(played,0),created) DESC"}
        condition = "deleted IS NOT NULL" if section == "trash" else "deleted IS NULL"
        params = ()
        if section == "favorites":
            condition += " AND favorite=1"
        elif section == "recent":
            condition += " AND max(ifnull(played,0),created)>=?"
            params += (time_ns() - 30 * 86400 * 10**9,)
            if sort == "new":
                sort = "recent"
        elif section == "folder":
            condition += " AND folder=?"
            params += (folder,)
        elif section == "folders":
            condition += " AND folder IS NULL"
        items = [Macro.from_row(row) for row in self.db.execute(
            f"SELECT {SUMMARY} FROM macros WHERE {condition} ORDER BY {orders[sort]}, id DESC", params
        )]
        terms = query.casefold().split()
        if not terms:
            return items
        return [item for item in items if all(
            term in f"{item.name} {item.tags} {item.description} {item.hotkey}".casefold() for term in terms
        )]

    def update(self, macro_id, **changes):
        names = {"name", "folder", "options", "description", "tags", "favorite", "color", "hotkey", "played", "deleted"}
        if not changes or not changes.keys() <= names:
            raise ValueError("Invalid macro fields")
        if "name" in changes:
            changes["name"] = self._name(changes["name"])
        if "color" in changes and changes["color"] not in COLORS:
            raise ValueError("Unknown color")
        if "options" in changes:
            changes["options"] = encode_options(changes["options"])
        self.db.execute(
            f"UPDATE macros SET {', '.join(name + '=?' for name in changes)} WHERE id=?",
            (*changes.values(), macro_id),
        )

    def save_events(self, macro_id, events):
        self.db.execute("UPDATE macros SET events=?, count=?, duration=? WHERE id=?", (
            encode_events(events), len(events), events[-1].t_ns if events else 0, macro_id,
        ))

    def duplicate(self, macro_id, name):
        name = self._name(name)
        return self.db.execute(
            """INSERT INTO macros(name, folder, description, tags, color, favorite, created, duration, count, options, events)
               SELECT ?, folder, description, tags, color, favorite, ?, duration, count, options, events
               FROM macros WHERE id=? AND deleted IS NULL""", (name, time_ns(), macro_id),
        ).lastrowid

    def delete(self, macro_id):
        self.db.execute("DELETE FROM macros WHERE id=? AND deleted IS NOT NULL", (macro_id,))

    def hotkeys(self):
        return {f"macro:{row['id']}": row["hotkey"] for row in self.db.execute(
            "SELECT id, hotkey FROM macros WHERE deleted IS NULL AND hotkey<>''"
        )}
