# tools/default/ask_user_tool.py
#
# UX-03 (2026-12-06): the model asks the user a question in the middle of a run and waits for the answer.
#
# One blocking tool call, 1 to 4
# multiple-choice questions, a free-text "Other" and a skip always available on the card, the answer comes back as the tool's result.
# core/execution/question_gate.py does the pausing, the events and the record; this file is the model's side of it.
#
# Authority READ_ONLY: it changes nothing but what the user is shown, so it is never put to the user for approval (the question IS the
# interaction) and never judged by the risk gate. interactive_only: it exists only in a run that has a user (a chat, a plan run); a
# daemon, a subagent and a background helper never get it. A daemon decides for itself, or says in its result what it could not decide.

import re
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

import config.settings as _settings
from core.execution import question_gate as _gate
from core.tools.base import ToolBase, ToolResult, ToolAuthority
from core.tools.registry import default_tool


class QuestionOption(BaseModel):
    label: str = Field(..., description="The choice, in one to five words (at most 60 characters).")
    description: str = Field("", description="What choosing it means or what follows from it (at most 300 characters).")


class QuestionItem(BaseModel):
    question: str = Field(..., description="The whole question, written so it can be understood alone (at most 500 characters).")
    header: str = Field(..., description="A very short label for the question (at most 12 characters), e.g. 'Database'.")
    options: List[QuestionOption] = Field(..., description="Two to four choices. The user can always type something else or skip.")
    multi_select: bool = Field(False, description="True when the user may choose more than one option.")


class AskUserArgs(BaseModel):
    questions: List[QuestionItem] = Field(..., description="One to four questions, each with two to four options.")


# 2026-12-07 (found by the frontend's live test): a plan run asked a skipped question again in a step of its own, then again
# together with the other one, until the user pressed Stop. A question is now asked once per run: what the user did with it
# (answered, skipped, or skipped the set) is kept on the run, and asking it again gives that back instead of asking. A question
# that timed out may be asked again (the user may have been away). Matched by its words (case, spacing and punctuation aside),
# or by the same header with the same options (a reworded copy).
_WORDS = re.compile(r"[^a-z0-9]+")


def _key_text(q: Dict[str, Any]) -> str:
    return _WORDS.sub(" ", str(q.get("question") or "").lower()).strip()


def _key_card(q: Dict[str, Any]) -> Tuple[str, Tuple[str, ...]]:
    return (str(q.get("header") or "").strip().lower(), tuple(sorted(str(o.get("label") or "").strip().lower() for o in q.get("options") or [])))


def _memory(execution: Any) -> Dict[str, Any]:
    memo = getattr(execution, "asked_questions", None)
    if not isinstance(memo, dict):
        memo = {"by_text": {}, "by_card": {}}
        try:
            execution.asked_questions = memo
        except Exception:  # noqa: BLE001 -- an execution that takes no attribute simply has no memory
            pass
    return memo


