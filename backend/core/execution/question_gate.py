# core/execution/question_gate.py
"""
A question the model asks the user in the middle of a run (UX-03, 2026-12-06): the ``ask_user`` tool.

Built the way EVA's other
waits are built (core/execution/step_extension.py is the model for this file):

  * a blocking tool call: the run pauses AT the call, the answer is the tool's result, the run goes on;
  * 1 to 4 questions per call, each with a short header, 2 to 4 options (label, description) and a multi-select flag; the user can
    always type something else ("Other") or skip;
  * Stop ends the wait (the same watch as the other pauses);
  * nobody answering does NOT end the run (unlike a plan or tool approval): the model is told the user may be away and carries on
    with its own judgment or stops; a skip says the user chose not to answer.

Signalling (the same mailbox idiom as the other gates, through the broker):
  gate_question()   -> blpop("question_answer:{token}")
  resolve_question() -> rpush("question_answer:{token}", json)
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Dict, List, Optional
from uuid import uuid4

from core.execution.gate_markers import GATE_KIND_QUESTION, delete_gate_marker, write_gate_marker
from core.execution.models import ExecutionStatus
from core.execution.redis_registry import redis_execution_registry
from core.execution.state_machine import ExecutionStateMachine
import config.settings as _settings

logger = logging.getLogger(__name__)

MIN_QUESTIONS, MAX_QUESTIONS = 1, 4
MIN_OPTIONS, MAX_OPTIONS = 2, 4
MAX_HEADER = 12
MAX_QUESTION_CHARS = 500
MAX_LABEL_CHARS = 60
MAX_DESCRIPTION_CHARS = 300
MAX_ANSWER_CHARS = 2000
MAX_PICKS = 10

OUTCOMES = ("answered", "dismissed", "timed_out", "cancelled")
_ENDED = ("cancelled", "aborted", "failed", "completed")        # broker statuses of a run that is over


class QuestionError(ValueError):
    """The questions the model sent, or the answer the user sent, are not valid; the message says what to change."""


def _pending_key(token: str) -> str:
    return f"question_pending:{token}"


def _answer_key(token: str) -> str:
    return f"question_answer:{token}"


# ---------------------------------------------------------------------------------------------------------------------
# What is asked, and what is answered: checked before anything is shown or accepted
# ---------------------------------------------------------------------------------------------------------------------

def normalise_questions(raw: Any) -> List[Dict[str, Any]]:
    """A clean copy of the questions the model sent, or QuestionError saying what to fix (the model reads it and tries again)."""
    if not isinstance(raw, list) or not (MIN_QUESTIONS <= len(raw) <= MAX_QUESTIONS):
        raise QuestionError(f"Send {MIN_QUESTIONS} to {MAX_QUESTIONS} questions in 'questions'.")
    out: List[Dict[str, Any]] = []
    seen = set()
    for n, item in enumerate(raw, 1):
        if hasattr(item, "model_dump"):
            item = item.model_dump()
        if not isinstance(item, dict):
            raise QuestionError(f"Question {n} must be an object with question, header and options.")
        text = str(item.get("question") or "").strip()
        header = str(item.get("header") or "").strip()
        if not text or len(text) > MAX_QUESTION_CHARS:
            raise QuestionError(f"Question {n}: 'question' is required, at most {MAX_QUESTION_CHARS} characters.")
        if text in seen:
            raise QuestionError(f"Question {n} repeats the text of an earlier question: every question needs its own text.")
        seen.add(text)
        if not header or len(header) > MAX_HEADER:
            raise QuestionError(f"Question {n}: 'header' is a short label of at most {MAX_HEADER} characters.")
        options_raw = item.get("options")
        if not isinstance(options_raw, list) or not (MIN_OPTIONS <= len(options_raw) <= MAX_OPTIONS):
            raise QuestionError(f"Question {n}: give {MIN_OPTIONS} to {MAX_OPTIONS} options (the user can always type another answer).")
        options, labels = [], set()
        for m, opt in enumerate(options_raw, 1):
            if hasattr(opt, "model_dump"):
                opt = opt.model_dump()
            label = str((opt or {}).get("label") or "").strip() if isinstance(opt, dict) else ""
            description = str((opt or {}).get("description") or "").strip() if isinstance(opt, dict) else ""
            if not label or len(label) > MAX_LABEL_CHARS:
                raise QuestionError(f"Question {n}, option {m}: 'label' is required, a few words, at most {MAX_LABEL_CHARS} characters.")
            if label in labels:
                raise QuestionError(f"Question {n}: two options are called '{label}'.")
            if len(description) > MAX_DESCRIPTION_CHARS:
                raise QuestionError(f"Question {n}, option '{label}': 'description' is at most {MAX_DESCRIPTION_CHARS} characters.")
            labels.add(label)
            options.append({"label": label, "description": description})
        out.append({"question": text, "header": header, "options": options, "multi_select": bool(item.get("multi_select"))})
    return out


def check_answer(questions: List[Dict[str, Any]], answers: Optional[Dict[str, Any]], response: Optional[str], dismiss: bool,
                 skipped: Optional[List[Any]] = None) -> Dict[str, Any]:
    """
    The user's answer, checked against the questions: {"dismiss", "answers", "response", "skipped"} ready for the model, or QuestionError.

    ``answers`` maps a question's text to a string (single choice) or a list of strings (multi-select); each is an option's label
    or anything the user typed ("Other"). ``skipped`` lists the questions the user chose not to answer (2026-12-07: the card's Skip
    moves to the next question). Every question must be answered or skipped; one in both is an error. All of them skipped is the
    same as skipping the whole set (``dismiss``). ``response`` is a free reply instead of picking.
    """
    if dismiss:
        return {"dismiss": True, "answers": {}, "response": None, "skipped": []}
    if skipped is None:
        skipped = []
    if not isinstance(skipped, list) or not all(isinstance(s, str) for s in skipped):
        raise QuestionError("'skipped' is a list of the questions' texts.")
    asked_texts = [q["question"] for q in questions]
    for key in skipped:
        if key not in asked_texts:
            raise QuestionError(f"'{key}' in 'skipped' is not one of the questions asked.")
    skip_set = set(skipped)
    reply = (response or "").strip() or None
    if reply and len(reply) > MAX_ANSWER_CHARS:
        raise QuestionError(f"'response' is at most {MAX_ANSWER_CHARS} characters.")
    answers = answers or {}
    if not isinstance(answers, dict):
        raise QuestionError("'answers' maps each question's text to its answer.")
    asked = {q["question"]: q for q in questions}
    # Checked before anything is decided from the skips (found live, 2026-12-07: an answer that also listed every question as skipped
    # was taken as "skip all" while the API reported "answered")
    for key in answers:
        if key not in asked:
            raise QuestionError(f"'{key}' is not one of the questions asked.")
        if key in skip_set:
            raise QuestionError(f"The question '{key}' is both answered and skipped.")
    if questions and skip_set >= set(asked_texts) and not reply:
        return {"dismiss": True, "answers": {}, "response": None, "skipped": []}      # every question skipped: the same as skipping the set
    if reply and not answers:
        # a free reply stands in for the answers; the questions the user skipped stay named, so the model knows which ones they left
        return {"dismiss": False, "answers": {}, "response": reply, "skipped": [t for t in asked_texts if t in skip_set]}
    clean: Dict[str, Any] = {}
    for q in questions:
        key = q["question"]
        if key in skip_set:
            continue
        if key not in answers:
            raise QuestionError(f"The question '{key}' has no answer (answer it, or list it in 'skipped').")
        value = answers[key]
        if q["multi_select"]:
            picks = value if isinstance(value, list) else [value]
            picks = [str(p).strip() for p in picks if str(p).strip()]
            if not picks:
                raise QuestionError(f"The question '{key}' needs at least one answer.")
            if len(picks) > MAX_PICKS or any(len(p) > MAX_ANSWER_CHARS for p in picks):
                raise QuestionError(f"The question '{key}': at most {MAX_PICKS} answers of {MAX_ANSWER_CHARS} characters.")
            clean[key] = picks
        else:
            if isinstance(value, list) or value is None or not str(value).strip():
                raise QuestionError(f"The question '{key}' takes one answer, as text.")
            text = str(value).strip()
            if len(text) > MAX_ANSWER_CHARS:
                raise QuestionError(f"The question '{key}': at most {MAX_ANSWER_CHARS} characters.")
            clean[key] = text
    return {"dismiss": False, "answers": clean, "response": reply, "skipped": [t for t in asked_texts if t in skip_set]}


# ---------------------------------------------------------------------------------------------------------------------
# The wait
# ---------------------------------------------------------------------------------------------------------------------

async def _heartbeat(execution_id: str, pending_key: str, extended_ttl: int) -> None:
    """Keep the run's broker keys alive while it waits (a question may wait up to an hour)."""
    client = await redis_execution_registry.connect()
    while True:
        await asyncio.sleep(_settings.APPROVAL_HEARTBEAT_INTERVAL_SECONDS)
        try:
            await client.expire(f"execution:{execution_id}", extended_ttl)
            await client.expire(pending_key, extended_ttl)
        except Exception:  # noqa: BLE001 -- a missed refresh only matters if the wait is very long
            pass


