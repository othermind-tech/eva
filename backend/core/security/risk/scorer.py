# core/security/risk/scorer.py
"""
S-12: the deterministic risk of one tool call: LOW, MEDIUM or HIGH, with the reasons in plain words.

This is the floor of the risk gate. It uses no model and no network, so it works the same on every provider and cannot be talked
out of its answer by text in a page. What it reads:

  * the tool: its authority tier and what it does to the world (its declared effects: ``shell``, ``external``, ``file``, ...)
  * a shell command, read for what it can do (core/security/risk/shell_analysis.py), including what it hides
  * the arguments of the tools that act outside EVA (an upload, a force push, a post to a public address)
  * what the run has read from outside EVA (core/security/risk/taint.py): after a web page or an external MCP server's answer, a
    call that can act outside EVA is one step riskier, because text in that content could be steering it (S-18)

A decision model (core/security/risk/analyzers.py) may raise this, never lower it. READ_ONLY tools are never scored: they are
never gated.

What it does not do: judge a file's content, a wrong answer, or code in a script file that was written earlier (only inline code and
the command line are read). Those are limits of a rule reader, written down in the tracker (S-12).
"""

from __future__ import annotations

import ipaddress
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set
from urllib.parse import urlparse

from core.security.risk.shell_analysis import HIGH, LOW, MEDIUM, NAMES, analyze_command

logger = logging.getLogger(__name__)

SHELL_TOOLS = {"shell": "cmd", "background_process": "command"}
_LOCAL_NAMES = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}
_TAINT_SENSITIVE_EFFECTS = {"shell", "external", "unknown"}
_LOCAL_GIT = {"git_add", "git_commit", "git_branch", "git_checkout"}          # they change the local repository only; git_push is what goes out
_QUIET_EXTERNAL = {"trigger_daemon", "send_agent_message"} | _LOCAL_GIT      # they stay inside EVA (or the local repository)


@dataclass
class Assessment:
    risk: int = LOW
    reasons: List[str] = field(default_factory=list)
    source: str = "rules"                       # "rules", or the name of the analyzer that raised it
    opaque: bool = False                        # something in the call could not be read
    raised_by_taint: bool = False

    @property
    def name(self) -> str:
        return NAMES[self.risk]

    def raise_to(self, level: int, reason: str) -> None:
        if level > self.risk:
            self.risk = level
        if reason and reason not in self.reasons:
            self.reasons.append(reason)


@dataclass
class RiskContext:
    tool_name: str
    tool_cls: Any
    arguments: Dict[str, Any]
    user_patterns: Sequence[str] = ()
    untrusted_origins: Set[str] = field(default_factory=set)
    execution_mode: str = "conversational"
    scripts: Dict[str, str] = field(default_factory=dict)       # script files the command runs, read by the gate (files.py)


def _effects(tool_cls: Any) -> Set[str]:
    return {str(e) for e in (getattr(tool_cls, "effects", ()) or ())}


def _authority_value(tool_cls: Any) -> str:
    return str(getattr(getattr(tool_cls, "authority", None), "value", "") or "").lower()


def _is_public_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return True
    if not host:
        return True
    if host in _LOCAL_NAMES or host.endswith(".localhost") or host.endswith(".local") or host.endswith(".internal"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return not (ip.is_private or ip.is_loopback or ip.is_link_local)
    except ValueError:
        return True


def command_of(tool_name: str, tool_cls: Any, arguments: Optional[Dict[str, Any]]) -> Any:
    """The shell command a call carries (the `cmd` of the shell tool, the `command` of background_process, or of any tool with the shell effect), or None."""
    args = arguments or {}
    arg_name = SHELL_TOOLS.get(tool_name)
    if arg_name is not None or ("shell" in _effects(tool_cls) and (args.get("cmd") or args.get("command"))):
        return args.get(arg_name or "cmd") or args.get("command") or args.get("cmd") or None
    return None


def _protected_check(user_patterns: Sequence[str]):
    from core.security import protected_paths  # noqa: PLC0415

    def check(path_text: str) -> Optional[str]:
        hit = protected_paths.check(path_text, list(user_patterns or ()))
        return hit.pattern if hit else None
    return check


def assess(ctx: RiskContext) -> Assessment:
    """The deterministic assessment of one call. Never raises: a failure here is itself reported as risky."""
    a = Assessment()
    try:
        _assess(ctx, a)
    except Exception:  # noqa: BLE001
        logger.warning("Risk scoring failed for %s; treating the call as risky", ctx.tool_name, exc_info=True)
        a = Assessment(HIGH, ["The call could not be checked, so it is treated as risky."], opaque=True)
    return a


def _assess(ctx: RiskContext, a: Assessment) -> None:
    authority = _authority_value(ctx.tool_cls)
    if authority == "read_only" or not authority:
        return
    effects = _effects(ctx.tool_cls)
    args = ctx.arguments or {}
    name = ctx.tool_name

    if authority == "destructive":
        a.raise_to(MEDIUM, "It is a tool that permanently removes or overwrites data.")

    # --- shell commands: read the command ---
    cmd = command_of(name, ctx.tool_cls, args)
    if cmd:
        verdict = analyze_command(cmd, _protected_check(ctx.user_patterns), ctx.scripts)
        for s in verdict.signals:
            if s.level >= MEDIUM:
                a.raise_to(s.level, s.reason)
        a.opaque = a.opaque or verdict.opaque

    # --- tools that act outside EVA ---
    if name == "git_push":
        if args.get("force") or args.get("force_with_lease") or args.get("delete"):
            a.raise_to(HIGH, "It overwrites or deletes history on the remote (a forced push).")
        else:
            a.raise_to(MEDIUM, "It sends commits to a remote repository.")
    elif name == "http_post":
        url = str(args.get("url") or "")
        if _is_public_url(url):
            a.raise_to(MEDIUM, "It sends data to a web address outside this machine.")
    elif "external" in effects and name not in _QUIET_EXTERNAL:
        a.raise_to(MEDIUM, "It acts on something outside EVA.")
    if "unknown" in effects:
        a.raise_to(MEDIUM, "It is a tool from an external server; EVA cannot see what it does.")

    # --- S-18: what the run has read from outside EVA makes an outward-acting call one step riskier ---
    if ctx.untrusted_origins and (effects & _TAINT_SENSITIVE_EFFECTS) and name not in _QUIET_EXTERNAL:
        origins = ", ".join(sorted(ctx.untrusted_origins))
        before = a.risk
        a.risk = min(HIGH, a.risk + 1)
        a.raised_by_taint = a.risk > before
        a.reasons.append(f"This run has just read content from outside EVA ({origins}); text in it could be steering this action.")
    # an unreadable command is high whatever else is true
    if a.opaque:
        a.risk = HIGH
    a.reasons = a.reasons[:6]
