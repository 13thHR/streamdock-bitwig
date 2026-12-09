"""Read Moss's assignable-action names from Bitwig's settings file.

Moss keeps its 20 assignable actions (Moss Settings -> Actions) in
Bitwig's global controller settings and never publishes them over OSC —
the protocol only executes /action/{n}. Bitwig persists those settings
in %LOCALAPPDATA%\\Bitwig Studio\\prefs\\<version>.prefs, a tagged
binary format. Each slot stores a category enum ("Action N: Category")
plus one action list per category ("Action N: <Category> Actions"); the
selected action is the current value of the list matching the current
category.

Best effort by design: a missing file or a changed format yields ""
everywhere and the deck falls back to "Action N".
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import List, Optional

# Record tags inside Bitwig's prefs binary:
#   \x13\xde\x08 + len + id     — a setting id ("Action 1: Editing Actions")
#   \x13\xe2\x08 + len + value  — the setting's current enum value
_ID_TAG = re.compile(rb"\x13\xde\x08\x00\x00\x00")
_VAL_TAG = re.compile(rb"\x13\xe2\x08\x00\x00\x00([\x01-\x7f])")
_NUM_ACTIONS = 20
# A value record always follows its id record closely (a few metadata
# bytes); the window bounds the search so records can't bleed into each
# other.
_VALUE_WINDOW = 240


def prefs_dir() -> Path:
    """Bitwig's per-version settings directory (Windows)."""
    local = os.environ.get("LOCALAPPDATA", "")
    return Path(local) / "Bitwig Studio" / "prefs" if local else Path(".")


def _latest_prefs(directory: Path) -> Optional[Path]:
    """The most recently written .prefs file (the running Bitwig's)."""
    try:
        candidates = sorted(directory.glob("*.prefs"),
                            key=lambda p: p.stat().st_mtime,
                            reverse=True)
    except OSError:
        return None
    return candidates[0] if candidates else None


def read_action_names(path: Optional[Path] = None) -> List[str]:
    """The 20 configured action names (index = action number - 1).

    Slots that are unconfigured / unparseable are "" — the caller
    decides the fallback. ``path`` overrides the settings-file search
    (used by the tests)."""
    names: List[str] = [""] * _NUM_ACTIONS
    try:
        prefs = Path(path) if path else _latest_prefs(prefs_dir())
        if prefs is None:
            return names
        data = prefs.read_bytes()
    except OSError:
        return names

    category = {}    # slot -> current category name
    action = {}      # (slot, category) -> current action name
    for m in _ID_TAG.finditer(data):
        off = m.end()
        try:
            n = data[off]
            sid = data[off + 1:off + 1 + n].decode("utf-8", "replace")
        except (IndexError, UnicodeDecodeError):
            continue
        mm = re.match(r"Action (\d+): (.+)$", sid)
        if mm is None:
            continue
        slot = int(mm.group(1))
        if not 1 <= slot <= _NUM_ACTIONS:
            continue
        vm = _VAL_TAG.search(data, off + 1 + n,
                             off + 1 + n + _VALUE_WINDOW)
        if vm is None:
            continue
        ln = vm.group(1)[0]
        try:
            val = data[vm.end():vm.end() + ln].decode("utf-8", "replace")
        except (IndexError, UnicodeDecodeError):
            continue
        rest = mm.group(2)
        if rest == "Category":
            category[slot] = val
        elif rest.endswith(" Actions"):
            action[(slot, rest[:-len(" Actions")])] = val

    for slot in range(1, _NUM_ACTIONS + 1):
        name = action.get((slot, category.get(slot, "")))
        if name:
            names[slot - 1] = name
    return names