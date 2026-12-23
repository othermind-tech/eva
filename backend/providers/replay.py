# providers/replay.py
"""
TR-01: provider-owned replay of assistant messages.

Why this exists
---------------
While the agent loop runs tools it keeps the conversation as a list of OpenAI-style message dicts and
sends the whole list back to the model on every step. Until now the assistant message of a tool round was
rebuilt as {"role": "assistant", "content": None, "tool_calls": [...]}: the model's own narration was
dropped and so was its reasoning. Several providers need that reasoning back (DeepSeek rejects a request
with tools if an assistant message lacks ``reasoning_content``; Anthropic's manual-thinking models want the
thinking block with its signature; Gemini 3 wants its thought signatures), and the others answer better when
they see their own earlier reasoning. (Kimi K3 documents wanting the complete assistant message back, but its
API was checked live and accepts a tool round without it, so for Kimi this is about quality, not about errors.)

What an assistant message in the loop's history looks like now
--------------------------------------------------------------
    {"role": "assistant",
     "content": "<narration the model wrote before calling tools>" | None,
     "reasoning": "<its reasoning text>",               # portable form, only if there was any
     "tool_calls": [...],
     "_replay": {"provider": ..., "model": ..., "wire": {...} | None}}   # provider-owned, opaque

``content`` / ``reasoning`` / ``tool_calls`` are the portable ("canon") form. ``_replay.wire`` is the exact
provider message when a handler supplied one (see core.types.AssistantRecordChunk); the core never reads it.

The one rule that keeps the core simple
---------------------------------------
Nothing but a handler ever turns that history into a provider request. Every handler calls
``prepare_outgoing(messages, policy)`` first. It

  * never mutates the caller's list or dicts (the loop's history keeps ``reasoning`` and ``_replay``);
  * removes the private keys, so they can never reach a provider;
  * sends the portable reasoning under the provider's own field name when its policy says so, and fills
    the field with the provider's filler value when a tool-calling message has no reasoning (history that
    came from another provider, or from the database, which stores none yet);
  * when the policy allows and the record was made by the same provider, sends ``wire`` verbatim.

The per-provider facts live in POLICIES below as data, next to the one place that applies them.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

REPLAY_KEY = "_replay"
REASONING_KEY = "reasoning"


@dataclass(frozen=True)
class ReplayPolicy:
    """What one provider needs back in assistant messages."""
    provider: str
    # Key of the assistant message that carries the reasoning text on the wire, or None = never send it.
    reasoning_field: Optional[str] = None
    # Value sent under reasoning_field when a tool-calling assistant message has no reasoning, or None = omit.
    filler: Optional[str] = None
    # Send ``_replay.wire`` verbatim when the record was made by this same provider.
    use_wire: bool = False


# Only facts that are documented or verified belong here. A provider that is not listed gets NONE:
# narration is still replayed (it is plain ``content``), reasoning is not sent.
NONE = ReplayPolicy(provider="")

POLICIES: Dict[str, ReplayPolicy] = {
    # Gateway (LiteLLM) providers whose APIs take the reasoning back as ``reasoning_content``.
    # DeepSeek, native handler (TR-05): ``reasoning_content`` is required on every assistant message when the
    # request carries tools (HTTP 400 without it, per its documentation and LiteLLM's source -- not yet probed
    # live); a single space is accepted. The handler sends its own message verbatim, and also guarantees the
    # field on every assistant message (providers/handlers/deepseek_handler.py).
    "deepseek": ReplayPolicy(provider="deepseek", reasoning_field="reasoning_content", filler=" ", use_wire=True),
    # Kimi (Moonshot) K3, native handler (TR-06). Checked live against Kimi's own API with LiteLLM out of the
    # way: it ACCEPTS a tool-round assistant message with the real ``reasoning_content``, with the one-space
    # filler, and without the field at all -- it does not require it. We still send the model's own reasoning
    # back (so it keeps its earlier thinking in view), and the handler's exact assistant message verbatim.
    "moonshot": ReplayPolicy(provider="moonshot", reasoning_field="reasoning_content", filler=" ", use_wire=True),
    # Anthropic (TR-02): thinking blocks carry a signature the API requires back, unchanged, on the assistant turn
    # of a tool loop, so the handler returns its exact content blocks and they are sent back verbatim. Reasoning
    # text is never sent as text (no reasoning_field): the only thing replayed is the signed block itself.
    "anthropic": ReplayPolicy(provider="anthropic", use_wire=True),
    # Ollama's chat API carries the model's thinking in ``message.thinking``; its docs append the whole
    # assistant message, thinking included, when continuing a tool conversation.
    # Verified live 2026-11-18 (TR-04, qwen3:8b on a local server): replaying ``thinking`` made the model recall a
    # code it had chosen only in its thinking (in 3 of 3 runs, once a code only the thinking held); the other field
    # name ``reasoning`` was accepted and ignored. The native API needs no filler.
    "ollama": ReplayPolicy(provider="ollama", reasoning_field="thinking"),
    # Ollama Cloud (TR-04): the handler talks to Ollama's OpenAI-compatible endpoint, which returns the model's
    # reasoning in ``message.reasoning`` and, probed on the local server's /v1 (same software; qwen3:8b), takes it back
    # under ``reasoning`` and uses it (``reasoning_content`` and ``thinking`` were accepted but had no effect). NOT
    # verified against the hosted ollama.com endpoint (no API key was available): a hosted model that rejects the
    # field would show as an HTTP 400 on a tool round. No filler: the field is not required.
    "ollama_cloud": ReplayPolicy(provider="ollama_cloud", reasoning_field="reasoning"),
    # Groq (TR-04, probed live 2026-11-18 on gpt-oss-20b and qwen3.8-27b): an assistant message takes the
    # reasoning back under ``reasoning`` (``reasoning_content`` and ``thinking`` are rejected with HTTP 400,
    # "property ... is unsupported"), on a plain assistant message and on a tool-round one, and the model USES
    # it: asked to pick a code in its private reasoning and recall it after a tool round, the model that got its
    # reasoning back recalled the code in 5 of 5 runs where the reasoning held one, without it in 0 of 5.
    # NOT every Groq model takes it: a model that does not reason rejects the field with HTTP 400 ("reasoning is
    # not supported with this model"), and history can come from another provider that reasoned. So the Groq
    # handler uses this policy only for a model the capability registry says reasons, and NONE otherwise
    # (providers/handlers/groq_handler.py). No filler: Groq does not require the field.
    "groq": ReplayPolicy(provider="groq", reasoning_field="reasoning"),
    # openai is not listed on purpose (TR-03): its handler talks to the Responses API and reads the record itself
    # (providers/openai_responses.py: it hands back the model's own output items, reasoning items included, for the same model).
    # Deliberately not listed (reasoning not sent): every other gateway provider. See the design note for the live
    # probes that decide each one.
}


def policy_for(provider: Optional[str]) -> ReplayPolicy:
    """The replay policy of a provider (registry/canonical name), or NONE."""
    if not provider:
        return NONE
    return POLICIES.get(provider, NONE)


def _is_assistant_with_tool_calls(msg: Dict[str, Any]) -> bool:
    return msg.get("role") == "assistant" and bool(msg.get("tool_calls"))


def _wire_for(msg: Dict[str, Any], wire: Dict[str, Any]) -> Dict[str, Any]:
    """
    The provider's own message, sent back verbatim, except that it may not name a tool call that the history does not answer.

    The portable message (``msg["tool_calls"]``) lists the calls that were run, and a tool reply follows for each. The wire
    message lists what the model asked for. They differ when the engine did not run one of the calls (the step cap landed in the
    middle of a round; found in the installed app on 2026-12-15). A strict provider (DeepSeek, Moonshot, Anthropic) rejects an
    assistant message with a tool call that no tool reply follows (HTTP 400), so such a call is left out of the copy. Everything
    else in the wire message (the reasoning, the narration, the other calls) is kept as it is.
    """
    out = copy.deepcopy(wire)
    portable = msg.get("tool_calls")
    if not isinstance(portable, list):
        return out
    answered = {tc.get("id") for tc in portable if isinstance(tc, dict) and tc.get("id")}
    if not answered:
        return out

    calls = out.get("tool_calls")                                  # OpenAI-style wire (DeepSeek, Moonshot)
    if isinstance(calls, list):
        kept = [tc for tc in calls if not isinstance(tc, dict) or not tc.get("id") or tc["id"] in answered]
        if kept:                                                   # never leave an empty list behind
            out["tool_calls"] = kept

    content = out.get("content")                                   # Anthropic-style wire: tool_use blocks in the content
    if isinstance(content, list):
        blocks = [b for b in content
                  if not (isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id") and b["id"] not in answered)]
        if any(isinstance(b, dict) and b.get("type") == "tool_use" for b in blocks):
            out["content"] = blocks
    return out


def prepare_outgoing(messages: List[Dict[str, Any]], policy: ReplayPolicy) -> List[Dict[str, Any]]:
    """
    The history as this provider should receive it. Returns a NEW list; messages that need no change are
    returned as the same objects, changed ones as copies. See the module docstring for the rules.
    """
    out: List[Dict[str, Any]] = []
    for msg in messages:
        if not isinstance(msg, dict):
            out.append(msg)
            continue

        has_private = REPLAY_KEY in msg or REASONING_KEY in msg
        needs_filler = (
            policy.reasoning_field is not None
            and policy.filler is not None
            and _is_assistant_with_tool_calls(msg)
            and not msg.get(policy.reasoning_field)
            and not (msg.get(REASONING_KEY) or "").strip()
        )
        if not has_private and not needs_filler:
            out.append(msg)
            continue

        record = msg.get(REPLAY_KEY)
        if (
            policy.use_wire
            and policy.provider
            and isinstance(record, dict)
            and record.get("provider") == policy.provider
            and isinstance(record.get("wire"), dict)
        ):
            out.append(_wire_for(msg, record["wire"]))
            continue

        clean = {k: v for k, v in msg.items() if k not in (REPLAY_KEY, REASONING_KEY)}
        if msg.get("role") == "assistant" and policy.reasoning_field:
            text = msg.get(REASONING_KEY)
            if isinstance(text, str) and text.strip():
                if not clean.get(policy.reasoning_field):      # an explicit wire-level value wins
                    clean[policy.reasoning_field] = text
            elif needs_filler:
                clean[policy.reasoning_field] = policy.filler
        out.append(clean)
    return out


def default_record(provider: str, model: str, wire: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The ``_replay`` entry for an assistant message: who made it, and the exact provider message if known."""
    return {"provider": provider or "", "model": model or "", "wire": wire}
