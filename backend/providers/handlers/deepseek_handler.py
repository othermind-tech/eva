# providers/handlers/deepseek_handler.py
#
# Native DeepSeek handler (TR-05).
#
# DeepSeek has no official Python SDK; its API is OpenAI-compatible, so this uses the shared httpx client and
# server-sent-events parser in providers/handlers/openai_http.py (also behind the Kimi handler).  Before this handler
# existed DeepSeek was served by the generic LiteLLM gateway.
#
# What the handler encodes, from DeepSeek's documentation and LiteLLM's source, and CHECKED against the live API on
# 2026-11-13 (tests/test_deepseek_handler_live.py, model deepseek-flash):
#   * Thinking is a request field, ``thinking: {"type": "enabled" | "disabled"}``, and is turned off by sending
#     "disabled" EXPLICITLY (omitting the field leaves the model's default).  Depth is the top-level
#     ``reasoning_effort`` (documented low / high / max; the server also validates minimal, medium, xhigh, ultra,
#     none and rejects anything else with a 422).  Checked live: all of them are accepted.  DeepSeek's own mapping
#     sends xhigh DOWN to high, so EVA's strongest level is sent as "max" explicitly (see ``_EFFORT``).
#   * The reasoning arrives as ``reasoning_content``. With tools in the request DeepSeek's docs say it must be passed
#     back in all later requests; live, a tool-calling assistant message without it IS rejected (HTTP 400, "must be
#     passed back"), while a plain earlier message without it was accepted. A single space is accepted everywhere.
#     So when tools are present EVERY assistant message gets the field (the real text when we have it, the filler
#     otherwise): what the docs ask for, and safe even where the server is lenient.
#   * DeepSeek thinks only when the task needs it: a one-word reply streams no reasoning even with thinking on.
#   * Usage carries prompt_cache_hit_tokens / prompt_cache_miss_tokens (providers/usage.py reads the hit count as the
#     cached portion); a final usage chunk is requested with stream_options.include_usage.
#   * 402 means insufficient balance (classified like an auth failure: retrying cannot help).

from __future__ import annotations

from typing import Any, Dict, List, Optional

from providers.handlers.openai_http import OpenAICompatibleHTTPHandler, ProviderHTTPError

PROVIDER = "deepseek"
BASE_URL = "https://api.deepseek.com"
FILLER = " "


# EVA's unified reasoning vocabulary -> DeepSeek's reasoning_effort (low / high / max), same shape as Kimi's.
_EFFORT = {"minimal": "low", "low": "low", "medium": "high", "high": "high", "xhigh": "max"}


def reasoning_effort(level: Optional[str]) -> Optional[str]:
    """DeepSeek's ``reasoning_effort`` for an EVA level, or None to send nothing (None / "off": thinking is off)."""
    if level in (None, "off"):
        return None
    return _EFFORT.get(level, "high")


def thinking_field(level: Optional[str]) -> Dict[str, str]:
    """DeepSeek's ``thinking`` request field for an EVA reasoning level: any level means on, None / "off" means an
    explicit off."""
    return {"type": "disabled" if level in (None, "off") else "enabled"}


class DeepSeekAPIError(ProviderHTTPError):
    """An error response from DeepSeek (carries ``status_code``, ``type``, ``code`` for the error classifier)."""


class DeepSeekHandler(OpenAICompatibleHTTPHandler):
    """DeepSeek over httpx: streaming + non-streaming, reasoning, tool calls, usage, replay record."""

    PROVIDER = PROVIDER
    DISPLAY = "DeepSeek"
    BASE_URL = BASE_URL
    ERROR_CLASS = DeepSeekAPIError
    SEND_STREAM_USAGE_OPTION = True

    def extra_request_fields(self, reasoning: Optional[str]) -> Dict[str, Any]:
        fields: Dict[str, Any] = {"thinking": thinking_field(reasoning)}
        effort = reasoning_effort(reasoning)
        if effort:                                   # depth only matters while thinking is on
            fields["reasoning_effort"] = effort
        return fields

    def adjust_messages(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """With tools in the request every assistant message must carry reasoning_content (see the header)."""
        if not self.provider_tools:
            return messages
        out: List[Dict[str, Any]] = []
        for msg in messages:
            if isinstance(msg, dict) and msg.get("role") == "assistant" and not msg.get("reasoning_content"):
                msg = {**msg, "reasoning_content": FILLER}
            out.append(msg)
        return out
