# providers/handlers/moonshot_handler.py
#
# Native Moonshot AI (Kimi) handler (TR-06).
#
# Moonshot has no official Python SDK, so this talks to its OpenAI-compatible REST API
# (https://api.moonshot.ai/v1/chat/completions) with a thin httpx client and its own server-sent-events parser, both
# in providers/handlers/openai_http.py (shared with the DeepSeek handler).  Before this handler existed Kimi was
# served by the generic LiteLLM gateway; LiteLLM hides two things this handler needs to see: the model's reasoning
# (``reasoning_content``) in the exact form it was produced, and the exact assistant message to hand back on the
# next step of a tool conversation (providers/replay.py, TR-01).
#
# Facts this handler relies on (checked against the live API, 2026-11):
#   * K3 thinking is always on; ``reasoning_effort`` takes low / high / max.
#   * Reasoning arrives as ``reasoning_content`` (deltas when streaming).
#   * Usage arrives inside the last choice (``choices[0].usage``); cache hits as a top-level ``cached_tokens``.
#   * Kimi ACCEPTS a tool-round assistant message with or without ``reasoning_content`` (and with the one-space
#     filler), so replaying it is not what keeps a request from failing -- it keeps the model's own earlier
#     reasoning in view.  Sent back verbatim as the "wire" record regardless.
#   * Rate limits are per account (a new account may be limited to a handful of requests a minute): a 429 is raised
#     as a normal, classifiable error.

from __future__ import annotations

from typing import Any, Dict, Optional

from providers.handlers.openai_http import OpenAICompatibleHTTPHandler, ProviderHTTPError

PROVIDER = "moonshot"
BASE_URL = "https://api.moonshot.ai/v1"

# EVA's unified reasoning vocabulary -> Moonshot's reasoning_effort (low / high / max).
_EFFORT = {"minimal": "low", "low": "low", "medium": "high", "high": "high", "xhigh": "max"}


def reasoning_effort(level: Optional[str]) -> Optional[str]:
    """Moonshot's ``reasoning_effort`` for an EVA level, or None to send nothing (None / "off": thinking cannot be
    turned off, so the model's own default applies)."""
    if level in (None, "off"):
        return None
    return _EFFORT.get(level, "high")


class MoonshotAPIError(ProviderHTTPError):
    """An error response from Moonshot (carries ``status_code``, ``type``, ``code`` for the error classifier)."""


class MoonshotHandler(OpenAICompatibleHTTPHandler):
    """Moonshot (Kimi) over httpx: streaming + non-streaming, reasoning, tool calls, usage, replay record."""

    PROVIDER = PROVIDER
    DISPLAY = "Moonshot"
    BASE_URL = BASE_URL
    ERROR_CLASS = MoonshotAPIError

    @staticmethod
    def normalise_model(model: str) -> str:
        # While Kimi was served through the LiteLLM gateway EVA accepted the model both bare and prefixed
        # ("moonshot/kimi-k3"); a session saved in the prefixed form must keep working.
        return model.removeprefix("moonshot/")

    def extra_request_fields(self, reasoning: Optional[str]) -> Dict[str, Any]:
        effort = reasoning_effort(reasoning)
        return {"reasoning_effort": effort} if effort else {}

    def normalise_usage(self, usage: Dict[str, Any]) -> Dict[str, Any]:
        # Moonshot reports cache hits as a top-level ``cached_tokens``; providers/usage.py reads the OpenAI shape.
        if isinstance(usage.get("cached_tokens"), int) and not (usage.get("prompt_tokens_details") or {}).get("cached_tokens"):
            usage = {**usage, "prompt_tokens_details": {"cached_tokens": usage["cached_tokens"]}}
        return usage
