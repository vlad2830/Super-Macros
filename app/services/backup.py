from datetime import datetime
import os
from pathlib import Path
import sqlite3
from uuid import uuid4


def snapshot(source, target, *, replace=False):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        origin = sqlite3.connect(Path(source).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            destination = sqlite3.connect(temp)
            try:
                origin.backup(destination)
            finally:
                destination.close()
        finally:
            origin.close()
        if replace:
            os.replace(temp, target)
        else:
            os.rename(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def daily_backup(path):
    folder = Path(path).parent / "backups"
    target = folder / f"super-macros-{datetime.now():%Y-%m-%d}.sqlite3"
    if not target.exists():
        snapshot(path, target)
        for old in sorted(folder.glob("super-macros-????-??-??.sqlite3"), reverse=True)[10:]:
            old.unlink()
