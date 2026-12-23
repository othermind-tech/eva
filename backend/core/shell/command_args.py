# core/shell/command_args.py
"""
A command given as one string where a list of arguments is expected (2026-12-08).

Found in a live check: a model called ``shell`` with ``cmd: 'bash -c "od -c sea.txt | head -3"'`` and was refused six times in a row
("Input should be a valid list") before it gave up. The tools take a list (no shell parses it), so a string is split into the arguments it
plainly means: on spaces, keeping a quoted part together and taking its quotes off. Backslashes are kept as they are (a Windows path is
not an escape). A string that cannot be split (an unclosed quote) is left as it is, so validation still refuses it and the model is told.
The safety checks run on the list that results, as for any call.
"""

from __future__ import annotations

import shlex
from typing import Any, List


def split_command(value: Any) -> Any:
    """``value`` itself unless it is a non-empty string; then its argument list (or the string unchanged when it cannot be split)."""
    if not isinstance(value, str) or not value.strip():
        return value
    try:
        parts = shlex.split(value, posix=False)
    except ValueError:
        return value
    out: List[str] = []
    for part in parts:
        if len(part) >= 2 and part[0] == part[-1] and part[0] in ("'", '"'):
            part = part[1:-1]
        out.append(part)
    return out
