# core/defaults/pack.py
"""
EVA's defaults pack (ORG-01, decisions of 2026-12-08).

One folder ships with EVA: ``backend/defaults/``, with a ``manifest.json`` listing every default and its files:
  agents/<name>.yaml      default agents
  skills/<name>/          default skills, as folders (in the repo, where changes are reviewable) or ``<name>.skill`` zips (a pack pushed
                          later); a zip is opened once per version into EVA's own cache, never over the pack
  mcps/<name>.yaml        default MCP servers

Each default has two identities: an internal id ``eva-default:<kind>:<name>`` that EVA's registry and config use (it records that EVA
adopted the item as a default), and its plain name, which code, skills and the model use (for an adopted public skill or MCP, its own
upstream name, shipped untouched). The version of an item is the hash of its content, so any change to it is an update.

Names are lowercase letters, digits and hyphens, and never start with ``eva-`` (all of ``eva-`` is reserved for EVA). This module only reads
the pack; ``core/defaults/sync.py`` installs it for each user, and ``core/defaults/state.py`` remembers what each user did with it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import pathlib
import re
import shutil
import threading
import zipfile
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

KINDS = ("agent", "skill", "mcp")
ID_PREFIX = "eva-default"
RESERVED_PREFIX = "eva-"
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$")
_FOLDERS = {"agent": "agents", "skill": "skills", "mcp": "mcps"}

# The pack: next to core/ in the repo, and in the packaged app (eva.spec copies it whole).
PACK_DIR = pathlib.Path(__file__).resolve().parent.parent.parent / "defaults"


def item_id(kind: str, name: str) -> str:
    return f"{ID_PREFIX}:{kind}:{name}"


def name_problem(name: Any) -> Optional[str]:
    """Why ``name`` cannot name a default (or a user's own item), or None."""
    if not isinstance(name, str) or not _NAME_RE.match(name):
        return "use lowercase letters, digits and hyphens only (2 to 64 characters, not starting or ending with a hyphen)"
    if name.startswith(RESERVED_PREFIX):
        return f"names starting with '{RESERVED_PREFIX}' are reserved for EVA"
    return None


def cache_dir() -> pathlib.Path:
    """Where skill zips are opened: EVA's app-data folder (beside the record store and the trash), never the pack itself."""
    from config.settings import TRANSCRIPTS_DIR  # noqa: PLC0415
    return pathlib.Path(TRANSCRIPTS_DIR).parent / "defaults_cache"


@dataclass
class Item:
    kind: str
    name: str
    path: pathlib.Path                        # its file (agent, mcp), or its skill folder or .skill zip
    version: str
    data: Dict[str, Any] = field(default_factory=dict)   # the parsed definition (agent, mcp)

    @property
    def id(self) -> str:
        return item_id(self.kind, self.name)


@dataclass
class Pack:
    folder: pathlib.Path
    items: List[Item]
    problems: List[str]

    def of(self, kind: str) -> List[Item]:
        return [i for i in self.items if i.kind == kind]

    def get(self, kind: str, name: str) -> Optional[Item]:
        return next((i for i in self.items if i.kind == kind and i.name == name), None)

    def names(self, kind: str) -> set:
        return {i.name for i in self.items if i.kind == kind}


def _hash_folder(folder: pathlib.Path) -> str:
    h = hashlib.sha256()
    for f in sorted(p for p in folder.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        h.update(f.relative_to(folder).as_posix().encode("utf-8") + b"\0")
        h.update(f.read_bytes().replace(b"\r\n", b"\n") + b"\0")     # a checkout's line endings are not a new version
    return h.hexdigest()


def _hash_zip(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with zipfile.ZipFile(path) as z:
        for n in sorted(i for i in z.namelist() if not i.endswith("/")):
            h.update(n.encode("utf-8") + b"\0")
            h.update(z.read(n).replace(b"\r\n", b"\n") + b"\0")
    return h.hexdigest()


def _hash_file(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _skill_name_in(md_text: str) -> Optional[str]:
    m = re.search(r"^name:\s*[\"']?([^\"'\r\n]+?)[\"']?\s*$", md_text, re.M)
    return m.group(1).strip() if m else None


def load(folder: Optional[pathlib.Path] = None) -> Pack:
    """
    Read the pack (blocking: run it in a worker thread from async code). An item that is missing, unreadable or wrongly named is left
    out and named in ``problems``; the rest of the pack still loads.
    """
    from core.defaults.seeder import _parse_agent_yaml  # noqa: PLC0415 -- the one YAML reader for definitions
    folder = pathlib.Path(folder or PACK_DIR)
    problems: List[str] = []
    try:
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return Pack(folder, [], [f"the manifest cannot be read: {exc}"])
    items: List[Item] = []
    seen = set()
    for entry in manifest.get("items") or []:
        kind, name, rel = entry.get("kind"), entry.get("name"), entry.get("path")
        if kind not in KINDS:
            problems.append(f"{name}: unknown kind {kind!r}")
            continue
        why = name_problem(name)
        if why:
            problems.append(f"{kind} {name!r}: {why}")
            continue
        if (kind, name) in seen:
            problems.append(f"{kind} {name}: listed twice")
            continue
        path = folder / str(rel or "")
        try:
            if kind == "skill":
                if path.is_dir():
                    md = (path / "SKILL.md").read_text(encoding="utf-8")
                    version = _hash_folder(path)
                elif path.suffix == ".skill" and path.is_file():
                    with zipfile.ZipFile(path) as z:
                        md = z.read("SKILL.md").decode("utf-8")
                    version = _hash_zip(path)
                else:
                    raise OSError(f"no skill folder or .skill zip at {rel}")
                if _skill_name_in(md) != name:
                    raise ValueError(f"its SKILL.md names it {_skill_name_in(md)!r}")
                data: Dict[str, Any] = {}
            else:
                data = _parse_agent_yaml(path) or {}
                if data.get("name") != name:
                    raise ValueError(f"its file names it {data.get('name')!r}")
                version = _hash_file(path)
        except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
            problems.append(f"{kind} {name}: {exc}")
            continue
        seen.add((kind, name))
        items.append(Item(kind, name, path, version, data))
    for p in problems:
        logger.warning("[DEFAULTS] pack: %s", p)
    return Pack(folder, items, problems)


_cache_lock = threading.Lock()


def skill_folder(item: Item) -> pathlib.Path:
    """The folder a default skill is read from: its own folder, or its zip opened once per version into EVA's cache. Blocking."""
    if item.path.is_dir():
        return item.path
    target = cache_dir() / "skills" / f"{item.name}-{item.version[:12]}"
    with _cache_lock:
        if not (target / "SKILL.md").is_file():
            tmp = target.with_name(target.name + ".part")
            shutil.rmtree(tmp, ignore_errors=True)
            with zipfile.ZipFile(item.path) as z:
                for member in z.namelist():
                    dest = (tmp / member).resolve()
                    if not str(dest).startswith(str(tmp.resolve())):      # a zip may not write outside its folder
                        raise ValueError(f"unsafe path in {item.path.name}: {member}")
                z.extractall(tmp)
            shutil.rmtree(target, ignore_errors=True)
            tmp.rename(target)
            for old in (cache_dir() / "skills").glob(f"{item.name}-*"):      # earlier versions of it
                if old != target and not old.name.endswith(".part"):
                    shutil.rmtree(old, ignore_errors=True)
    return target


_current: Optional[Pack] = None


def current() -> Pack:
    """The shipped pack, read once (the pack does not change while EVA runs). Blocking on its first call."""
    global _current
    if _current is None:
        _current = load()
    return _current


def reset() -> None:
    """Read the pack again on the next call (tests, or a pack added while EVA runs)."""
    global _current
    _current = None
