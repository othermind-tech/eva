#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Live checks for the Anthropic handler on the replay record (TR-02) against the REAL API. Not collected by pytest (it
spends tokens). Everything goes through providers/handlers/anthropic_handler.py.

STATUS: written with the handler on 2026-11-14 but NOT YET RUN: the Anthropic account used in development had no credit
("Your credit balance is too low") and so could not make a single call. The handler follows Anthropic's documented
behaviour; this script is what confirms (or corrects) it. It tests the cheapest models only:
  claude-haiku-5-5            adaptive thinking ($0.10 in / $0.50 out per million tokens)
  claude-haiku-4-5-20251001   budget-style thinking ($1 / $5)
A full run is a few dozen small requests, well under a dollar. It first makes a 1-token call and, if the account has no
credit, stops with a clear message instead of reporting a wall of failures.

Parts (choose with EVA_LIVE_PARTS, default all):
  1. the model list and the thinking style each model reports (no tokens);
  2. failure paths: a wrong key is an 'auth' error, the key is never echoed (no tokens);
  3. the request shapes the handler sends are accepted: adaptive + output_config.effort on the adaptive model,
     enabled + budget_tokens + the beta header on the budget model, nothing when reasoning is off;
  4. TWO tool rounds through the real agent loop on each model: the signed thinking block is returned and sent back
     verbatim, the answer uses the result;
  5. history from another provider (no signed block) on the budget model: thinking is switched off for that request
     and the API accepts it;
  6. the claims the design rests on, probed directly: is a tool round WITHOUT the thinking block rejected (budget model,
     adaptive model)? is the OLD shape (effort inside thinking) accepted? is `enabled` rejected on the adaptive model?

Environment: EVA_LIVE_MODEL (default claude-haiku-5-5), EVA_LIVE_BUDGET_MODEL (default claude-haiku-4-5-20251001),
EVA_LIVE_PARTS. The key comes from EVA's credential store and is never printed.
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

