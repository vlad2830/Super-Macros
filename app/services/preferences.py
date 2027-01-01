from copy import deepcopy
import json
from pathlib import Path

from app.core.events import PlaybackOptions
from app.core.hotkeys import DEFAULTS, bindings
from app.storage.transfer import atomic_write

DEFAULT = {
    "theme": "dark", "accent": "#8d7aff", "language": "ru", "keyboard": True, "mouse": True,
    "moves": True, "raw_mouse": False, "mouse_interval": 0, "exclusions": "", "hotkeys": DEFAULTS,
    "tray": True, "notifications": True, "overlay": True, "backups": True,
    "data": "", "privacy_seen": False,
    "playback": {"speed": 1.0, "repeats": 1, "lead_ms": 800, "gap_ms": 250, "relative": False},
}


def load(path):
    values = deepcopy(DEFAULT)
    if path.exists():
        supplied = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(supplied, dict):
            raise ValueError("Invalid settings file")
        for key, default in DEFAULT.items():
            value = supplied.get(key, default)
            if type(value) is type(default):
                values[key] = value
        bindings(values["hotkeys"])
        PlaybackOptions(**values["playback"])
    return values


def save(path, values):
    atomic_write(path, json.dumps(values, ensure_ascii=False, indent=2).encode("utf-8"))


def database_path(root: Path, settings):
    directory = Path(settings["data"]).expanduser() if settings["data"] else root
    return (directory / "macros.sqlite3").resolve()
