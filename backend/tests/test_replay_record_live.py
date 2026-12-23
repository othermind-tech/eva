#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Live check for TR-01 against a REAL model (no EVA server, no database).

Drives the real provider handler and the real AgentEngine; only the tool itself is canned. It records the exact
`messages` the handler hands to the provider on every model call, then checks, on the SECOND call (the one that
follows a tool round):

  1. the provider accepted the request and the run produced a final answer that uses the tool result;
  2. the assistant message of the tool round is present with its tool call and the model's narration (if it
     wrote any before calling the tool);
  3. no private key (``_replay``, ``reasoning``) reached the client;
  4. per the provider's replay policy: native Ollama carries the model's reasoning back under ``thinking``,
     Kimi (Moonshot, through LiteLLM) under ``reasoning_content`` (equal to what the model streamed on call 1,
     or the one-space filler when it streamed none); Groq must NOT receive reasoning (policy: none).

Usage (no EVA server needed):
    set EVA_LIVE_PROVIDER=moonshot   (ollama | groq | moonshot; Ollama must be running, host from OLLAMA_HOST)
    python tests/test_replay_record_live.py
Environment: EVA_LIVE_PROVIDER, EVA_LIVE_MODEL, EVA_LIVE_RUNS (default 3), EVA_LIVE_RUN_TIMEOUT (seconds, default 900).
Keys come from EVA's own credential store and are never printed.
"""

import asyncio
import copy
import json
import os
import sys
import time
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

PROVIDER = os.environ.get("EVA_LIVE_PROVIDER", "ollama").lower()
DEFAULT_MODEL = {"ollama": "qwen3:8b", "groq": "openai/gpt-oss-20b", "moonshot": "kimi-k3.1-pro"}[PROVIDER]
MODEL = os.environ.get("EVA_LIVE_MODEL") or os.environ.get("EVA_LIVE_OLLAMA_MODEL") or DEFAULT_MODEL
RUNS = int(os.environ.get("EVA_LIVE_RUNS", "3"))
RUN_TIMEOUT = int(os.environ.get("EVA_LIVE_RUN_TIMEOUT", "900"))
CODENAME = "OTTER-42"
# The field the provider's replay policy carries the model's reasoning back in (None = reasoning is not sent back).
REPLAY_FIELD = {"ollama": "thinking", "moonshot": "reasoning_content"}.get(PROVIDER)

TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "read_notes",
        "description": "Read the project notes file and return its text.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string", "description": "file name"}}, "required": ["path"]},
    },
}
SYSTEM = ("You are a careful assistant. When you need information from the notes file, say ONE short sentence about what "
          "you are about to do, and then call the read_notes tool. After the tool result, answer in one sentence.")
USER = "The file notes.txt holds the project's secret codename. Find out what it is and tell me."


def normalise_dashes(text):
    """Models often write the codename with a non-breaking hyphen (U+2011) or another Unicode dash."""
    for ch in "‐‑‒–—―−":
        text = text.replace(ch, "-")
    return text


class Recorder:
    """Stands in for the Ollama client: records the messages of every call, then forwards to the real client."""

    def __init__(self, real):
        self._real, self.calls = real, []

    async def chat(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs.get("messages")))
        return await self._real.chat(**kwargs)


def build_handler():
    """Returns (handler, calls_list, secret_to_redact)."""
    if PROVIDER == "ollama":
        from providers.handlers.ollama_handler import OllamaHandler
        handler = OllamaHandler({"api_key": "", "model": MODEL, "provider_tools": [TOOL_SCHEMA], "tool_classes": {}})
        recorder = Recorder(handler._get_client())
        handler._get_client = lambda: recorder
        return handler, recorder.calls, ""
    from providers import credentials
    key = credentials.resolve_api_key(PROVIDER, None)
    calls = []
    if PROVIDER == "groq":
        from providers.handlers.groq_handler import GroqHandler
        handler = GroqHandler({"api_key": key, "model": MODEL, "provider_tools": [TOOL_SCHEMA], "tool_classes": {}})
        real_create = handler.client.chat.completions.create

        async def recording_create(**kwargs):
            calls.append(copy.deepcopy(kwargs.get("messages")))
            return await real_create(**kwargs)

        handler.client.chat.completions.create = recording_create
        return handler, calls, key
    # Kimi: the NATIVE handler (httpx), recording what it really sends and pacing requests under the account's limit.
    from _live_support import PacedRecordingTransport
    from providers.handlers.moonshot_handler import MoonshotHandler
    transport = PacedRecordingTransport()
    handler = MoonshotHandler({"api_key": key, "model": MODEL, "provider_tools": [TOOL_SCHEMA], "tool_classes": {},
                               "_transport": transport})
    return handler, transport.calls, key


async def one_run(idx):
    from core.agent_engine import AgentEngine
    from core.types import ErrorChunk, ReasoningChunk, TextChunk, ToolExecutionResult, ToolExecutionStatus

    handler, calls, secret = build_handler()
    dispatcher = MagicMock()
    dispatcher.execute_tool = AsyncMock(return_value=ToolExecutionResult(
        status=ToolExecutionStatus.SUCCESS, output={"content": f"The project codename is {CODENAME}."}, metadata=None))
    with patch("core.agent_engine.create_provider_handler", return_value=handler):
        agent = AgentEngine(provider=PROVIDER, api_key=secret, model=MODEL, reasoning="high", dispatcher=dispatcher)

    def clean(s):
        return s.replace(secret, "<redacted>") if secret else s

    reasoning_chunks, text_chunks, errors = [], [], []
    t0 = time.time()

    async def drive():
        async for chunk in agent.call(messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": USER}], stream=True):
            if isinstance(chunk, ReasoningChunk):
                reasoning_chunks.append(chunk.content or "")
            elif isinstance(chunk, TextChunk):
                text_chunks.append(chunk.content or "")
            elif isinstance(chunk, ErrorChunk):
                errors.append(clean(chunk.message or ""))

    try:
        await asyncio.wait_for(drive(), timeout=RUN_TIMEOUT)
    except asyncio.TimeoutError:
        errors.append(f"timed out after {RUN_TIMEOUT}s")
    secs = int(time.time() - t0)

    result = {"run": idx, "seconds": secs, "model_calls": len(calls), "errors": errors,
              "final_answer": clean("".join(text_chunks).strip())[:200]}
    all_reasoning = "".join(reasoning_chunks)
    if len(calls) >= 2:
        second = calls[1]
        assistants = [m for m in second if isinstance(m, dict) and m.get("role") == "assistant" and m.get("tool_calls")]
        a = assistants[0] if assistants else {}
        sent = a.get(REPLAY_FIELD) if REPLAY_FIELD else None
        sent_text = "" if sent is None else str(sent)
        dump_all = [json.dumps(c, default=str) for c in calls]
        result.update({
            "tool_round_in_request": bool(assistants),
            "tool_call_id_kept": bool(assistants) and bool(a["tool_calls"][0].get("id")),
            "narration_in_content": (a.get("content") or "")[:120],
            "no_private_keys": all("_replay" not in d and '"reasoning"' not in d for d in dump_all),
            "model_streamed_reasoning": bool(all_reasoning.strip()),
            # the policy's own field: present, carrying real reasoning, or just the filler
            "reasoning_field_present": sent is not None,
            "reasoning_sent_back": bool(sent_text.strip()),
            "reasoning_is_filler": sent is not None and not sent_text.strip(),
            "thinking_matches_first_call": bool(sent_text.strip()) and all_reasoning.startswith(sent_text),
            # any reasoning-shaped field OTHER than the policy's own would be a leak
            "other_reasoning_fields": [k for k in ("reasoning", "reasoning_content", "thinking") if k in a and k != REPLAY_FIELD],
            "answer_uses_tool_result": CODENAME in normalise_dashes("".join(text_chunks)),
            "assistant_message_keys": sorted(a.keys()),
        })
    return result


async def main():
    print(f"== TR-01 live check: {PROVIDER}/{MODEL}, {RUNS} run(s)", flush=True)
    results = []
    for i in range(1, RUNS + 1):
        r = await one_run(i)
        results.append(r)
        print(json.dumps(r, ensure_ascii=False), flush=True)

    ok = [r for r in results if not r["errors"] and r.get("tool_round_in_request")]
    n = len(ok)
    count = lambda key: sum(1 for r in ok if r.get(key))
    print("\nSUMMARY", flush=True)
    print(f"  runs that completed with a tool round and no error:  {n} of {len(results)}")
    if PROVIDER == "ollama":
        print("  tool-call id: not applicable (native Ollama carries none on the wire, by design)")
    else:
        print(f"  tool call (with its id) present in the second request: {count('tool_call_id_kept')} of {n}")
    print(f"  model's narration carried in content:                {count('narration_in_content')} of {n}")
    print(f"  no private key reached the provider:                 {count('no_private_keys')} of {n}")
    print(f"  final answer used the tool result ({CODENAME}):          {count('answer_uses_tool_result')} of {n}")
    print(f"  model streamed reasoning on call 1:                  {count('model_streamed_reasoning')} of {n}")
    stray = sum(1 for r in ok if r.get("other_reasoning_fields"))
    if REPLAY_FIELD:
        print(f"  '{REPLAY_FIELD}' present on the replayed assistant message: {count('reasoning_field_present')} of {n}")
        print(f"    ...carrying the model's real reasoning:            {count('reasoning_sent_back')} of {n}")
        print(f"    ...equal to what it streamed on call 1:            {count('thinking_matches_first_call')} of {n}")
        print(f"    ...just the filler (model streamed none):          {count('reasoning_is_filler')} of {n}")
        # with reasoning streamed it must be carried back unchanged; without any, the filler must stand in
        policy_ok = all(r.get("reasoning_field_present") and
                        (r.get("thinking_matches_first_call") if r.get("model_streamed_reasoning") else r.get("reasoning_is_filler"))
                        for r in ok)
    else:
        print(f"  reasoning sent back to {PROVIDER} (policy: none, want 0):  {count('reasoning_field_present') + stray} of {n}")
        policy_ok = not stray
    print(f"  reasoning under a field other than the policy's (want 0): {stray} of {n}")
    path = os.path.join(os.path.expanduser("~"), "eva_test_logs", f"tr01_live_report_{PROVIDER}.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"provider": PROVIDER, "model": MODEL, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "results": results}, f, indent=2, ensure_ascii=False)
    print(f"  report: {path}")
    # Native Ollama has no tool-call ids on the wire (the handler drops them by design), so only the others must keep them.
    ids_ok = lambda r: PROVIDER == "ollama" or r.get("tool_call_id_kept")
    good = n and all(r.get("no_private_keys") and ids_ok(r) and r.get("answer_uses_tool_result") for r in ok) and policy_ok and not stray
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
