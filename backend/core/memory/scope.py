# core/memory/scope.py
"""
The agent-memory scope of a conversation (one rule, in one place).

A conversation's agent memory scope IS its project. A conversation outside a project has no automatic agent-memory scope:
nothing is injected into its prompt and nothing is saved for it by the extractor. (The model can still use the memory tools,
which take an explicit ``scope_key``.)

History: the scope used to be ``session.agent_scope_key`` first, then the project (B-076). The session key was one account-wide
setting with no UI, it beat the project for every conversation, and nothing used it that the project did not cover, so it was
removed from the decision (Q-02 follow-up, 2026-11-30). ``agent_scope_key`` is still accepted and returned by the session
endpoints so existing clients do not break, but it is ignored.

Not affected by this rule, by design: subagents (delegate, parallel_delegate, coordinate) and daemon runs build their own
engine with no memory provider; they reach memory only through the memory tools.
"""

from __future__ import annotations

from typing import Optional


def agent_scope_for(project_id: Optional[str]) -> Optional[str]:
    """The agent-memory scope key of a conversation in ``project_id`` (None when it is in no project)."""
    return project_id or None


# Names of the memory tools a daemon's tool list may contain.
_MEMORY_TOOLS = frozenset({"memory_store", "memory_recall"})


def project_memory_hint(project_id: Optional[str], tools) -> str:
    """
    A short paragraph for the system prompt of a daemon that is linked to a project, telling it where the project's agent
    memory is and how to use it. Daemons get no automatic memory (they run with no memory provider, by design: a scheduled run
    must not pay for it on every run), so this is how a project daemon finds the project's memory with the memory tools.

    Empty when the daemon is in no project, or when its tool list is a whitelist that holds neither memory tool (an empty list
    means "all tools", as everywhere else for daemons).
    """
    scope = agent_scope_for(project_id)
    if not scope:
        return ""
    if tools and not (_MEMORY_TOOLS & set(tools)):
        return ""
    return (
        "## Project memory\n"
        f"This project's agent-memory scope key is `{scope}`. `memory_store(scope='agent', ...)` saves there by default, so "
        "conversations in the project will see what you store. To look something up, call "
        f"`memory_recall(scope='agent', scope_key='{scope}', query='...')`."
    )


def with_project_memory_hint(system_prompt: str, project_id: Optional[str], tools) -> str:
    """``system_prompt`` with the project memory hint appended (unchanged when there is none)."""
    hint = project_memory_hint(project_id, tools)
    return f"{system_prompt}\n\n{hint}" if hint else system_prompt
