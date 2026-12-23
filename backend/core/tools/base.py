# core/tools/base.py

from enum import Enum
from typing import Any, Dict, Optional, Type, Tuple
from pydantic import BaseModel


class ToolAuthority(str, Enum):
    """
    Describes the side-effect risk of a tool.

    READ_ONLY   – never modifies external state (file reads, lookups, …)
    MUTATING    – changes state but reversibly (file writes, POST requests, …)
    DESTRUCTIVE – permanently removes or overwrites data (deletes, DROP TABLE, …)

    The dispatcher uses this to decide whether a Human-in-the-Loop approval
    gate applies, based on the user's ``tool_approval_mode`` preference.
    """
    READ_ONLY   = "read_only"
    MUTATING    = "mutating"
    DESTRUCTIVE = "destructive"


class ToolResult(BaseModel):
    result: Any


class ToolBase:
    name: str = ""
    description: str = ""
    args_schema: Type[BaseModel] = None  # MUST BE A CLASS
    authority: ToolAuthority = ToolAuthority.READ_ONLY

    # ── V5.0 Sprint 2: Progressive Tool Disclosure ───────────────────────
    # category: broad functional group used for mode-based filtering and
    #   manifest generation.  Vocabulary: "filesystem" | "shell" | "memory"
    #   | "search" | "communication" | "delegation" | "git" | "general" | "mcp"
    category: str = "general"

    # chat_excluded: when True the tool is omitted from conversational
    #   (Chat) mode tool lists.  Replaces the old `agent_only` flag.
    #   agent_only is kept for backward compatibility as an alias.
    chat_excluded: bool = False

    # plan_excluded (2026-12-01, T-04): when True the tool is omitted from the tool list of a plan-and-execute run's own agent
    #   (execution_mode "plan_execute"): the plan runner already shows the plan's steps as the checklist.
    plan_excluded: bool = False
    # interactive_only (2026-12-06, UX-03): when True the tool talks to the user (ask_user), so it exists only in a run that has one:
    # a chat or a plan-and-execute run. A daemon's, a subagent's and a helper's registry is built with no mode and leaves it out.
    interactive_only: bool = False

    # agent_only: deprecated alias for chat_excluded.  Set on legacy tools
    #   that predate V5.0.  Checked alongside chat_excluded in UserToolRegistry.
    agent_only: bool = False

    # summary: a single concise sentence (~60 tokens) used in the manifest
    #   block injected into the system prompt.  Tells the model what the
    #   tool does so it can decide whether to call describe_tool(name).
    #   Falls back to the first 80 chars of description when absent.
    summary: Optional[str] = None
    # ─────────────────────────────────────────────────────────────────────

    # execution_timeout_seconds: per-tool override for the dispatcher's
    #   wall-clock execution timeout. None (default) = use the global
    #   TOOL_EXECUTION_TIMEOUT_SECONDS. Set this on tools that wrap their
    #   own bounded, independently-protected work (e.g. a nested
    #   AgentEngine with its own step ceiling and per-call idle timeouts)
    #   where the generic timeout would cancel legitimate long-running
    #   work rather than catch a genuine hang.
    execution_timeout_seconds: Optional[int] = None

    # starts_subagents: a call of this tool starts one or more subagents. After the user has stopped a delegation in a run, the
    #   dispatcher asks them before such a call, and never re-runs one on its own (core/progress/user_stops.py).
    starts_subagents: bool = False

    # path_arg_name (2026-08-18, B2-1.1): the args_schema field name holding
    #   a filesystem path, for tools whose MUTATING/DESTRUCTIVE effect lands
    #   on that path (write/edit/delete). None (default) = this tool doesn't
    #   take a path or doesn't need the out-of-workspace approval gate.
    #   core/tools/dispatcher.py's _should_require_approval() reads this to
    #   generically find which argument to path-check, without hardcoding
    #   tool names.
    path_arg_name: Optional[str] = None

    # protected_path_args (2026-11-18, S-13): the args_schema field names that hold a filesystem path the user may have
    #   marked as protected (core/security/protected_paths.py). The dispatcher asks the user before a call whose path
    #   matches a protected pattern (and refuses it in an unattended run). Separate from path_arg_name on purpose: that
    #   one drives the out-of-workspace gate for mutating tools; this one applies to every tool that touches a path,
    #   reads included. Empty (default) = the tool is not checked.
    protected_path_args: Tuple[str, ...] = ()

    # approval_preview_max_len (2026-11-30, P-05a / Q-17): how many characters of a string argument the approval prompt shows.
    #   None (default) = APPROVAL_ARGS_PREVIEW_MAX_LEN (120). A tool whose argument IS the thing being approved (the body of a
    #   file, a replacement text, a system prompt, a script that will run unattended) sets it higher, so the user does not approve
    #   on a partial view. A guard test (tests/test_script_daemons_unit.py) requires it on every non-read-only tool that has a
    #   free-text content argument. The dispatcher hands it to the approval gate.
    approval_preview_max_len: Optional[int] = None

    # purpose_arg (2026-12-07): the argument that holds the model's own short reason for the call (e.g. shell's `description`).
    #   The approval prompt shows it as `purpose`, labelled as the model's words: it is never checked
    #   against what the call does, so the command itself stays what the user approves. None: the plan step's title, else nothing.
    purpose_arg: Optional[str] = None

    @classmethod
    def refusal(cls, args: Dict[str, Any], execution: Any) -> Optional[Dict[str, Any]]:
        """
        The result this tool would give for a call it will refuse whatever the user says (2026-12-07: the shell's safety check refused
        a command only after the user had approved it). The dispatcher asks before any approval or risk prompt and, when there is one,
        answers with it at once: the user is never asked to approve a call that cannot run. Must change nothing. None: no refusal.
        """
        return None

    # effects (2026-11-27, TR-09): what a call of this tool changes, so a rewind knows what it can put back. REQUIRED for
    #   every tool whose authority is not READ_ONLY (registration fails without it, core/restore/effects.py). Values:
    #     "file"      a file or folder on disk, named by effect_path_args (or effect_paths()): a before-image is saved
    #     "entity"    something EVA keeps (a daemon, a memory fact, ...): an undo handler is registered under the tool's
    #                 name in core/restore/undo.py
    #     "external"  something outside EVA that cannot be undone (an HTTP POST, a git commit): listed, never undone
    #     "shell"     arbitrary files changed by a command: a before/after scan of the included folders
    #     "none"      nothing that outlives the run (an in-memory scratch value)
    #   "unknown" marks a tool whose effects cannot be known (MCP tools): listed as one line per tool.
    effects: Tuple[str, ...] = ()
    effect_path_args: Tuple[str, ...] = ()       # the args_schema fields holding the path(s) a "file" effect changes
    # effect_line: the neutral line shown in the rewind dialog and in "Already done outside this conversation". Built from the
    #   tool's own argument names only ({url}, {path}); each value is cut to ~80 characters and quoted (S-16: data).
    effect_line: Optional[str] = None

    @classmethod
    def effect_paths(cls, execution, arguments: Dict[str, Any]) -> list:
        """Paths a "file" effect will change. The default reads effect_path_args; a tool with a computed path overrides it."""
        from utils.workspace import resolve_path_for_user  # noqa: PLC0415
        out = []
        for name in cls.effect_path_args:
            raw = (arguments or {}).get(name)
            if isinstance(raw, str) and raw.strip():
                out.append(resolve_path_for_user(
                    getattr(execution, "user_id", None), raw, getattr(execution, "conversation_id", None),
                    getattr(execution, "project_workspace", None)))
        return out

    async def run(self, args: Dict[str, Any]) -> ToolResult:
        raise NotImplementedError
