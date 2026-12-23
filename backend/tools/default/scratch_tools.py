# tools/default/scratch_tools.py
#
# P-27 (2026-12-07): the model clears its own scratch folder (and its helpers', which sit inside it) when it no longer needs what is
# there. Decision: no approval, at any time, in any mode. Scratch is EVA-owned throwaway space (core/scratch.py), and an
# approval for every cleanup would teach the model to leave things behind. A chat's scratch goes to the trash (the user can put it
# back); a daemon run's is deleted. A helper that is still running is never touched.
#
# Authority READ_ONLY for the approval and risk gates (like ask_user and suggest_task, it changes nothing of the user's): the guard
# is the tool's own boundary, which resolves every path and refuses anything outside the caller's own scratch.

import asyncio
from typing import Any, Dict, List

from pydantic import BaseModel, Field

from core import scratch as _scratch
from core.tools.base import ToolBase, ToolResult, ToolAuthority
from core.tools.registry import default_tool


class ScratchClearArgs(BaseModel):
    paths: List[str] = Field(default_factory=list, description=(
        "Files or folders to clear, relative to your scratch folder (e.g. 'raw.csv', 'downloads/') or as given in your prompt "
        "(e.g. '.eva/scratch/chats/ab12cd34/raw.csv'). Leave empty and set 'everything' to clear all of it."))
    everything: bool = Field(False, description="Clear everything in your scratch folder (your finished helpers' scratch included).")


@default_tool(
    name="scratch_clear",
    description=(
        "Clear files you no longer need from your scratch folder (the folder named in your prompt for downloads, raw data and "
        "experiments). Use it once you have taken what you need from them. Only your own scratch (and that of helpers you started, "
        "once they have finished, and of chats started from your task cards, when they are not running) can be cleared; anything "
        "else is refused. In a conversation the files go to the trash, where the "
        "user can still restore them; in a daemon run they are deleted. Never put anything the user should keep in scratch."
    ),
    args_schema=ScratchClearArgs,
    authority=ToolAuthority.READ_ONLY,
    category="filesystem",
    summary="Clear files you no longer need from your own scratch folder (chat: to the trash; daemon run: deleted).",
)
class ScratchClearTool(ToolBase):

    async def run(self, args: Dict[str, Any]) -> ToolResult:
        execution = getattr(self, "execution", None)
        if execution is None or not getattr(execution, "user_id", None):
            return ToolResult(result={"error": "scratch_clear: no run is active, so there is no scratch folder."})
        paths = [str(p) for p in (args.get("paths") or []) if str(p).strip()]
        everything = bool(args.get("everything"))
        if not paths and not everything:
            return ToolResult(result={"error": "scratch_clear: name the 'paths' to clear, or set 'everything' to true."})
        try:
            children = await _scratch.child_chats(execution) if paths else []      # a child chat's scratch only when named
            processes = await _scratch.running_process_dirs(execution.user_id)     # P-29: a running process's folder stays
            out = await asyncio.to_thread(_scratch.clear, execution, paths, everything, children, processes)
        except Exception as exc:  # noqa: BLE001 -- a failed clean-up must not fail the run
            return ToolResult(result={"error": f"scratch_clear: could not clear ({type(exc).__name__}). The files are where they were."})
        result: Dict[str, Any] = {"cleared": out["cleared"], "files": out["files"], "bytes": out["bytes"]}
        if out["cleared"]:
            result["where"] = "trash (the user can restore it)" if out["to_trash"] else "deleted"
        if out["skipped"]:
            result["not_cleared"] = out["skipped"]
        return ToolResult(result=result)
