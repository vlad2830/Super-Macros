from dataclasses import asdict
import json
import os
from pathlib import Path
from uuid import uuid4

from app.core.events import Event, PlaybackOptions, validate_sequence
from .repository import COLORS

LIMIT = 256 * 1024 * 1024


def document(repository, ids):
    macros = []
    for identifier in ids:
        macro = repository.macro(identifier)
        macros.append({
            "name": macro.name, "description": macro.description, "tags": macro.tags,
            "color": macro.color, "favorite": bool(macro.favorite), "hotkey": macro.hotkey,
            "options": asdict(macro.options), "events": [event.to_dict() for event in repository.events(identifier)],
        })
    return {"format": "super-macros", "version": 1, "macros": macros}


def parse_document(raw):
    if len(raw) > LIMIT:
        raise ValueError("Macro document exceeds 256 MiB")
    payload = json.loads(raw)
    if (not isinstance(payload, dict) or payload.get("format") != "super-macros"
            or payload.get("version") != 1 or not isinstance(payload.get("macros"), list)):
        raise ValueError("Unsupported Super-Macros document")
    result = []
    for macro in payload["macros"]:
        if not isinstance(macro, dict) or not isinstance(macro.get("events"), list):
            raise ValueError("Invalid macro document")
        fields = {}
        for key in ("name", "description", "tags", "color", "hotkey"):
            value = macro.get(key, "")
            if not isinstance(value, str) or len(value) > 32768:
                raise ValueError(f"Invalid macro field: {key}")
            fields[key] = value
        if not fields["name"].strip() or len(fields["name"].strip()) > 160 or fields["color"] not in COLORS:
            raise ValueError("Invalid macro name or color")
        fields["favorite"] = macro.get("favorite", False)
        if type(fields["favorite"]) is not bool:
            raise ValueError("Invalid favorite flag")
        try:
            fields["options"] = PlaybackOptions(**macro.get("options", {}))
            fields["events"] = [Event(**event) for event in macro["events"]]
        except TypeError as exc:
            raise ValueError("Invalid options or events") from exc
        validate_sequence(fields["events"])
        result.append(fields)
    return result


def import_file(path):
    with Path(path).open("rb") as source:
        return parse_document(source.read(LIMIT + 1))


def atomic_write(path, data):
    path = Path(path)
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temp.open("xb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def export_file(path, data):
    atomic_write(path, json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
