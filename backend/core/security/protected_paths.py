# core/security/protected_paths.py
"""
Protected paths (S-13, 2026-11-18): files and folders EVA's tools ask the user about before touching.

A file tool's path can point anywhere on the machine (EVA manages files outside a workspace by design), so the agent
could open ``.env``, an SSH key, or EVA's own ``eva.env`` / ``eva.db``. A path that matches a protected pattern makes the
dispatcher ask the user before the tool runs; in an unattended run (a daemon) nobody can
be asked, so the call is refused. This module is only the matching; the dispatcher does the asking
(core/tools/dispatcher.py::_protected_path_decision).

Two lists, both patterns of the same kind:
  * the built-in defaults (DEFAULT_PATTERNS plus EVA's own files), on unless the deployment turns them off with
    PROTECTED_PATHS_DEFAULTS_ENABLED=false;
  * the user's own list (a per-user setting, edited on the settings page).

Pattern forms (gitignore-like):
  ``.env``  ``*.pem``  ``secrets/``   no slash or a relative path: matches that name anywhere, and everything under it if it is a folder
  ``**/.env.*``                         ``**`` crosses folders, ``*`` and ``?`` stay inside one name
  ``~/.ssh``  ``D:/keys``               an absolute or ``~`` path: that file or folder (and everything under a folder)
  ``!**/.env.example``                  an exception: a path it matches is never protected, whatever else matches

A path is matched after it is made absolute and its symlinks and ``..`` are resolved, case-insensitively on Windows,
so a link or a ``..`` does not get around a pattern. An absolute or ``~`` pattern that itself goes through a link (or a
short Windows name) protects the real folder too. An exception (``!``) is taken only as written, so a link cannot widen
what it releases. Matching is by pattern only; no file is opened.

What this is not: a sandbox. A shell command can still read a file by a route no pattern sees (EVA does not check
shell commands), and the model can still be handed a secret by a user who pastes it. It is a guard on the file tools.

"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterable, List, Optional, Sequence, Tuple

MAX_USER_PATTERNS = 200
MAX_PATTERN_CHARS = 300

# Names that hold credentials, wherever they sit. Exceptions ("!") first-class: example files are meant to be shared.
DEFAULT_PATTERNS: Tuple[str, ...] = (
    # environment files
    "**/.env", "**/.env.*", "!**/.env.example", "!**/.env.sample", "!**/.env.template", "!**/.env.dist",
    # keys and certificates
    "**/*.pem", "**/*.key", "**/*.p12", "**/*.pfx", "**/*.kdbx",
    "**/id_rsa", "**/id_dsa", "**/id_ecdsa", "**/id_ed25519",
    "**/.ssh/**", "!**/.ssh/*.pub", "!**/.ssh/known_hosts",
    # cloud and tool credentials
    "**/.aws/credentials", "**/.netrc", "**/.npmrc", "**/.pypirc", "**/.git-credentials",
    "**/credentials.json", "**/secrets.json", "**/secrets.yaml", "**/secrets.yml",
)

# EVA's own files: configuration and the database (every user's conversations).
EVA_INTERNAL_PATTERNS: Tuple[str, ...] = (
    "**/eva.env", "**/eva.db", "**/eva.db-wal", "**/eva.db-shm",
    # Scripts that script-mode daemons run unattended (P-05a). They are saved through script_save / POST /daemon-scripts, where
    # the user sees the whole script; a file tool must not rewrite one behind that.
    "**/daemon_scripts/**",
)

_IS_WINDOWS = os.name == "nt"
_GLOB_CHARS = ("*", "?")
_DRIVE_PATH = re.compile(r"^[A-Za-z]:/")
_RESOLVE_SECONDS = 5      # how long a pattern folder's real location is reused: a search checks thousands of files at once


# ---------------------------------------------------------------------------
# Path and pattern normalisation
# ---------------------------------------------------------------------------

def normalise_path(path: str, resolve: bool = True) -> str:
    """
    Absolute, symlinks and `..` resolved, forward slashes, lower-cased on Windows. Never opens the file.
    resolve=False skips the symlink lookup (a file found while walking a folder that was itself already resolved).
    """
    expanded = os.path.expandvars(os.path.expanduser(path))
    try:
        real = os.path.realpath(expanded) if resolve else os.path.abspath(expanded)
    except (OSError, ValueError):
        real = os.path.abspath(expanded)
    text = real.replace("\\", "/")
    return text.lower() if _IS_WINDOWS else text


def _glob_to_regex(glob: str) -> str:
    out, i = [], 0
    while i < len(glob):
        ch = glob[i]
        if glob.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif glob.startswith("/**", i) and i + 3 == len(glob):
            out.append("(?:/.*)?")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif ch == "*":
            out.append("[^/]*")
            i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(ch))
            i += 1
    return "".join(out)


def _expand(text: str) -> str:
    if text.startswith("~") or "%" in text or "$" in text:
        return os.path.expandvars(os.path.expanduser(text))
    return text


@lru_cache(maxsize=1024)
def _real_folder(folder: str, _window: int) -> str:
    try:
        return os.path.realpath(folder).replace("\\", "/")
    except (OSError, ValueError):
        return folder


def _forms(pattern: str) -> Tuple[str, ...]:
    """
    The pattern as written and, when it is absolute and protects, the same pattern with its folder resolved. A checked
    path is always resolved, so a pattern that goes through a link or a short Windows name would otherwise not match it.
    Only the part before the first wildcard is resolved. Network (``//server``) patterns are left as written: looking
    one up can block while the server is away.
    """
    text = pattern.strip()
    if text.startswith("!"):
        return (pattern,)
    text = _expand(text).replace("\\", "/")
    if text.startswith("//") or not (text.startswith("/") or _DRIVE_PATH.match(text)):
        return (pattern,)
    parts = text.rstrip("/").split("/")
    literal = next((i for i, part in enumerate(parts) if any(c in part for c in _GLOB_CHARS)), len(parts))
    if literal < 2:                       # nothing below the root to resolve
        return (pattern,)
    folder = "/".join(parts[:literal])
    real = _real_folder(folder, int(time.monotonic() // _RESOLVE_SECONDS))
    if real == folder:
        return (pattern,)
    return pattern, "/".join([real.rstrip("/"), *parts[literal:]])


@lru_cache(maxsize=1024)
def _compile(pattern: str) -> Optional[Tuple[bool, "re.Pattern[str]"]]:
    """(is_exception, regex) for one pattern, or None when it is empty."""
    text = pattern.strip()
    negate = text.startswith("!")
    if negate:
        text = text[1:].strip()
    if not text:
        return None
    text = _expand(text).replace("\\", "/")
    if _IS_WINDOWS:
        text = text.lower()
    text = text.rstrip("/") if len(text) > 1 else text
    body = _glob_to_regex(text)
    # One form for every pattern: the name (or path) anywhere, and everything under it. An absolute pattern starts with
    # "/" or a drive letter, so it can only ever match from the start of a normalised path; no separate rule is needed.
    return negate, re.compile(f"^(?:.*/)?{body}(?:/.*)?$")


# ---------------------------------------------------------------------------
# The lists
# ---------------------------------------------------------------------------

def defaults_enabled() -> bool:
    """Deployment switch: PROTECTED_PATHS_DEFAULTS_ENABLED (default true). A chat or the model cannot change it."""
    from config.settings import PROTECTED_PATHS_DEFAULTS_ENABLED  # noqa: PLC0415
    return bool(PROTECTED_PATHS_DEFAULTS_ENABLED)


def builtin_patterns() -> List[str]:
    """The built-in list (empty when the deployment switched the defaults off)."""
    if not defaults_enabled():
        return []
    extra: List[str] = []
    try:
        from config.settings import CUSTOM_TOOLS_DIR  # noqa: PLC0415
        extra.append(str(CUSTOM_TOOLS_DIR))      # code that runs at start: a write from the shell asks first (file tools are refused outright)
    except Exception:  # noqa: BLE001
        pass
    return [*DEFAULT_PATTERNS, *EVA_INTERNAL_PATTERNS, *extra]


def validate_user_patterns(patterns: Iterable[object]) -> List[str]:
    """The user's list, cleaned: strings only, trimmed, empties and duplicates dropped. Raises ValueError when invalid."""
    if not isinstance(patterns, (list, tuple)):
        raise ValueError("protected_paths must be a list of patterns.")
    cleaned: List[str] = []
    for item in patterns:
        if not isinstance(item, str):
            raise ValueError("every protected path pattern must be a string.")
        text = item.strip()
        if not text or text == "!":
            continue
        if "\x00" in text or "\n" in text or "\r" in text:
            raise ValueError("a protected path pattern cannot contain a line break or a null character.")
        if len(text) > MAX_PATTERN_CHARS:
            raise ValueError(f"a protected path pattern is limited to {MAX_PATTERN_CHARS} characters.")
        if text not in cleaned:
            cleaned.append(text)
    if len(cleaned) > MAX_USER_PATTERNS:
        raise ValueError(f"at most {MAX_USER_PATTERNS} protected path patterns are allowed.")
    return cleaned


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Protected:
    pattern: str            # the pattern that matched
    path: str               # the normalised path that was checked
    source: str             # "built-in" | "user"


def check(path: str, user_patterns: Optional[Sequence[str]] = None, resolve: bool = True) -> Optional[Protected]:
    """
    Is this path protected? Returns the pattern that decided it (and where it came from), or None.
    The LAST matching pattern wins, built-in list first and the user's list after it (as in a .gitignore), so a user's
    pattern can protect something a built-in exception releases, and a user's "!" exception can release a built-in match.
    """
    if not isinstance(path, str) or not path.strip():
        return None
    normalised = normalise_path(path, resolve=resolve)
    tagged = [(p, "built-in") for p in builtin_patterns()] + [(p, "user") for p in (user_patterns or ())]
    decided: Optional[Protected] = None
    for pattern, source in tagged:
        for form in _forms(pattern):
            compiled = _compile(form)
            if compiled is None:
                continue
            negate, regex = compiled
            if regex.match(normalised):
                decided = None if negate else Protected(pattern=pattern, path=normalised, source=source)
                break
    return decided
