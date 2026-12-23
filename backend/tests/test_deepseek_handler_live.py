#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Live checks for the native DeepSeek handler (TR-05) against the REAL API. Not collected by pytest (it spends tokens).
Everything goes through providers/handlers/deepseek_handler.py -- LiteLLM is not involved anywhere.

STATUS: written together with the handler but NOT YET RUN -- no DeepSeek key was available. The handler encodes
DeepSeek's documented behaviour; this script is what confirms (or corrects) it. Store a key first:
    python -c "import getpass; from providers import credentials as c; c.set_api_key('deepseek', getpass.getpass('key: ').strip())"

Parts (choose with EVA_LIVE_PARTS, default all):
  1. model listing, key validation, balance and the model under test exists (plain GETs, no tokens);
  2. the two failure paths -- a wrong key and an unknown model -- are classified, the key is not echoed (no tokens);
  3. thinking on and off: the explicit ``thinking`` switch is accepted, reasoning streams only when on, usage carries the
     cache-hit figure (about 2 calls);
  4. TWO consecutive tool rounds through the real agent loop: both tool-round messages come back verbatim, the answer
     uses the result (about 3 calls);
  5. a stored-history follow-up turn: tool rounds with no stored reasoning get the filler and are accepted (1 call);
  6. the CLAIMS the handler is built on, probed directly: is a request with tools REJECTED (HTTP 400) when a tool-calling
     assistant message lacks reasoning_content, and when a plain assistant message does? Rejections cost nothing;
     the result is reported either way (2 calls).

