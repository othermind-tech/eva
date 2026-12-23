# core/defaults/seeder.py
#
# V5.0 Sprint 5 — Default Agents & Skills Catalog (B-074)
#
# Seeds the Tier 1 default subagent configurations and default skills for a
# user on first signup, and provides a re-seed path for existing users.
#
# Seeding is:
#   - Idempotent: calling seed_user_defaults() multiple times is safe.
#     Agents use upsert (name is unique per user); skills are only copied
#     if the target file does not already exist (never overwrites user edits).
#   - Non-fatal: errors are logged as warnings so they never block signup.
#   - Synchronous for skills (disk copy), async for agents (DB upsert).
#
# Directory layout (relative to repo root):
#   default_agents/       YAML definitions for default SubagentConfigs
#   default_mcps/         YAML definitions for default MCPConfigs (M-01)
#   skills/               Default SKILL.md libraries (also user-editable)
#
# User workspace layout:
#   ~/eva_workspace/{user_id}/skills/   Skills are copied here on first seed

from __future__ import annotations

import asyncio
import logging
import shutil
import sys
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# ── Paths ─────────────────────────────────────────────────────────────────────
# ORG-01 (2026-12-08): every default lives in one pack, backend/defaults/ (core/defaults/pack.py), with a manifest. These names are kept
# for the code and tests that still read a kind's folder.
from core.defaults.pack import PACK_DIR as _PACK_DIR  # noqa: E402

DEFAULT_AGENTS_DIR = _PACK_DIR / "agents"
DEFAULT_SKILLS_DIR = _PACK_DIR / "skills"
DEFAULT_MCPS_DIR = _PACK_DIR / "mcps"


# ── Public API: the sync (core/defaults/sync.py) does the work ─────────────────

async def seed_user_defaults(user_id: str, force: bool = False) -> dict:
    """
    Bring a user's defaults in line with the pack (at signup, and on the manual re-sync endpoints). ``force`` is kept for old callers and
    has no effect: defaults are read-only now, so a sync always applies the pack (keeping the settings the user chose and the defaults
    they deleted). Returns the sync's result plus the old counters.
    """
    from core.defaults.sync import sync_user  # noqa: PLC0415
    res = await sync_user(user_id)
    def count(action: str, kind: str) -> int:
        return sum(1 for x in res.get(action, []) if x.startswith(kind + " "))
    def skipped(kind: str) -> int:                   # already up to date (or deleted by the user, or theirs by name)
        from core.defaults.pack import current  # noqa: PLC0415
        return max(0, len(current().of(kind)) - sum(count(a, kind) for a in ("installed", "updated", "converted", "kept_as_own")))
    res.update({"agents_seeded": count("installed", "agent") + count("updated", "agent"),
                "skills_seeded": count("installed", "skill"), "mcps_seeded": count("installed", "mcp"),
                "agents_skipped": skipped("agent"), "skills_skipped": skipped("skill"), "mcps_skipped": skipped("mcp"),
                "mcps_pending_install": [
                    {"name": x.split(" ")[1], "missing": x.split("(needs ", 1)[1].rstrip(")").split(", ")}
                    for x in res.get("installed", []) if x.startswith("mcp ") and "(needs " in x]})
    return res


async def seed_default_mcps(user_id: str) -> dict:
    """The default MCPs only (POST /mcp/seed-defaults): the same sync, for MCPs. Returns the old counters with the sync's result."""
    from core.defaults.sync import sync_user  # noqa: PLC0415
    res = await sync_user(user_id, kinds=("mcp",))
    from core.defaults.pack import current  # noqa: PLC0415
    done = sum(len(res[a]) for a in ("installed", "updated", "converted", "kept_as_own"))
    return {"mcps_seeded": len(res["installed"]), "mcps_skipped": max(0, len(current().of("mcp")) - done),
            "mcps_pending_install": [{"name": x.split(" ")[1], "missing": x.split("(needs ", 1)[1].rstrip(")").split(", ")}
                                     for x in res["installed"] if "(needs " in x],
            "errors": res["errors"], **res}


