# prompts/user_stops.py
"""
What the models are told when the user has stopped a delegation (core/progress/user_stops.py).

Two shapes: ``result_instruction`` goes into the tool result the delegating model reads, ``block`` into the prompts of a plan run (the later
steps, the step verifier, the re-planner and the closing check). The user's reason, when given, is quoted and can change what is asked
of the model: it may say how to do the work instead.

To change the wording, edit this file.
"""

from __future__ import annotations

from typing import Any, Optional

_OVERRIDES = "The user stopped this on purpose. Their stop overrides the earlier request to do this work."


def result_instruction(reason: Optional[str]) -> str:
    """The instruction carried by the result of a delegation the user stopped."""
    if reason:
        return (f'{_OVERRIDES} Their reason: "{reason}". Follow that reason: if it says how to do the work instead, do it that way and no '
                "other; if it does not, do not do the work again by any route. Say in your answer what was stopped and what you did about "
                "their reason.")
    return (f"{_OVERRIDES} Do not run it again, do not give it to another helper, and do not do the same thing yourself by another route "
            "(another tool, a shell command or a script). Carry on only with work that does not depend on it. In your answer, say what was "
            "stopped and is left undone, and ask the user whether they still want it done.")


_RULES = {
    "step": ("These were stopped on purpose, and a stop overrides the original request. Do not do that work again, by delegating it or "
             "yourself by any route, unless the user's reason says how to do it instead. Do the rest, and say plainly what was left undone "
             "because the user stopped it, asking whether they still want it done."),
    "verifier": ("Judge honestly whether this step's goal was met. If work is missing because the user stopped it, say that in your issues. "
                 "Do not suggest running it again."),
    "replan": ("A stop by the user is not a failure to work around. This overrides the rule that the first step should address the failed "
               "step. Do not include any step that does the stopped work again (delegated, done directly, or with another tool) unless the "
               "user's reason says how to do it instead. Keep every remaining step that does not need the stopped work, and leave out "
               "every step that does. Nothing in this run can wait for the user's answer, so plan no step that needs their reply. If "
               "nothing else is left, return exactly one step that tells the user what was stopped and asks whether they still want it "
               "done."),
    "plan_verifier": ("The user stopped this on purpose. If that leaves part of the goal undone, say in your message that the user stopped "
                      "it and ask whether they still want it done. Do not describe it as having failed by itself."),
}


def block(stops: Any, audience: str) -> str:
    """
    The section naming what the user stopped, for one kind of prompt; '' when there is nothing to say. A stop of an agent the user has
    since allowed to be started again is left out: telling a model not to do what the user has just approved would contradict them.
    """
    standing = [s for s in stops.items if s.agent_name not in stops.allowed] if stops is not None else []
    if not standing:
        return ""
    # (found live: without this line a model counted an entry as a second attempt on top of the one in the record of earlier steps)
    lines = ["## Stopped by the user in this run",
             "Each entry is one delegation, the same one any record of earlier steps shows as stopped; it is not a further attempt."]
    for stop in standing:
        line = f"- Helper '{stop.agent_name}'"
        if stop.task:
            line += f', which had been asked to: "{stop.task}"'
        if stop.reason:
            line += f'. The user\'s reason for stopping it: "{stop.reason}"'
        lines.append(line)
    lines.append("")
    lines.append(_RULES[audience])
    return "\n".join(lines)
