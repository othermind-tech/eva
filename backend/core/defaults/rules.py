# core/defaults/rules.py
"""
The rules around EVA's defaults (ORG-01, decisions of 2026-12-08), in one place for the API and the model's tools.

  * Names: a user's own agent, skill or MCP may not use a name starting with ``eva-`` (all of it is EVA's), nor the name of one of EVA's
    defaults (reserved even after the user deletes that default).
  * Read-only: a default may not be edited. A few settings may be set on it without copying it (agent: on/off, model, provider, step limit;
    skill and MCP: on/off); anything else means making a copy, which is the user's own.
  * Delete and restore: a deleted default stays deleted through every sync and update (core/defaults/state.py) until it is restored.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, Optional

from core.defaults import pack as _pack
from core.defaults import state as _state


class DefaultsError(ValueError):
    """A request the defaults' rules refuse; ``status`` is the HTTP status for it (400, 404 or 409)."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def is_default_name(kind: str, name: str) -> bool:
    return name in _pack.current().names(kind)


def own_name_refusal(kind: str, name: str) -> Optional[str]:
    """
    Why a user's own item may not be named ``name``, or None: ``eva-`` is EVA's, and a default's name is reserved (also after the user deletes
    it). Letter case does not matter (Windows file names ignore it). Each kind keeps its own format rules for the user's items (an MCP may
    use underscores, a skill follows the skill spec): the defaults' stricter format is for the defaults only.
    """
    folded = str(name or "").strip().lower()
    if folded.startswith(_pack.RESERVED_PREFIX):
        return f"'{name}' cannot be used: names starting with '{_pack.RESERVED_PREFIX}' are reserved for EVA"
    if is_default_name(kind, folded):
        return (f"'{name}' is the name of one of EVA's default {kind}s and is reserved for it (also after you delete it). "
                "Choose another name, e.g. '" + name + "-mine'")
    return None


def check_own_name(kind: str, name: str) -> None:
    why = own_name_refusal(kind, name)
    if why:
        raise DefaultsError(why, 409 if is_default_name(kind, str(name or "").strip().lower()) else 400)


def read_only_message(kind: str, name: str) -> str:
    settable = ", ".join(_state.SETTABLE[kind])
    return (f"'{name}' is one of EVA's defaults and is read-only: only {settable} can be set on it. "
            f"Make a copy to change anything else (the copy is your own).")


def settings_changes(kind: str, requested: Dict[str, Any], current: Dict[str, Any]) -> Dict[str, Any]:
    """
    The settings a request changes on a default. Raises DefaultsError when it also changes anything else (``current`` is the default as
    it is now; a field the request repeats unchanged is fine).
    """
    allowed = set(_state.SETTABLE[kind])
    changes, refused = {}, []
    for key, value in requested.items():
        if value is None and key not in allowed:
            continue
        if _equal(value, current.get(key)):
            continue
        if key in allowed:
            changes[key] = value
        else:
            refused.append(key)
    if refused:
        raise DefaultsError(read_only_message(kind, current.get("name", "")) + f" (refused: {', '.join(sorted(refused))})")
    return changes


def _equal(a: Any, b: Any) -> bool:
    if isinstance(a, list) or isinstance(b, list):
        return sorted(a or []) == sorted(b or [])
    if a in (None, "") and b in (None, ""):
        return True
    return a == b


def remember_settings(user_id: str, kind: str, name: str, changes: Dict[str, Any]) -> None:
    if changes:
        _state.update(user_id, _pack.item_id(kind, name), settings=changes)


async def delete_default(user_id: str, kind: str, name: str) -> None:
    """The user deletes one of EVA's defaults: its row goes and the registry keeps it deleted."""
    from core.defaults.sync import remove_row  # noqa: PLC0415
    _state.update(user_id, _pack.item_id(kind, name), state=_state.DELETED)
    await remove_row(user_id, kind, name)
    if kind == "skill":
        from core.skills.registry import reset_skill_registry  # noqa: PLC0415
        reset_skill_registry(user_id)


async def restore_default(user_id: str, kind: str, name: str, *, keep_settings: bool = False) -> Dict[str, Any]:
    """
    Put a default back as the pack has it: a deleted one is installed again, and (unless ``keep_settings``) the settings the user chose are
    cleared. Raises DefaultsError (404) when the pack has no such default, (409) when the user has an item of their own with its name.
    """
    from core.defaults.sync import remove_row, sync_user  # noqa: PLC0415
    if not is_default_name(kind, name):
        raise DefaultsError(f"EVA has no default {kind} named '{name}'.", 404)
    iid = _pack.item_id(kind, name)
    entry = _state.entry(user_id, iid) or {}
    if entry.get("state") == _state.CLASH:
        raise DefaultsError(f"You have your own {kind} named '{name}'. Rename yours, then restore EVA's default.", 409)
    settings = (entry.get("settings") or {}) if keep_settings else None
    await remove_row(user_id, kind, name)                               # reinstalled from the pack by the sync below
    _state.update(user_id, iid, state=_state.INSTALLED, version=None, settings=settings)
    result = await sync_user(user_id, kinds=(kind,))
    return {"kind": kind, "name": name, "state": (_state.entry(user_id, iid) or {}).get("state"), "errors": result["errors"]}


def listing(user_id: str) -> list:
    """Every default in the pack with what this user did with it (for GET /defaults)."""
    entries = _state.read(user_id)
    out = []
    for item in _pack.current().items:
        e = entries.get(item.id) or {}
        description = item.data.get("description") if item.data else None
        if item.kind == "skill":
            description = _skill_description(item)
        out.append({"id": item.id, "kind": item.kind, "name": item.name, "description": (description or "")[:500],
                    "state": e.get("state") or "not_synced", "version": item.version[:12],
                    "installed_version": (e.get("version") or "")[:12] or None, "settings": e.get("settings") or {}})
    return out


def _skill_description(item: _pack.Item) -> str:
    import re  # noqa: PLC0415
    try:
        md = (_pack.skill_folder(item) / "SKILL.md").read_text(encoding="utf-8")
        m = re.search(r'^description:\s*"?(.+?)"?\s*$', md, re.M)
        return m.group(1) if m else ""
    except OSError:
        return ""


def names_in(kind: str, names: Iterable[str]) -> set:
    return set(names) & _pack.current().names(kind)