async def backfill_new_skills_for_all_users() -> dict:
    """Kept for old callers: the sync of every user's defaults (on every start), which covers skills, agents and MCPs."""
    from core.defaults.sync import sync_all_users  # noqa: PLC0415
    return await sync_all_users()


def list_default_agents() -> list[dict]:
    """The parsed definition of every default agent in the pack."""
    from core.defaults.pack import current  # noqa: PLC0415
    return [dict(i.data) for i in current().of("agent")]


def list_default_mcps() -> list[dict]:
    """The parsed definition (placeholders unresolved) of every default MCP in the pack."""
    from core.defaults.pack import current  # noqa: PLC0415
    return [dict(i.data) for i in current().of("mcp")]


def list_default_skills() -> list[str]:
    """The names of the default skills in the pack."""
    from core.defaults.pack import current  # noqa: PLC0415
    return sorted(i.name for i in current().of("skill"))


# ── MCP helpers (used by the sync) ────────────────────────────────────────────

_MCP_TRANSPORTS = ("stdio", "http", "sse")


def _mcp_placeholders(user_id: str) -> dict[str, str]:
    # NOTE: {cdp_endpoint} (the CDP-embedded preview pane) is deliberately
    # NOT resolved here. workspace/browser_channel below are static per
    # user and correct to bake into the DB row once at seed time; a live
    # CDP endpoint changes over the app's lifetime (pane opens/closes,
    # restarts) and must be re-checked on every actual connection attempt
    # instead -- see core/mcp/preview_registry.py's resolve_connection_args(),
    # called from core/mcp/session_pool.py and core/mcp/manager.py.
    from utils.workspace import get_user_workspace  # noqa: PLC0415
    return {
        "workspace": get_user_workspace(user_id),
        # Edge ships with every Windows install; Chrome is the safest guess elsewhere.
        "browser_channel": "msedge" if sys.platform == "win32" else "chrome",
    }


def _resolve_placeholders(value: Any, placeholders: dict[str, str]) -> Any:
    if isinstance(value, str):
        for key, replacement in placeholders.items():
            value = value.replace("{" + key + "}", replacement)
        return value
    if isinstance(value, list):
        return [_resolve_placeholders(v, placeholders) for v in value]
    if isinstance(value, dict):
        return {k: _resolve_placeholders(v, placeholders) for k, v in value.items()}
    return value


def _validate_mcp_definition(data: dict) -> Optional[str]:
    """Return an error message if the YAML definition is unusable, else None."""
    if not data.get("name"):
        return "missing 'name'"
    from core.mcp.naming import is_valid_mcp_config_name  # noqa: PLC0415
    if not is_valid_mcp_config_name(data["name"]):
        return f"name {data['name']!r} is not a valid MCP config name"
    transport = data.get("transport")
    if transport not in _MCP_TRANSPORTS:
        return f"transport must be one of {_MCP_TRANSPORTS}, got {transport!r}"
    if transport == "stdio" and not data.get("command"):
        return "stdio transport requires 'command'"
    if transport in ("http", "sse") and not data.get("url"):
        return f"{transport} transport requires 'url'"
    return None


# ── YAML parsing ──────────────────────────────────────────────────────────────

def read_definitions(directory: Path) -> list[tuple[Path, dict]]:
    """Every readable `*.yaml` definition in a bundled folder, sorted by file name (Q-10: reads files, so callers in
    async code run it in a worker thread)."""
    out = []
    for yaml_file in sorted(directory.glob("*.yaml")):
        data = _parse_agent_yaml(yaml_file)
        if data:
            out.append((yaml_file, data))
    return out