async def gate_question(execution: Any, questions: List[Dict[str, Any]], *, call_id: Optional[str] = None,
                        timeout_seconds: Optional[int] = None) -> Dict[str, Any]:
    """
    Show ``questions`` (already normalised) to the user and pause the run until they answer, skip, time out, or the run is stopped.

    Returns {"outcome": answered | dismissed | timed_out | cancelled, "answers": {...}, "response": str | None}. The run is back to
    RUNNING afterwards, except after a Stop (its cancel token is set, so it ends as cancelled).
    """
    timeout = int(timeout_seconds if timeout_seconds is not None else _settings.QUESTION_TIMEOUT_SECONDS)
    execution_id = getattr(execution, "execution_id", "") or ""
    token = str(uuid4())
    extended_ttl = timeout + 120
    expires_at = time.time() + timeout

    client = await redis_execution_registry.connect()
    pending_key = _pending_key(token)
    await client.setex(pending_key, extended_ttl, "1")

    # What GET /executions/running shows for a run that waits: a window opened again shows the card without waiting for an event.
    try:
        await client.hset(f"execution:{execution_id}", mapping={
            "pending_question_token": token, "pending_question_json": json.dumps(questions, ensure_ascii=False),
            "pending_question_expires_at": str(expires_at), "pending_question_call_id": call_id or "",
        })
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Question] could not write the pending question to the execution hash: %s", exc)

    moved = False
    try:
        ExecutionStateMachine.assert_transition_allowed(execution_id, execution.status, ExecutionStatus.AWAITING_INPUT)
        execution.status = ExecutionStatus.AWAITING_INPUT
        await redis_execution_registry.mark_execution_awaiting_input(execution_id)
        moved = True
    except Exception as exc:  # noqa: BLE001 -- a run in a state that cannot pause still shows the card and waits
        logger.warning("[Question] run %s could not be moved to awaiting_input (%s); it waits anyway", execution_id, exc)

    write_gate_marker(execution_id=execution_id, conversation_id=execution.conversation_id, user_id=execution.user_id,
                      gate_kind=GATE_KIND_QUESTION, token=token)

    from core.broker import local_broker as _broker  # noqa: PLC0415
    from core.record.context import record_event  # noqa: PLC0415
    from core.tools.approval import _publish_gate_event  # noqa: PLC0415
    from core.execution.gate_wait import wait_for_decision  # noqa: PLC0415

    buffer = _broker.get_shadow_buffer(execution_id)
    heartbeat: Optional[asyncio.Task] = None
    outcome, answers, reply, skipped = "timed_out", {}, None, []
    task_cancelled = False
    try:
        # The announcements are inside the try: a Stop can land while they are written (the card is already on screen once the
        # first one is out), and the cleanup below must still run (found by the full suite, 2026-12-07: the marker was left).
        await buffer.append({"type": "question_required", "execution_id": execution_id, "question_token": token, "call_id": call_id,
                             "questions": questions, "expires_at": expires_at})
        await _publish_gate_event(execution, "execution.awaiting_input", summary="EVA has a question for you.",
                                  question_token=token, questions=questions, expires_at=expires_at)
        await record_event(execution, "gate", {"gate": "question", "event": "requested", "call_id": call_id, "questions": questions})
        heartbeat = asyncio.create_task(_heartbeat(execution_id, pending_key, extended_ttl))
        result, cancelled = await wait_for_decision(execution, client, _answer_key(token), timeout)
        if cancelled:
            outcome = "cancelled"
        elif result is not None:
            raw = result[1] if isinstance(result, (list, tuple)) else result
            payload = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
            if payload.get("dismiss"):
                outcome = "dismissed"
            else:
                outcome, answers, reply = "answered", payload.get("answers") or {}, payload.get("response")
                skipped = list(payload.get("skipped") or [])
    except asyncio.CancelledError:
        # A Stop cancels the running tool's own task (the engine's mid-tool-call cancel), and this wait runs inside that task: the
        # other gates run before the tool starts, so they never meet this. Do all the bookkeeping below (the marker, the pending
        # state, the record, the feed), then let the cancel go on (found live: the marker and the pending state were left behind).
        outcome, task_cancelled = "cancelled", True
    except Exception as exc:  # noqa: BLE001 -- the run must not stay stuck at a question it cannot read
        logger.error("[Question] error while waiting for the answer; treating it as unanswered: %s", exc, exc_info=exc)
        outcome = "timed_out"
    finally:
        if heartbeat is not None:
            heartbeat.cancel()
            try:
                await heartbeat
            except asyncio.CancelledError:
                pass

    try:
        await client.delete(pending_key)
        await client.delete(_answer_key(token))
        await client.hdel(f"execution:{execution_id}", "pending_question_token", "pending_question_json",
                          "pending_question_expires_at", "pending_question_call_id")
    except Exception:  # noqa: BLE001
        pass
    delete_gate_marker(execution_id)

    await record_event(execution, "gate", {
        "gate": "question", "event": "resolved", "call_id": call_id, "questions": questions, "outcome": outcome,
        "answers": answers, "response": reply, "skipped": skipped, "timed_out": outcome == "timed_out", "cancelled": outcome == "cancelled"})
    await buffer.append({"type": "question_resolved", "execution_id": execution_id, "question_token": token, "outcome": outcome,
                         "answers": answers, "response": reply, "skipped": skipped})
    await _publish_gate_event(
        execution, "execution.input_resolved",
        summary={"answered": "The question was answered.", "dismissed": "The question was skipped.",
                 "timed_out": "The question was not answered in time.", "cancelled": "The run was stopped while it asked a question."}[outcome],
        question_token=token, outcome=outcome, skipped=skipped)

    # Back to running only if the run is still at the question: a run that was stopped meanwhile stays stopped (an answer that raced
    # the Stop must not bring a cancelled run back).
    if moved and (outcome == "cancelled" or execution.status == ExecutionStatus.AWAITING_INPUT):
        execution.status = ExecutionStatus.RUNNING
        if outcome != "cancelled":
            try:
                await redis_execution_registry.mark_execution_resumed(execution_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[Question] could not put the broker status back to running: %s", exc)
    if outcome == "cancelled":
        execution.cancel_token.cancelled = True          # a stopped run is cancelled, whatever it was doing
    if task_cancelled:
        raise asyncio.CancelledError()                   # the bookkeeping is done: the cancel of the tool's task goes on
    return {"outcome": outcome, "answers": answers, "response": reply, "skipped": skipped}


async def resolve_question(execution_id: str, token: str, *, answers: Optional[Dict[str, Any]] = None,
                           response: Optional[str] = None, dismiss: bool = False, skipped: Optional[List[Any]] = None) -> bool:
    """
    The user's answer reaches the waiting run. Returns False when the question is unknown, already answered or timed out;
    raises QuestionError (the API answers 422) when the answer does not fit the questions. The check happens before the run is told.
    """
    client = await redis_execution_registry.connect()
    data = await client.hgetall(f"execution:{execution_id}") or {}
    if data.get("pending_question_token") != token or not await client.exists(_pending_key(token)):
        return False
    if data.get("status") in _ENDED:                    # a run that was stopped (or failed) takes no answer: its wait is ending
        return False
    try:
        questions = json.loads(data.get("pending_question_json") or "[]")
    except ValueError:
        questions = []
    clean = check_answer(questions, answers, response, dismiss, skipped)
    await client.rpush(_answer_key(token), json.dumps(clean, ensure_ascii=False))
    await client.expire(_answer_key(token), 120)
    await client.delete(_pending_key(token))
    logger.info("[Question] answered", extra={"execution_id": execution_id, "dismissed": clean["dismiss"]})
    return True
