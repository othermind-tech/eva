#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Live checks for the native Moonshot (Kimi) handler (TR-06) against the REAL API. Not collected by pytest (it spends
tokens). Everything goes through providers/handlers/moonshot_handler.py -- LiteLLM is not involved anywhere.

What it checks (the single-tool-round replay probe is tests/test_replay_record_live.py with EVA_LIVE_PROVIDER=moonshot):

  1. model listing and the account balance (plain GETs, no tokens);
  2. the two failure paths a user can hit -- a wrong key and an unknown model -- are classified, and the key is not echoed;
  3. reasoning levels low and max are accepted, usage is reported, max_tokens is honoured;
  4. TWO consecutive tool rounds through the real agent loop: both tool-round assistant messages come back verbatim
     (narration, reasoning_content, call ids and argument strings), nothing private is sent, the answer uses the result;
  5. a database-style follow-up turn: history with tool rounds but no stored reasoning (what the app actually loads
     today) is accepted, the tool-call messages carry the one-space filler, and the model can still answer.

Environment: EVA_LIVE_MODEL (default kimi-k3.1-pro, the cheaper of the two models a typical key offers);
EVA_LIVE_PARTS, e.g. "1,2" to run only the free parts (default: all five).
Requests that spend tokens are spaced 21 s apart (Moonshot's new accounts allow 3 a minute). About 10 model calls.
The key comes from EVA's credential store and is never printed.
"""

import asyncio
import json
import os
import sys
import time
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

from _live_support import PacedRecordingTransport  # noqa: E402

MODEL = os.environ.get("EVA_LIVE_MODEL", "kimi-k3.1-pro")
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


def dashes(text):
    for ch in "‐‑‒–—―−":
        text = text.replace(ch, "-")
    return text


def key():
    from providers import credentials
    k = credentials.resolve_api_key("moonshot", None)
    if not k:
        sys.exit("no Moonshot key stored (see: providers.credentials.set_api_key('moonshot', ...))")
    return k


def handler(k, transport, **extra):
    from providers.handlers.moonshot_handler import MoonshotHandler
    return MoonshotHandler({"api_key": k, "model": MODEL, "provider_tools": [TOOL], "tool_classes": {}, "_transport": transport, **extra})


async def run_chunks(h, messages, **kw):
    return [c async for c in h.create_message("", messages, **kw)]


# ---------------------------------------------------------------------------------------------------------------

async def part1_listing_and_balance(k):
    print("\n1. model listing and balance (no tokens)", flush=True)
    from providers.capability.moonshot import provider_api as api
    models = await api.list_models(api_key=k)
    ids = [m.model_id for m in models]
    check("list_models returns the model under test", MODEL in ids, ids)
    check("validate_api_key accepts the key", await api.validate_api_key(api_key=k))
    status = await api.get_status(api_key=k)
    check("get_status: key valid, models counted", status.key_valid is True and status.live_model_count == len(ids), status)
    try:
        bal = await api.get_balance(api_key=k)
        check("get_balance parsed an 'available' figure", bal.get("available") is not None, f"available={bal.get('available')}")
    except Exception as exc:
        check("get_balance parsed an 'available' figure", False, f"{type(exc).__name__}: {exc}"[:200])


async def part2_failures(k):
    print("\n2. failure paths (fail fast, no tokens)", flush=True)
    from core.types import ErrorChunk
    bad = await run_chunks(handler("sk-this-key-is-wrong", PacedRecordingTransport(0)), [{"role": "user", "content": "hi"}])
    errs = [c for c in bad if isinstance(c, ErrorChunk)]
    check("a wrong key gives one 'auth' error", len(errs) == 1 and errs[0].error_type == "auth", [e.error_type for e in errs] or bad)
    unknown = handler(k, PacedRecordingTransport(0))
    unknown.model = "kimi-does-not-exist"
    errs = [c for c in await run_chunks(unknown, [{"role": "user", "content": "hi"}]) if isinstance(c, ErrorChunk)]
    check("an unknown model gives one classified error", len(errs) == 1 and errs[0].error_type in ("invalid_model", "invalid_request"),
          [(e.error_type, e.message[:80]) for e in errs])
    check("the key is not echoed in any error", all(k not in e.message for e in errs))


async def part3_levels_and_usage(k, transport):
    print("\n3. reasoning levels, max_tokens, usage (paced)", flush=True)
    from core.types import ErrorChunk, ReasoningChunk, TextChunk, UsageChunk
    for level, want in (("low", "low"), ("xhigh", "max")):
        start = len(transport.bodies)
        chunks = await run_chunks(handler(k, transport, max_tokens=400), [{"role": "user", "content": "Reply with just the word OK."}], reasoning=level)
        body = transport.bodies[start] if len(transport.bodies) > start else {}
        errors = [c for c in chunks if isinstance(c, ErrorChunk)]
        usage = [c for c in chunks if isinstance(c, UsageChunk)]
        check(f"level {level}: sent reasoning_effort={want} and Kimi accepted it",
              body.get("reasoning_effort") == want and not errors, errors[0].message[:160] if errors else body.get("reasoning_effort"))
        check(f"level {level}: max_tokens sent as 400, temperature not sent", body.get("max_tokens") == 400 and "temperature" not in body)
        check(f"level {level}: usage reported", bool(usage) and usage[0].total_tokens > 0,
              f"prompt={usage[0].prompt_tokens} completion={usage[0].completion_tokens} reasoning={usage[0].reasoning_tokens}" if usage else "none")
        check(f"level {level}: got reasoning and/or text back", any(isinstance(c, (ReasoningChunk, TextChunk)) and (c.content or "").strip() for c in chunks))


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
        agent = AgentEngine(provider="moonshot", api_key=k, model=MODEL, reasoning="high", dispatcher=dispatcher)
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
    check("every tool-round message carries reasoning_content", all((m.get("reasoning_content") or "").strip() for m in asst),
          [len(m.get("reasoning_content") or "") for m in asst])
    streamed = "".join(reasoning)
    sent = "".join(m.get("reasoning_content") or "" for m in asst)
    check("that reasoning is exactly what Kimi streamed (verbatim replay)", bool(sent) and streamed.startswith(sent), f"sent {len(sent)} chars of {len(streamed)} streamed")
    narr = [m.get("content") for m in asst]
    check("the narration the model wrote before each call is replayed in content", all(isinstance(n, str) and n.strip() for n in narr), narr)
    for m in asst:
        args_ok = all(isinstance(c["function"]["arguments"], str) and json.loads(c["function"]["arguments"] or "{}") is not None for c in m["tool_calls"])
        check("tool-call arguments are replayed as the string the model produced", args_ok)
        break
    dump = json.dumps(bodies)
    check("no private key (_replay / reasoning) reached Kimi in any request", "_replay" not in dump and '"reasoning":' not in dump)
    check("the final answer uses the second file's content", CODENAME in dashes("".join(text)), "".join(text)[-120:])
    return bodies


async def part5_database_style_followup(k, transport):
    print("\n5. follow-up turn from stored history (no reasoning stored -> filler) (paced)", flush=True)
    from core.types import ErrorChunk, TextChunk
    history = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": USER},
        {"role": "assistant", "content": "I'll read notes.txt first.", "tool_calls": [
            {"id": "read_file:0", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "notes.txt"}'}}]},
        {"role": "tool", "tool_call_id": "read_file:0", "content": FILES["notes.txt"]},
        {"role": "assistant", "content": "Now vault.txt.", "tool_calls": [
            {"id": "read_file:1", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "vault.txt"}'}}]},
        {"role": "tool", "tool_call_id": "read_file:1", "content": FILES["vault.txt"]},
        {"role": "assistant", "content": f"The codename is {CODENAME}."},
        {"role": "user", "content": "Which two files did you read, in order? Answer in one short sentence."},
    ]
    start = len(transport.bodies)
    chunks = await run_chunks(handler(k, transport), history, reasoning="high")
    errors = [c for c in chunks if isinstance(c, ErrorChunk)]
    body = transport.bodies[start] if len(transport.bodies) > start else {"messages": []}
    tool_round = [m for m in body["messages"] if m.get("role") == "assistant" and m.get("tool_calls")]
    check("Kimi accepted the stored-style history", not errors, errors[0].message[:200] if errors else "")
    check("both tool-round messages carried the one-space filler", len(tool_round) == 2 and all(m.get("reasoning_content") == " " for m in tool_round),
          [m.get("reasoning_content") for m in tool_round])
    answer = "".join(c.content for c in chunks if isinstance(c, TextChunk)).lower()
    check("it answered the follow-up using the history (names both files)", "notes" in answer and "vault" in answer, answer[:160])


async def main():
    k = key()
    print(f"== Moonshot native handler, live: model {MODEL}", flush=True)
    transport = PacedRecordingTransport()
    t0 = time.time()
    wanted = {p.strip() for p in os.environ.get("EVA_LIVE_PARTS", "1,2,3,4,5").split(",")}
    try:
        if "1" in wanted:
            await part1_listing_and_balance(k)
        if "2" in wanted:
            await part2_failures(k)
        if "3" in wanted:
            await part3_levels_and_usage(k, transport)
        if "4" in wanted:
            await part4_two_tool_rounds(k, transport)
        if "5" in wanted:
            await part5_database_style_followup(k, transport)
    except Exception as exc:
        check("script ran to the end", False, f"{type(exc).__name__}: {str(exc).replace(k, '<redacted>')[:300]}")
    failed = [r for r in results if not r["ok"]]
    print(f"\nSUMMARY: {len(results) - len(failed)} of {len(results)} checks passed; {len(transport.bodies)} model requests; {int(time.time() - t0)} s", flush=True)
    for r in failed:
        print(f"  FAILED: {r['check']}  -- {r['detail']}")
    path = os.path.join(os.path.expanduser("~"), "eva_test_logs", "moonshot_handler_live_report.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"model": MODEL, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "results": results}, f, indent=2, ensure_ascii=False)
    print(f"  report: {path}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