def _parse_agent_yaml(yaml_file: Path) -> Optional[dict]:
    """
    Parse an agent definition YAML file.

    Supports PyYAML if available; falls back to a minimal inline parser
    that handles the subset used in default_agents/*.yaml.
    """
    try:
        content = yaml_file.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("[DEFAULTS] Cannot read %s: %s", yaml_file.name, exc)
        return None

    try:
        import yaml  # noqa: PLC0415
        data = yaml.safe_load(content)
        return data if isinstance(data, dict) else None
    except ImportError:
        pass
    except Exception as exc:
        logger.debug("[DEFAULTS] PyYAML failed for %s (%s), using fallback", yaml_file.name, exc)

    # Minimal fallback parser for the simple key: value / block scalar subset
    return _simple_yaml_parse(content)


def _simple_yaml_parse(content: str) -> dict:
    """
    Minimal YAML parser covering the subset used in default_agents/*.yaml:
    - Simple `key: scalar` pairs
    - Block scalars (| and >) — collected until next top-level key
    - Comment lines starting with #
    - null values
    """
    result: dict = {}
    lines = content.splitlines()
    i = 0
    n = len(lines)

    import re
    top_key_re = re.compile(r'^([a-zA-Z_][a-zA-Z0-9_-]*)\s*:(.*)')

    def _coerce(val: str) -> Any:
        v = val.strip()
        if v in ("null", "~", ""):
            return None
        if v in ("true", "True"):
            return True
        if v in ("false", "False"):
            return False
        try:
            return int(v)
        except ValueError:
            pass
        return v.strip("\"'")

    list_item_re = re.compile(r'^\s+-\s+(.*)')

    while i < n:
        line = lines[i]
        # Skip comments and blank lines
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue

        m = top_key_re.match(line)
        if not m:
            i += 1
            continue

        key = m.group(1)
        rest = m.group(2).strip()

        # Block scalar: | (literal) or > (folded)
        if rest in ("|", ">"):
            scalar_lines = []
            i += 1
            indent: Optional[int] = None
            while i < n:
                bl = lines[i]
                if bl.strip() == "" or bl.lstrip().startswith("#"):
                    scalar_lines.append("")
                    i += 1
                    continue
                # Determine indent from first non-blank content line
                stripped = bl.lstrip()
                cur_indent = len(bl) - len(stripped)
                if indent is None:
                    indent = cur_indent
                if cur_indent < indent:
                    break  # back to top level
                scalar_lines.append(bl[indent:] if indent else bl)
                i += 1
            # Strip trailing blank lines
            while scalar_lines and not scalar_lines[-1].strip():
                scalar_lines.pop()
            if rest == "|":
                result[key] = "\n".join(scalar_lines) + "\n"
            else:  # >
                # Folded: join lines, keep paragraph breaks
                folded_parts = []
                current_para = []
                for sl in scalar_lines:
                    if sl.strip() == "":
                        if current_para:
                            folded_parts.append(" ".join(current_para))
                            current_para = []
                        folded_parts.append("")
                    else:
                        current_para.append(sl.strip())
                if current_para:
                    folded_parts.append(" ".join(current_para))
                result[key] = "\n".join(folded_parts).strip()
        elif rest == "":
            # Empty inline value — may be followed by a sequence (list) block.
            # Peek ahead: if the next non-blank/non-comment line is a list item,
            # collect the sequence.  Otherwise store None.
            i += 1
            list_items = []
            while i < n:
                peek = lines[i]
                stripped_peek = peek.strip()
                # Skip comment-only continuation lines
                if stripped_peek.startswith("#"):
                    i += 1
                    continue
                lm = list_item_re.match(peek)
                if lm:
                    list_items.append(lm.group(1).strip().strip("\"'"))
                    i += 1
                elif stripped_peek == "":
                    i += 1
                    continue
                else:
                    break  # next top-level key or unrecognised content
            result[key] = list_items if list_items else None
        else:
            # Inline value (possibly null)
            result[key] = _coerce(rest)
            i += 1

    return result