Environment: EVA_LIVE_MODEL (default deepseek-flash -- the cheaper-sounding of the two; check the price table), EVA_LIVE_PARTS.
The key comes from EVA's credential store and is never printed.
"""

import asyncio
import json
import os
import sys
import time
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

from _live_support import PacedRecordingTransport  # noqa: E402

MODEL = os.environ.get("EVA_LIVE_MODEL", "deepseek-flash")
CODENAME = "OTTER-42"
FILES = {"notes.txt": "The codename is stored in the file vault.txt.", "vault.txt": f"The project codename is {CODENAME}."}
TOOL = {"type": "function", "function": {
    "name": "read_file", "description": "Read a project file and return its text.",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}
SYSTEM = ("You are a careful assistant. Before each tool call say ONE short sentence about what you are about to do. "
          "After the last tool result, answer in one sentence.")
USER = "notes.txt tells you which file holds the project's secret codename. Read notes.txt, then read that file, and tell me the codename."

results = []


def check(name, ok, detail=""):
    results.append({"check": name, "ok": bool(ok), "detail": str(detail)[:300]})
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  -- {detail}" if detail and not ok else (f"  ({detail})" if detail else "")), flush=True)


def note(name, detail):
    """A finding that is a fact about the API, not a pass/fail of our code."""
    results.append({"check": name, "ok": True, "detail": str(detail)[:300], "finding": True})
    print(f"  [FINDING] {name}  -- {detail}", flush=True)


def dashes(text):
    for ch in "‐‑‒–—―−":
        text = text.replace(ch, "-")
    return text


def key():
    from providers import credentials
    k = credentials.resolve_api_key("deepseek", None)
    if not k:
        sys.exit("no DeepSeek key stored (see the STATUS note at the top of this file)")
    return k


def handler(k, transport, **extra):
    from providers.handlers.deepseek_handler import DeepSeekHandler
    return DeepSeekHandler({"api_key": k, "model": MODEL, "provider_tools": [TOOL], "tool_classes": {}, "_transport": transport, **extra})


async def run_chunks(h, messages, **kw):
    return [c async for c in h.create_message("", messages, **kw)]


async def part1_listing_and_balance(k):
    print("\n1. model listing and balance (no tokens)", flush=True)
    from providers.capability.deepseek import provider_api as api
    models = await api.list_models(api_key=k)
    ids = [m.model_id for m in models]
    check("list_models returns the model under test", MODEL in ids, ids)
    check("validate_api_key accepts the key", await api.validate_api_key(api_key=k))
    status = await api.get_status(api_key=k)
    check("get_status: key valid, models counted", status.key_valid is True and status.live_model_count == len(ids), status)
    try:
        bal = await api.get_balance(api_key=k)
        check("get_balance parsed at least one currency", bool(bal.get("balances")), bal)
        note("balance is_available", bal.get("is_available"))
    except Exception as exc:
        check("get_balance parsed at least one currency", False, f"{type(exc).__name__}: {exc}"[:200])


async def part2_failures(k):
    print("\n2. failure paths (fail fast, no tokens)", flush=True)
    from core.types import ErrorChunk
    bad = await run_chunks(handler("sk-this-key-is-wrong", PacedRecordingTransport(0)), [{"role": "user", "content": "hi"}])
    errs = [c for c in bad if isinstance(c, ErrorChunk)]
    check("a wrong key gives one 'auth' error", len(errs) == 1 and errs[0].error_type == "auth", [e.error_type for e in errs] or bad)
    unknown = handler(k, PacedRecordingTransport(0))
    unknown.model = "deepseek-does-not-exist"
    errs = [c for c in await run_chunks(unknown, [{"role": "user", "content": "hi"}]) if isinstance(c, ErrorChunk)]
    check("an unknown model gives one classified error", len(errs) == 1 and errs[0].error_type in ("invalid_model", "invalid_request"),
          [(e.error_type, e.message[:80]) for e in errs])
    check("the key is not echoed in any error", all(k not in e.message for e in errs))


async def part3_thinking_and_usage(k, transport):
    print("\n3. thinking on / off, usage (paced)", flush=True)
    from core.types import ErrorChunk, ReasoningChunk, TextChunk, UsageChunk
    for level, want, expect_reasoning in (("high", "enabled", True), ("xhigh", "enabled", True), (None, "disabled", False)):
        start = len(transport.bodies)
        chunks = await run_chunks(handler(k, transport, max_tokens=400), [{"role": "user", "content": "Reply with just the word OK."}], reasoning=level)
        body = transport.bodies[start] if len(transport.bodies) > start else {}
        errors = [c for c in chunks if isinstance(c, ErrorChunk)]
        reasoning = "".join(c.content or "" for c in chunks if isinstance(c, ReasoningChunk))
        usage = [c for c in chunks if isinstance(c, UsageChunk)]
        check(f"level {level}: sent thinking={want} and DeepSeek accepted it", body.get("thinking") == {"type": want} and not errors,
              errors[0].message[:160] if errors else body.get("thinking"))
        want_effort = {"high": "high", "xhigh": "max"}.get(level)        # the handler's mapping; none while thinking is off
        check(f"level {level}: reasoning_effort sent as {want_effort!r}", body.get("reasoning_effort") == want_effort, body.get("reasoning_effort"))
        if not expect_reasoning:
            check(f"level {level}: no reasoning streamed while thinking is off", not reasoning.strip(), f"{len(reasoning)} chars")
        else:   # DeepSeek only thinks when the task needs it: a one-word reply may legitimately carry none
            note(f"level {level}: reasoning streamed for a trivial prompt", f"{len(reasoning)} chars")
        check(f"level {level}: usage reported", bool(usage) and usage[0].total_tokens > 0,
              f"prompt={usage[0].prompt_tokens} completion={usage[0].completion_tokens} cached={usage[0].cached_tokens} reasoning={usage[0].reasoning_tokens}" if usage else "none")
        check(f"level {level}: got text back", any(isinstance(c, TextChunk) and (c.content or "").strip() for c in chunks))


async def part4_two_tool_rounds(k, transport):
    print("\n4. two consecutive tool rounds through the real agent loop (paced)", flush=True)
    from core.agent_engine import AgentEngine
    from core.types import ErrorChunk, ReasoningChunk, TextChunk, ToolExecutionResult, ToolExecutionStatus

    async def execute_tool(**kw):
        path = (kw.get("arguments") or {}).get("path", "")
        return ToolExecutionResult(status=ToolExecutionStatus.SUCCESS, output={"content": FILES.get(path, f"no such file: {path}")}, metadata=None)

    dispatcher = MagicMock()
    dispatcher.execute_tool = AsyncMock(side_effect=execute_tool)
    h = handler(k, transport)
    with patch("core.agent_engine.create_provider_handler", return_value=h):
        agent = AgentEngine(provider="deepseek", api_key=k, model=MODEL, reasoning="high", dispatcher=dispatcher)
    start = len(transport.bodies)
    reasoning, text, errors = [], [], []
    async for c in agent.call(messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": USER}], stream=True):
        if isinstance(c, ReasoningChunk):
            reasoning.append(c.content or "")
        elif isinstance(c, TextChunk):
            text.append(c.content or "")
        elif isinstance(c, ErrorChunk):
            errors.append(c.message[:200])
    bodies = transport.bodies[start:]
    check("no error during the run", not errors, errors)
    check("the model took at least 3 steps (2 tool rounds + answer)", len(bodies) >= 3, f"{len(bodies)} requests")
    if len(bodies) < 3:
        return
    final_msgs = bodies[-1]["messages"]
    asst = [m for m in final_msgs if m.get("role") == "assistant" and m.get("tool_calls")]
    tools = [m for m in final_msgs if m.get("role") == "tool"]
    check("the last request holds both tool-round assistant messages", len(asst) >= 2, len(asst))
    ids_a = [c["id"] for m in asst for c in m["tool_calls"]]
    check("call ids match the tool results, in order", ids_a == [m["tool_call_id"] for m in tools], (ids_a, [m["tool_call_id"] for m in tools]))
    # A step in which the model streamed no reasoning carries the one-space filler instead: the field must still be there.
    check("every tool-round message carries reasoning_content (real text or the filler)", all(m.get("reasoning_content") for m in asst),
          [len(m.get("reasoning_content") or "") for m in asst])
    streamed = "".join(reasoning)
    sent = "".join(m["reasoning_content"] for m in asst if (m.get("reasoning_content") or "").strip())   # real text only
    check("the real reasoning sent back is exactly what DeepSeek streamed (verbatim replay)",
          sent == "" or streamed.startswith(sent), f"sent {len(sent)} real chars of {len(streamed)} streamed")
    note("steps that streamed reasoning", f"{sum(1 for m in asst if (m.get('reasoning_content') or '').strip())} of {len(asst)} tool rounds")
    check("the narration the model wrote before each call is replayed in content",
          all(isinstance(m.get("content"), str) and m["content"].strip() for m in asst), [m.get("content") for m in asst])
    dump = json.dumps(bodies)
    check("no private key (_replay / reasoning) reached DeepSeek in any request", "_replay" not in dump and '"reasoning":' not in dump)
    check("the final answer uses the second file's content", CODENAME in dashes("".join(text)), "".join(text)[-120:])


async def part5_database_style_followup(k, transport):
    print("\n5. follow-up turn from stored history (no reasoning stored -> filler) (paced)", flush=True)
    from core.types import ErrorChunk, TextChunk
    history = [
        {"role": "system", "content": SYSTEM}, {"role": "user", "content": USER},
        {"role": "assistant", "content": "I'll read notes.txt first.", "tool_calls": [
            {"id": "call_0", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "notes.txt"}'}}]},
        {"role": "tool", "tool_call_id": "call_0", "content": FILES["notes.txt"]},
        {"role": "assistant", "content": "Now vault.txt.", "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "vault.txt"}'}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": FILES["vault.txt"]},
        {"role": "assistant", "content": f"The codename is {CODENAME}."},
        {"role": "user", "content": "Which two files did you read, in order? Answer in one short sentence."},
    ]
    start = len(transport.bodies)
    chunks = await run_chunks(handler(k, transport), history, reasoning="high")
    errors = [c for c in chunks if isinstance(c, ErrorChunk)]
    body = transport.bodies[start] if len(transport.bodies) > start else {"messages": []}
    assistants = [m for m in body["messages"] if m.get("role") == "assistant"]
    check("DeepSeek accepted the stored-style history", not errors, errors[0].message[:200] if errors else "")
    check("EVERY assistant message (tool rounds and the plain answer) carried the one-space filler",
          len(assistants) == 3 and all(m.get("reasoning_content") == " " for m in assistants), [m.get("reasoning_content") for m in assistants])
    answer = "".join(c.content for c in chunks if isinstance(c, TextChunk)).lower()
    check("it answered the follow-up using the history (names both files)", "notes" in answer and "vault" in answer, answer[:160])


async def part6_probe_the_claims(k):
    print("\n6. the documented claims, probed directly (raw requests)", flush=True)
    base = [{"role": "user", "content": "Read notes.txt."}]
    call = [{"id": "call_0", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "notes.txt"}'}}]
    tool_msg = {"role": "tool", "tool_call_id": "call_0", "content": FILES["notes.txt"]}
    probes = {
        "tool-calling assistant message WITHOUT reasoning_content": base + [{"role": "assistant", "content": None, "tool_calls": call}, tool_msg],
        "plain earlier assistant message WITHOUT reasoning_content": [
            {"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}, {"role": "user", "content": "Reply OK."}],
    }
    async with httpx.AsyncClient(timeout=60) as client:
        for label, messages in probes.items():
            payload = {"model": MODEL, "messages": messages, "tools": [TOOL], "max_tokens": 50, "thinking": {"type": "enabled"}}
            resp = await client.post("https://api.deepseek.com/chat/completions", json=payload, headers={"Authorization": f"Bearer {k}"})
            body = resp.text.replace(k, "<redacted>")[:160]
            note(f"{label}: HTTP {resp.status_code}", body if resp.status_code >= 400 else "accepted")


async def main():
    k = key()
    print(f"== DeepSeek native handler, live: model {MODEL}", flush=True)
    transport = PacedRecordingTransport(0.0)
    t0 = time.time()
    wanted = {p.strip() for p in os.environ.get("EVA_LIVE_PARTS", "1,2,3,4,5,6").split(",")}
    try:
        if "1" in wanted:
            await part1_listing_and_balance(k)
        if "2" in wanted:
            await part2_failures(k)
        if "3" in wanted:
            await part3_thinking_and_usage(k, transport)
        if "4" in wanted:
            await part4_two_tool_rounds(k, transport)
        if "5" in wanted:
            await part5_database_style_followup(k, transport)
        if "6" in wanted:
            await part6_probe_the_claims(k)
    except Exception as exc:
        check("script ran to the end", False, f"{type(exc).__name__}: {str(exc).replace(k, '<redacted>')[:300]}")
    failed = [r for r in results if not r["ok"]]
    print(f"\nSUMMARY: {len([r for r in results if r['ok'] and not r.get('finding')])} checks passed, {len(failed)} failed, "
          f"{len([r for r in results if r.get('finding')])} findings; {len(transport.bodies)} model requests; {int(time.time() - t0)} s", flush=True)
    for r in failed:
        print(f"  FAILED: {r['check']}  -- {r['detail']}")
    path = os.path.join(os.path.expanduser("~"), "eva_test_logs", "deepseek_handler_live_report.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"model": MODEL, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "results": results}, f, indent=2, ensure_ascii=False)
    print(f"  report: {path}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
