# core/security/risk/gate.py
"""
S-12 / S-18: the risk gate the dispatcher calls before a tool runs.

``assess_call`` returns the assessment when the call must be put to the user (or refused in an unattended run) and None when it may go
on. The decision is: the user's ``risk_guard`` setting (``off`` | ``high`` (default) | ``medium``) sets the threshold; the rule-based
scorer gives the floor; a configured decision analyzer (core/security/risk/analyzers.py) may raise it; the call is gated when the
result reaches the threshold. READ_ONLY tools are never gated. The dispatcher turns a gated call into an approval prompt with scope
``risk`` and the reasons as its note, or a refusal for a daemon (nobody is there to ask).

This is in addition to, not instead of, the forced gates for a path outside the workspace, a protected path and a project's policies,
and the blocks in core/shell/safety.py.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from core.security.risk import analyzers, files, taint
from core.security.risk.scorer import Assessment, RiskContext, assess, command_of
from core.security.risk.shell_analysis import HIGH, LOW, MEDIUM, NAMES

logger = logging.getLogger(__name__)

GUARD_VALUES = ("off", "high", "medium")
DEFAULT_GUARD = "high"
_THRESHOLDS = {"high": HIGH, "medium": MEDIUM}


def normalise_guard(value: Any) -> str:
    v = str(value or "").strip().lower()
    return v if v in GUARD_VALUES else DEFAULT_GUARD


def threshold_for(guard: Any) -> Optional[int]:
    """The level at which a call is gated, or None when the guard is off."""
    return _THRESHOLDS.get(normalise_guard(guard))


def explain(a: Assessment) -> str:
    """The note shown with the approval prompt: the level and why, in one short paragraph."""
    why = " ".join(r if r.endswith((".", "!", "?")) else r + "." for r in a.reasons) or "It was judged risky."
    return f"Risk: {a.name}. {why}"


def refusal(tool_name: str, a: Assessment) -> str:
    return (f"'{tool_name}' was not run: it looks {a.name}-risk and needs the user's approval, which is not possible in an unattended run. "
            + " ".join(a.reasons[:3]))


async def assess_call(tool_cls: Any, tool_name: str, arguments: Optional[Dict[str, Any]], execution_obj: Any, user_id: str,
                      session: Optional[Dict[str, Any]] = None) -> Optional[Assessment]:
    """The assessment of a call that must be gated, or None. Never raises: a failure here must not stop a run (it is logged)."""
    try:
        if session is None:
            from config.settings import get_user_session  # noqa: PLC0415
            session = get_user_session(user_id) or {}
        threshold = threshold_for(session.get("risk_guard"))
        if threshold is None:
            return None
        # A shell command: read the script files it runs, and notice a file an earlier command downloaded (files.py).
        scripts, extra_origins = {}, set()
        command = command_of(tool_name, tool_cls, arguments)
        if command:
            scripts, extra_origins = await files.prepare(execution_obj, user_id, command, arguments)
        ctx = RiskContext(
            tool_name=tool_name, tool_cls=tool_cls, arguments=dict(arguments or {}),
            user_patterns=list(session.get("protected_paths") or []),
            untrusted_origins=taint.origins_of(execution_obj) | extra_origins,
            execution_mode=str(getattr(execution_obj, "execution_mode", "conversational") or "conversational"),
            scripts=scripts,
        )
        floor = assess(ctx)
        final = floor
        config = session.get("decision_analyzer")
        if analyzers.wants_opinion(config, floor, threshold):
            verdict = await analyzers.consult(config, ctx, floor, user_id, getattr(execution_obj, "initial_message", None))
            final = analyzers.combine(floor, verdict)
        if final.risk >= threshold:
            logger.info("Risk gate: call needs approval", extra={"tool_name": tool_name, "risk": NAMES[final.risk], "source": final.source,
                                                              "tainted": bool(ctx.untrusted_origins), "execution_mode": ctx.execution_mode})
            return final
        return None
    except Exception:  # noqa: BLE001
        logger.warning("Risk gate failed for %s; the call goes on under the other gates", tool_name, exc_info=True)
        return None