ADAPTIVE = os.environ.get("EVA_LIVE_MODEL", "claude-haiku-5-5")
BUDGET = os.environ.get("EVA_LIVE_BUDGET_MODEL", "claude-haiku-4-5-20251001")
CODENAME = "OTTER-42"
FILES = {"notes.txt": "The codename is stored in the file vault.txt.", "vault.txt": f"The project codename is {CODENAME}."}
TOOL = {"name": "read_file", "description": "Read a project file and return its text.",
        "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}
SYSTEM = "You are a careful assistant. Use the read_file tool when you need a file. After the last tool result, answer in one sentence."
USER = "notes.txt tells you which file holds the project's secret codename. Read notes.txt, then read that file, and tell me the codename."

results = []


def check(name, ok, detail=""):
    results.append({"check": name, "ok": bool(ok), "detail": str(detail)[:300]})
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  -- {detail}" if detail and not ok else (f"  ({detail})" if detail else "")), flush=True)


def note(name, detail):
    results.append({"check": name, "ok": True, "detail": str(detail)[:300], "finding": True})
    print(f"  [FINDING] {name}  -- {detail}", flush=True)


def key():
    from providers import credentials
    k = credentials.resolve_api_key("anthropic", None)
    if not k:
        sys.exit("no Anthropic key stored")
    return k


def short(exc, k):
    return str(exc).replace(k, "<redacted>")[:260]


class Recorder:
    """Wraps the real SDK client: records every request's keyword arguments (messages included), then forwards it."""

    def __init__(self, real):
        self._real, self.calls = real, []
        self.messages = self._ns(real.messages, False)
        self.beta = type("B", (), {"messages": self._ns(real.beta.messages, True)})()

    def _ns(self, target, beta):
        rec = self

        class NS:
            def stream(self_inner, **kw):
                rec.calls.append({"beta": beta, "kw": copy.deepcopy({k: v for k, v in kw.items() if k != "betas"}), "betas": kw.get("betas")})
                return target.stream(**kw)

            async def create(self_inner, **kw):
                rec.calls.append({"beta": beta, "kw": copy.deepcopy({k: v for k, v in kw.items() if k != "betas"}), "betas": kw.get("betas")})
                return await target.create(**kw)
        return NS()


def handler_for(model, k):
    from providers.handlers.anthropic_handler import AnthropicHandler
    h = AnthropicHandler({"api_key": k, "model": model, "provider_tools": [TOOL], "tool_classes": {}, "max_tokens": 4000})
    real = h._get_client()
    rec = Recorder(real)
    patcher = patch.object(h, "_get_client", return_value=rec)
    patcher.start()
    return h, rec, patcher


async def preflight(k):
    import anthropic
    try:
        await anthropic.AsyncAnthropic(api_key=k).messages.create(model=ADAPTIVE, max_tokens=1, messages=[{"role": "user", "content": "hi"}])
    except Exception as exc:
        if "credit balance" in str(exc).lower():
            sys.exit("STOPPED: the Anthropic account has no credit, so nothing could be tested. Add credit and run again.")
        print(f"(pre-flight call failed for another reason: {type(exc).__name__}: {short(exc, k)})", flush=True)


async def part1_models(k):
    print("\n1. models and their thinking styles (no tokens)", flush=True)
    import anthropic
    from core.providers.reasoning_support import _is_adaptive_thinking_model
    cl = anthropic.AsyncAnthropic(api_key=k)
    seen = {}
    async for m in cl.models.list(limit=100):
        t = m.capabilities.thinking
        seen[m.id] = (t.supported, t.types.adaptive.supported, t.types.enabled.supported)
    check("the model under test and the budget model are both offered", ADAPTIVE in seen and any(i.startswith(BUDGET.split("-2025")[0]) for i in seen), sorted(seen))
    bad = [(i, a, e) for i, (sup, a, e) in seen.items() if sup and (a and not e) != _is_adaptive_thinking_model(i) and not (a and e)]
    check("EVA's classification agrees with the Models API for every model", not bad, bad)


async def part2_failures(k):
    print("\n2. failure paths (no tokens)", flush=True)
    from core.types import ErrorChunk
    h, _, p = handler_for(ADAPTIVE, "sk-ant-this-key-is-wrong")
    try:
        chunks = [c async for c in h.create_message("", [{"role": "user", "content": "hi"}], stream=True)]
    finally:
        p.stop()
    errs = [c for c in chunks if isinstance(c, ErrorChunk)]
    check("a wrong key gives one 'auth' error", len(errs) == 1 and errs[0].error_type == "auth", [e.error_type for e in errs])
    check("the key is not echoed", all("sk-ant-this-key-is-wrong" not in e.message for e in errs))


async def one_run(model, k, reasoning):
    from core.agent_engine import AgentEngine
    from core.types import ErrorChunk, ReasoningChunk, TextChunk, ToolExecutionResult, ToolExecutionStatus

    async def execute_tool(**kw):
        path = (kw.get("arguments") or {}).get("path", "")
        return ToolExecutionResult(status=ToolExecutionStatus.SUCCESS, output={"content": FILES.get(path, f"no such file: {path}")}, metadata=None)

    dispatcher = MagicMock()
    dispatcher.execute_tool = AsyncMock(side_effect=execute_tool)
    h, rec, p = handler_for(model, k)
    try:
        with patch("core.agent_engine.create_provider_handler", return_value=h):
            agent = AgentEngine(provider="anthropic", api_key=k, model=model, reasoning=reasoning, dispatcher=dispatcher)
        text, errors = [], []
        async for c in agent.call(messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": USER}], stream=True):
            if isinstance(c, TextChunk):
                text.append(c.content or "")
            elif isinstance(c, ErrorChunk):
                errors.append(c.message[:200])
    finally:
        p.stop()
    return rec, "".join(text), errors


def signed_blocks(msg):
    c = msg.get("content")
    return [b for b in c if isinstance(b, dict) and b.get("type") in ("thinking", "redacted_thinking")] if isinstance(c, list) else []


async def part3_and_4_shapes_and_loops(k):
    print("\n3+4. request shapes and two tool rounds through the real loop", flush=True)
    for model, label, style in ((ADAPTIVE, "adaptive", "adaptive"), (BUDGET, "budget", "enabled")):
        rec, answer, errors = await one_run(model, k, "medium")
        check(f"[{label}] no error during the run", not errors, errors)
        calls = rec.calls
        check(f"[{label}] at least 3 requests (2 tool rounds + answer)", len(calls) >= 3, len(calls))
        if not calls:
            continue
        req = calls[0]["kw"]
        check(f"[{label}] thinking style sent: {style}", (req.get("thinking") or {}).get("type") == style, req.get("thinking"))
        if style == "adaptive":
            check(f"[{label}] effort sent in output_config, not inside thinking", req.get("output_config", {}).get("effort") in ("low", "medium", "high")
                  and "effort" not in req["thinking"], (req.get("output_config"), req.get("thinking")))
            check(f"[{label}] no beta header", not calls[0]["beta"])
        else:
            check(f"[{label}] the interleaved-thinking beta header is sent", bool(calls[0]["betas"]), calls[0]["betas"])
        last = calls[-1]["kw"]["messages"]
        assistants = [m for m in last if m.get("role") == "assistant" and isinstance(m.get("content"), list) and any(b.get("type") == "tool_use" for b in m["content"])]
        with_thinking = [m for m in assistants if signed_blocks(m)]
        note(f"[{label}] tool turns that carried a signed thinking block", f"{len(with_thinking)} of {len(assistants)}")
        if label == "budget":
            check(f"[{label}] every tool turn carries its signed thinking block (the API requires it)", len(assistants) >= 2 and len(with_thinking) == len(assistants))
        check(f"[{label}] every signed block sent back has a signature", all(b.get("signature") or b.get("data") for m in with_thinking for b in signed_blocks(m)))
        check(f"[{label}] the final answer uses the second file's content", CODENAME in answer.replace("‑", "-"), answer[-120:])
        dump = json.dumps(calls)
        check(f"[{label}] no private key (_replay) reached Anthropic", "_replay" not in dump)


async def part5_other_provider_history(k):
    print("\n5. history from another provider on the budget model", flush=True)
    from core.types import ErrorChunk, TextChunk
    history = [
        {"role": "system", "content": SYSTEM}, {"role": "user", "content": USER},
        {"role": "assistant", "content": "I'll read notes.txt first.", "tool_calls": [
            {"id": "call_0", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "notes.txt"}'}}],
         "_replay": {"provider": "openai", "model": "gpt-x", "wire": {"role": "assistant", "content": "NOT ANTHROPIC'S"}}},
        {"role": "tool", "tool_call_id": "call_0", "content": FILES["notes.txt"]},
    ]
    h, rec, p = handler_for(BUDGET, k)
    try:
        chunks = [c async for c in h.create_message(SYSTEM, history[1:], stream=True, reasoning="medium")]
    finally:
        p.stop()
    errors = [c for c in chunks if isinstance(c, ErrorChunk)]
    req = rec.calls[0]["kw"] if rec.calls else {}
    check("thinking was switched off for that one request", "thinking" not in req, req.get("thinking"))
    check("Anthropic accepted the request", not errors, errors[0].message[:200] if errors else "")
    check("another provider's wire message was never sent", "NOT ANTHROPIC'S" not in json.dumps(rec.calls))


async def part6_probe_claims(k):
    print("\n6. the claims the design rests on, probed directly", flush=True)
    import anthropic
    cl = anthropic.AsyncAnthropic(api_key=k)
    q = [{"role": "user", "content": "Use the read_file tool on notes.txt, then tell me the codename."}]
    result = lambda uid: {"role": "user", "content": [{"type": "tool_result", "tool_use_id": uid, "content": FILES["notes.txt"]}]}

    async def attempt(label, **kw):
        try:
            r = await cl.messages.create(**kw)
            note(label, f"accepted (stop={r.stop_reason})")
            return r
        except Exception as exc:
            note(label, f"REJECTED {type(exc).__name__}: {short(exc, k)[:170]}")
            return None

    base = dict(model=ADAPTIVE, max_tokens=300, messages=[{"role": "user", "content": "What is 17 * 23? Answer with just the number."}])
    await attempt("adaptive model, thinking enabled + budget_tokens (the old path)", **base, thinking={"type": "enabled", "budget_tokens": 1024})
    await attempt("adaptive model, effort INSIDE thinking (the old shape)", **base, thinking={"type": "adaptive", "effort": "low"})
    await attempt("adaptive model, effort in output_config (the new shape)", **base, thinking={"type": "adaptive"}, output_config={"effort": "low"})
    for model, thinking, label in ((BUDGET, {"type": "enabled", "budget_tokens": 1024}, "budget model"),
                                   (ADAPTIVE, {"type": "adaptive"}, "adaptive model")):
        kw = dict(model=model, max_tokens=1500, tools=[TOOL], thinking=thinking)
        if label == "adaptive model":
            kw["output_config"] = {"effort": "low"}
        r1 = await attempt(f"{label}: first call with a tool", messages=q, **kw)
        if not r1 or r1.stop_reason != "tool_use":
            continue
        use = [b for b in r1.content if b.type == "tool_use"][0]
        full = [b.model_dump(exclude_none=True) for b in r1.content]
        bare = [{"type": "tool_use", "id": use.id, "name": use.name, "input": use.input}]
        await attempt(f"{label}: second call WITH the thinking block", messages=q + [{"role": "assistant", "content": full}, result(use.id)], **kw)
        await attempt(f"{label}: second call WITHOUT the thinking block, thinking on", messages=q + [{"role": "assistant", "content": bare}, result(use.id)], **kw)


async def main():
    k = key()
    print(f"== Anthropic handler, live: adaptive model {ADAPTIVE}, budget model {BUDGET}", flush=True)
    wanted = {p.strip() for p in os.environ.get("EVA_LIVE_PARTS", "1,2,3,4,5,6").split(",")}
    if wanted & {"3", "4", "5", "6"}:        # parts 1 and 2 spend nothing, so only the others need credit
        await preflight(k)
    t0 = time.time()
    try:
        if "1" in wanted:
            await part1_models(k)
        if "2" in wanted:
            await part2_failures(k)
        if "3" in wanted or "4" in wanted:
            await part3_and_4_shapes_and_loops(k)
        if "5" in wanted:
            await part5_other_provider_history(k)
        if "6" in wanted:
            await part6_probe_claims(k)
    except Exception as exc:
        check("script ran to the end", False, f"{type(exc).__name__}: {short(exc, k)}")
    failed = [r for r in results if not r["ok"]]
    print(f"\nSUMMARY: {len([r for r in results if r['ok'] and not r.get('finding')])} checks passed, {len(failed)} failed, "
          f"{len([r for r in results if r.get('finding')])} findings; {int(time.time() - t0)} s", flush=True)
    for r in failed:
        print(f"  FAILED: {r['check']}  -- {r['detail']}")
    path = os.path.join(os.path.expanduser("~"), "eva_test_logs", "anthropic_handler_live_report.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"models": [ADAPTIVE, BUDGET], "time": time.strftime("%Y-%m-%d %H:%M:%S"), "results": results}, f, indent=2, ensure_ascii=False)
    print(f"  report: {path}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
