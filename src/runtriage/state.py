"""Reading and writing runtriage's own state files (history, index, recurrence).

Writes are atomic: the new content goes to a temporary file that then replaces the old one,
so a killed process or two CI jobs never leave half a file behind. A file that is already
unreadable is moved aside (`<name>.corrupt`) and treated as empty: a damaged history must
not stop a diagnosis, and the broken copy stays for inspection.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable


def atomic_write_text(path: str | Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path: str | Path, default: Any, expect: type = dict,
              note: Callable[[str], None] | None = None) -> Any:
    """The JSON in `path`, or `default` when the file is missing or damaged (moved aside, with a warning)."""
    path = Path(path)
    if not path.exists():
        return default
    note = note or (lambda message: print(message, file=sys.stderr))
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, expect):
            raise ValueError(f"expected a JSON {expect.__name__}, found {type(data).__name__}")
        return data
    except (ValueError, UnicodeDecodeError) as e:
        aside = path.with_name(path.name + ".corrupt")
        try:
            os.replace(path, aside)
            where = f"moved to {aside}"
        except OSError:
            where = "left in place"
        note(f"warning: {path} is not usable ({e}); starting empty ({where}).")
        return default