def _earlier(memo: Dict[str, Any], q: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return memo["by_text"].get(_key_text(q)) or memo["by_card"].get(_key_card(q))


def _remember(memo: Dict[str, Any], questions: List[Dict[str, Any]], result: Dict[str, Any]) -> None:
    outcome = result.get("outcome")
    if outcome not in ("answered", "dismissed"):
        return                                              # timed out or stopped: nothing the user decided
    answers, skipped, reply = result.get("answers") or {}, set(result.get("skipped") or []), result.get("response")
    for q in questions:
        text = q["question"]
        if outcome == "dismissed" or text in skipped:
            entry = {"state": "skipped", "question": text}
        elif text in answers:
            entry = {"state": "answered", "question": text, "answer": answers[text]}
        elif reply:
            entry = {"state": "replied", "question": text, "response": reply}
        else:
            continue
        memo["by_text"][_key_text(q)] = entry
        memo["by_card"][_key_card(q)] = entry


def _minutes(seconds: int) -> str:
    n = max(1, round(seconds / 60))
    return f"{n} minute{'s' if n != 1 else ''}"


def for_the_model(result: Dict[str, Any]) -> Dict[str, Any]:
    """What the model reads back: the answers, or why there are none and what to do about it."""
    outcome = result.get("outcome")
    out: Dict[str, Any] = {"outcome": outcome}
    if outcome == "answered":
        if result.get("answers"):
            out["answers"] = result["answers"]
        if result.get("response"):
            out["response"] = result["response"]
            out["note"] = "The user replied in their own words instead of (or as well as) choosing: read 'response' as what they said."
        if result.get("skipped"):
            out["skipped"] = list(result["skipped"])
            out["skipped_note"] = ("The user chose not to answer the questions in 'skipped'. Decide those yourself with what you know, or "
                                   "say what you need from them. Do not ask them again straight away.")
    elif outcome == "dismissed":
        out["note"] = ("The user chose not to answer. Decide yourself with what you know, or stop and say exactly what you need "
                       "from them. Do not ask the same question again straight away.")
    elif outcome == "timed_out":
        out["note"] = (f"The user did not answer within {_minutes(_settings.QUESTION_TIMEOUT_SECONDS)}; they may be away. Carry on with your "
                       "best judgment, and say what you assumed, or stop and say what you need. You may ask again later.")
    else:                                                   # cancelled: the run is being stopped; this is rarely read
        out["note"] = "The user stopped the run while it waited for the answer."
    return out


@default_tool(
    name="ask_user",
    description=(
        "Ask the user one to four multiple-choice questions in the middle of your work, and wait for the answers. Use it ONLY when you "
        "are blocked on a decision that really is the user's (a preference, a requirement, a choice between approaches) and you cannot "
        "settle it from the conversation, the files or the tools. Do not use it for something you can find out yourself, to ask "
        "permission to go on (tool approvals and plan approval exist for that), or to ask whether your work is finished. Each question "
        "needs a short header, two to four options (a label and what it means), and multi_select when several may be chosen. Put your "
        "recommended option first and end its label with '(Recommended)'. Write each question so it can be understood alone: the user "
        "may see only the question. The user can always type a different answer or skip. You get the answers back; if they skip or "
        "do not answer in time you are told so, and then you decide yourself or stop and say what you need. Ask as few questions as "
        "you can, in one call. Not available in background runs."
    ),
    args_schema=AskUserArgs,
    authority=ToolAuthority.READ_ONLY,
    category="general",
    summary="Ask the user one to four multiple-choice questions and wait for the answers (only when blocked on a decision that is theirs).",
)
class AskUserTool(ToolBase):
    interactive_only = True        # only in a run that has a user: not in a daemon, a subagent or a background helper
    # The dispatcher's wall-clock limit for a tool would cut a question that waits for the user (and then ask it again): the limit is
    # the question's own time-out plus a margin.
    execution_timeout_seconds = _settings.QUESTION_TIMEOUT_SECONDS + 600

    async def run(self, args: Dict[str, Any]) -> ToolResult:
        execution = getattr(self, "execution", None)
        if execution is None:
            return ToolResult(result={"error": "ask_user: no run is active, so there is nobody to ask."})
        try:
            questions = _gate.normalise_questions(args.get("questions"))
        except _gate.QuestionError as exc:
            return ToolResult(result={"error": str(exc)})
        memo = _memory(execution)
        earlier = {q["question"]: _earlier(memo, q) for q in questions}
        new = [q for q in questions if not earlier[q["question"]]]
        if new:
            result = await _gate.gate_question(execution, new, call_id=getattr(self, "call_id", None))
            _remember(memo, new, result)
        else:
            result = {"outcome": "answered", "answers": {}, "response": None, "skipped": []}
        repeated = [(q, e) for q, e in ((q, earlier[q["question"]]) for q in questions) if e]
        if not repeated:
            return ToolResult(result=for_the_model(result))
        # Some (or all) of these were asked before in this run: give back what the user did then, and never ask them again
        if result.get("outcome") in ("answered", "dismissed"):
            answers = dict(result.get("answers") or {})
            skipped = list(result.get("skipped") or []) + ([q["question"] for q in new] if result.get("outcome") == "dismissed" else [])
            replies = [result["response"]] if result.get("response") else []
            for q, e in repeated:
                if e["state"] == "answered":
                    answers[q["question"]] = e["answer"]
                elif e["state"] == "replied":
                    replies.append(e["response"])
                else:
                    skipped.append(q["question"])
            merged = {"outcome": "answered" if (answers or replies) else "dismissed", "answers": answers,
                      "response": " / ".join(dict.fromkeys(replies)) or None, "skipped": skipped if (answers or replies) else []}
            out = for_the_model(merged)
            if merged["outcome"] == "dismissed" and skipped:
                out["skipped"] = skipped
        else:
            out = for_the_model(result)                     # the new ones timed out or the run was stopped
        out["already_asked"] = [q["question"] for q, _e in repeated]
        out["already_asked_note"] = ("You already asked the questions in 'already_asked' earlier in this run, so they were not asked "
                                     "again: what the user did then is given here. A question the user skipped stays skipped: decide it "
                                     "yourself. Do not ask any of them again in this run.")
        return ToolResult(result=out)
