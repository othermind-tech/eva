# tools/default/script_tools.py
"""
Tools that save, list, read and delete the scripts script-mode daemons run (P-05a).

A script-mode daemon runs a saved script on a schedule (or an event) and makes no model call: "work out the free disk space every
morning and tell me", "call the home-automation hub at 6:30". The user can ask a conversation to set one up: the agent writes the
script with ``script_save``, then creates the daemon with ``create_daemon_config(execution_mode="script", script_name=...)``.

Why these are safe to give an agent
-----------------------------------
A script runs unattended, with the user's own rights, without any approval later. So the approval has to happen when the script is
saved, and it has to be a real one:
  * ``script_save`` is a MUTATING tool, so under ``always_ask`` the user is asked first, and the prompt shows the WHOLE script (the
    approval preview is raised from 120 characters to the script's length: ``approval_preview_max_len``). A script longer than
    ``SCRIPT_AGENT_MAX_CHARS`` (8,000 characters) is refused here, because the user could not read all of it in a prompt; the user
    uploads a longer one (POST /daemon-scripts).
  * What was saved is hashed. A run refuses a script whose file no longer matches (core/daemons/scripts.py), so changing the file
    behind this tool (a shell command, an editor) does not run unattended. The scripts folder is also on the protected-path list.
  * A daemon run cannot save or delete a script: an unattended run must not be able to write what the next unattended run executes.
Under ``tool_approval_mode = auto`` nothing asks, like every other mutating tool: that is the user's choice.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from config.settings import SCRIPT_AGENT_MAX_CHARS
from core.tools.base import ToolAuthority, ToolBase, ToolResult
from core.tools.registry import default_tool

_NOT_FROM_A_DAEMON = "Scripts cannot be saved or deleted from a daemon run: an unattended run must not write what the next one executes."
_EXTENSIONS_HELP = ".py (Python), .ps1 (PowerShell), .bat / .cmd (Windows), .sh (bash)"


def _from_a_daemon(execution) -> bool:
    return getattr(execution, "execution_mode", None) == "daemon"


class ScriptSaveArgs(BaseModel):
    name: str = Field(..., description=f"Script file name with its extension, e.g. 'disk_report.py'. The extension picks the interpreter: {_EXTENSIONS_HELP}.")
    content: str = Field(..., description=(
        "The whole script. It runs with no model, so it must do the whole job itself and print what should be reported to "
        "standard output. It receives a JSON object on standard input (daemon, run_id, trigger, workspace, project_id) and runs in "
        "the project folder (or the daemon's own folder). Exit 0 on success; exit 75 to ask for a retry; any other non-zero code "
        f"is a failure. At most {SCRIPT_AGENT_MAX_CHARS} characters."))
    description: Optional[str] = Field(None, description="One line saying what the script does.")


class ScriptNameArgs(BaseModel):
    name: str = Field(..., description="The script's name, as listed by script_list.")


class ScriptListArgs(BaseModel):
    pass


@default_tool(
    name="script_save",
    description=(
        "Save a script that a script-mode daemon will run on a schedule with NO model call (for a fixed job like reporting disk space, "
        "or calling a hub at a set time). The user sees the whole script and must approve it before it is saved, so write it plainly "
        "and keep it short. After saving, create the daemon with create_daemon_config(execution_mode='script', script_name=<name>, "
        "run_interval_seconds=...). Saving a script with an existing name replaces it for every daemon that uses it."
    ),
    args_schema=ScriptSaveArgs,
    authority=ToolAuthority.MUTATING,
    category="general",
    summary="Save a script for a script-mode daemon (the user approves the whole text).",
)
class ScriptSaveTool(ToolBase):
    effects = ("entity",)
    effect_line = "Saved the script {name}"
    # the approval prompt shows the whole script (the default 120 characters would show a line or two)
    approval_preview_max_len = SCRIPT_AGENT_MAX_CHARS + 200

    async def run(self, args: Dict[str, Any]) -> ToolResult:
        execution = getattr(self, "execution", None)
        user_id = getattr(execution, "user_id", None)
        if not user_id:
            return ToolResult(result={"error": "No user context available -- cannot save a script."})
        if _from_a_daemon(execution):
            return ToolResult(result={"error": _NOT_FROM_A_DAEMON})
        content = args.get("content") or ""
        if len(content) > SCRIPT_AGENT_MAX_CHARS:
            return ToolResult(result={"error": (
                f"The script is {len(content)} characters; the most script_save accepts is {SCRIPT_AGENT_MAX_CHARS}, because the user must be "
                "able to read all of it in the approval prompt. Make it shorter, or ask the user to upload it themselves.")})
        from core.daemons.scripts import ScriptError, script_registry
        try:
            saved = await script_registry.save(user_id, args.get("name") or "", content, args.get("description"))
        except ScriptError as exc:
            return ToolResult(result={"error": str(exc)})
        out: Dict[str, Any] = {
            "saved": True, "name": saved["name"], "created": saved["created"], "size_bytes": saved["size_bytes"],
            "lines": content.count(chr(10)) + 1,
            "message": (f"Script '{saved['name']}' saved. Next: create_daemon_config(name=..., execution_mode='script', "
                        f"script_name='{saved['name']}', run_interval_seconds=...) to schedule it."),
        }
        if not saved["created"]:
            out["note"] = "A script with this name already existed and was replaced; daemons that use it run the new content from their next run."
        if saved["warning"]:
            out["warning"] = saved["warning"]
        return ToolResult(result=out)


@default_tool(
    name="script_list",
    description="List the saved scripts that script-mode daemons can run, with what each does and which daemons use it.",
    args_schema=ScriptListArgs,
    authority=ToolAuthority.READ_ONLY,
    category="general",
    summary="List the saved scripts for script-mode daemons.",
)
class ScriptListTool(ToolBase):
    async def run(self, args: Dict[str, Any]) -> ToolResult:
        user_id = getattr(getattr(self, "execution", None), "user_id", None)
        if not user_id:
            return ToolResult(result={"error": "No user context available."})
        from core.daemons.scripts import ALLOWED_EXTENSIONS, script_registry
        rows = await script_registry.list(user_id)
        scripts: List[Dict[str, Any]] = []
        for r in rows:
            scripts.append({"name": r.name, "description": r.description, "size_bytes": r.size_bytes,
                            "used_by": await script_registry.daemons_using(user_id, r.name)})
        return ToolResult(result={"scripts": scripts, "total": len(scripts), "allowed_extensions": list(ALLOWED_EXTENSIONS)})


@default_tool(
    name="script_read",
    description="Read a saved script's text, for example before changing it or to tell the user what a daemon does.",
    args_schema=ScriptNameArgs,
    authority=ToolAuthority.READ_ONLY,
    category="general",
    summary="Read a saved daemon script's text.",
)
class ScriptReadTool(ToolBase):
    async def run(self, args: Dict[str, Any]) -> ToolResult:
        user_id = getattr(getattr(self, "execution", None), "user_id", None)
        if not user_id:
            return ToolResult(result={"error": "No user context available."})
        from core.daemons.scripts import script_registry
        name = (args.get("name") or "").strip()
        text = await script_registry.read(user_id, name)
        if text is None:
            return ToolResult(result={"found": False, "error": f"No saved script named '{name}'."})
        verified = await script_registry.verify(user_id, name)
        out: Dict[str, Any] = {"found": True, "name": name, "content": text[:20000], "runnable": verified.ok}
        if len(text) > 20000:
            out["note"] = "Only the first 20,000 characters are shown."
        if not verified.ok:
            out["problem"] = verified.reason
        return ToolResult(result=out)


@default_tool(
    name="script_delete",
    description="Permanently delete a saved script. Refused while a daemon still uses it: change or delete that daemon first.",
    args_schema=ScriptNameArgs,
    authority=ToolAuthority.DESTRUCTIVE,
    category="general",
    summary="Delete a saved daemon script.",
)
class ScriptDeleteTool(ToolBase):
    effects = ("entity",)
    effect_line = "Deleted the script {name}"

    async def run(self, args: Dict[str, Any]) -> ToolResult:
        execution = getattr(self, "execution", None)
        user_id = getattr(execution, "user_id", None)
        if not user_id:
            return ToolResult(result={"error": "No user context available -- cannot delete a script."})
        if _from_a_daemon(execution):
            return ToolResult(result={"error": _NOT_FROM_A_DAEMON})
        from core.daemons.scripts import ScriptInUse, script_registry
        name = (args.get("name") or "").strip()
        try:
            deleted = await script_registry.delete(user_id, name)
        except ScriptInUse as exc:
            return ToolResult(result={"error": str(exc)})
        if not deleted:
            return ToolResult(result={"error": f"No saved script named '{name}'."})
        return ToolResult(result={"deleted": True, "name": name})
