# providers/handlers/openai_http.py
#
# Shared base for the native handlers of providers that speak the OpenAI chat-completions protocol over plain HTTP
# and have no official Python SDK: Moonshot (Kimi, TR-06) and DeepSeek (TR-05).
#
# What is here is everything the two have in common: the httpx client, the server-sent-events parser (reasoning
# deltas, text, tool-call fragments assembled by index, usage in either place), the non-streaming path, error
# classification, and the TR-01 replay record (the exact assistant message handed back on the next step).  What
# differs per provider is a handful of small hooks: the base URL, how the reasoning level becomes request fields, a
# usage quirk, and any fix-up of the outgoing messages.  Providers with an official SDK (openai, groq, anthropic,
# ollama) keep their own handlers.

from __future__ import annotations

import json
from logging import getLogger
from typing import Any, AsyncGenerator, Dict, List, Optional

import httpx

from core.error_handling import classify_error
from core.types import (
    AssistantRecordChunk,
    ErrorChunk,
    ReasoningChunk,
    StreamChunk,
    TextChunk,
)
from providers.replay import policy_for, prepare_outgoing
from providers.usage import make_usage_chunk
from utils.tool_normalizer import build_tool_calls, history_arguments

logger = getLogger(__name__)

# Thinking can take a long time before the first token; connecting must not.
TIMEOUT = httpx.Timeout(connect=15.0, read=300.0, write=30.0, pool=15.0)


class ProviderHTTPError(Exception):
    """An error response from the provider. Carries ``status_code`` (and the body's ``type`` / ``code``) so
    core.error_handling.classify_error handles it like any SDK's status error."""

    def __init__(self, message: str, *, status_code: Optional[int] = None,
                 type: Optional[str] = None, code: Optional[str] = None):  # noqa: A002
        super().__init__(message)
        self.status_code = status_code
        self.type = type
        self.code = code


class OpenAICompatibleHTTPHandler:
    """Streaming + non-streaming chat completions, reasoning, tool calls, usage and the replay record, over httpx."""

    # --- set by each provider ---------------------------------------------------------------------------------
    PROVIDER: str = ""                      # registry name, e.g. "moonshot"
    DISPLAY: str = ""                       # for messages, e.g. "Moonshot"
    BASE_URL: str = ""
    CHAT_PATH: str = "/chat/completions"
    ERROR_CLASS = ProviderHTTPError
    SEND_STREAM_USAGE_OPTION: bool = False  # ask for a final usage chunk with stream_options.include_usage

    def __init__(self, config: Dict[str, Any]):
        self.api_key = config["api_key"]
        self.model = self.normalise_model(config["model"])
        self.base_url = (config.get("base_url") or self.BASE_URL).rstrip("/")
        self._transport = config.get("_transport")   # tests inject an httpx.MockTransport; production never sets it
        self._policy = policy_for(self.PROVIDER)     # TR-01: what this provider needs back in assistant messages

        self.provider_tools = config.get("provider_tools", [])
        self.tool_classes = config.get("tool_classes", {})
        self.dispatcher = config.get("dispatcher")

        # Optional max_tokens / temperature, gated by per-model support -- core/providers/param_support.py.
        self._max_tokens = config.get("max_tokens")
        self._temperature = config.get("temperature")
        self._token_limit_param = "max_tokens"
        if self._max_tokens is not None or self._temperature is not None:
            from core.providers.param_support import get_param_support  # noqa: PLC0415
            support = get_param_support(self.PROVIDER, self.model)
            self._token_limit_param = support.token_limit_param
            if self._temperature is not None and not support.supports_temperature:
                logger.debug("%s_handler: temperature requested but unsupported for this model -- omitting", self.PROVIDER,
                             extra={"model": self.model})
                self._temperature = None

    # ------------------------------------------------------------------
    # Hooks a provider overrides
    # ------------------------------------------------------------------

    @staticmethod
    def normalise_model(model: str) -> str:
        return model

    def extra_request_fields(self, reasoning: Optional[str]) -> Dict[str, Any]:
        """Provider-specific request fields for the session's reasoning level (None / "off" = not requested)."""
        return {}

    def adjust_messages(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Last fix-up of the outgoing history, after the replay policy has been applied."""
        return messages

    def normalise_usage(self, usage: Dict[str, Any]) -> Dict[str, Any]:
        """Bring a provider's usage dict to the OpenAI shape providers/usage.py reads."""
        return usage

    # ------------------------------------------------------------------
    # Request
    # ------------------------------------------------------------------

    def _build_request(self, system_prompt: str, messages: List[Dict[str, Any]], stream: bool,
                       reasoning: Optional[str]) -> Dict[str, Any]:
        messages = prepare_outgoing(messages, self._policy)   # TR-01: private keys never reach the provider
        messages = self.adjust_messages(messages)
        if system_prompt:
            messages = [{"role": "system", "content": system_prompt}] + messages
        req: Dict[str, Any] = {"model": self.model, "messages": messages, "stream": stream}
        if stream and self.SEND_STREAM_USAGE_OPTION:
            req["stream_options"] = {"include_usage": True}
        req.update(self.extra_request_fields(reasoning))
        if self.provider_tools:
            req["tools"] = self.provider_tools
            req["tool_choice"] = "auto"
        if self._max_tokens is not None and self._token_limit_param:
            req[self._token_limit_param] = self._max_tokens
        if self._temperature is not None:
            req["temperature"] = self._temperature
        return req

    def _client(self) -> httpx.AsyncClient:
        kwargs: Dict[str, Any] = {"timeout": TIMEOUT}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.AsyncClient(**kwargs)

    @property
    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    @property
    def _url(self) -> str:
        return f"{self.base_url}{self.CHAT_PATH}"

    def _error_from(self, status: int, body: str):
        message, etype, code = body.strip()[:500] or f"HTTP {status}", None, None
        try:
            parsed = json.loads(body)
            err = parsed.get("error") if isinstance(parsed, dict) else None
            if isinstance(err, dict):
                message = str(err.get("message") or message)
                etype, code = err.get("type"), err.get("code")
        except ValueError:
            pass
        return self.ERROR_CLASS(f"{self.DISPLAY} HTTP {status}: {message}", status_code=status,
                                type=str(etype) if etype else None, code=str(code) if code else None)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def create_message(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        stream: bool = True,
        reasoning: Optional[str] = None,
    ) -> AsyncGenerator[StreamChunk, None]:
        req = self._build_request(system_prompt, messages, stream, reasoning)
        logger.debug(
            "%s_handler -- sending request", self.PROVIDER,
            extra={"model": self.model, "stream": stream, "reasoning": reasoning, "msg_count": len(req["messages"]),
                   "tool_count": len(self.provider_tools)},
        )
        try:
            if stream:
                async for chunk in self._stream(req):
                    yield chunk
            else:
                async for chunk in self._single(req):
                    yield chunk
        except httpx.TimeoutException as exc:
            logger.warning("%s_handler -- timeout", self.PROVIDER, extra={"model": self.model, "exc_class": type(exc).__name__})
            yield ErrorChunk(message=f"{self.DISPLAY} request timed out ({type(exc).__name__}).", provider=self.PROVIDER, error_type="timeout")
        except httpx.TransportError as exc:
            logger.warning("%s_handler -- transport error", self.PROVIDER, extra={"model": self.model, "exc_class": type(exc).__name__})
            yield ErrorChunk(message=f"Could not reach {self.DISPLAY} ({type(exc).__name__}).", provider=self.PROVIDER, error_type="provider_down")
        except Exception as exc:
            err_type = classify_error(exc)
            logger.error(
                "%s_handler -- unhandled LLM exception", self.PROVIDER, exc_info=exc,
                extra={"model": self.model, "exc_class": type(exc).__name__, "eva_error_type": err_type.value,
                       "error": str(exc)[:400]},
            )
            yield ErrorChunk(message=str(exc).replace(self.api_key, "<redacted>"), provider=self.PROVIDER, error_type=err_type.value)

    # ------------------------------------------------------------------
    # Non-streaming
    # ------------------------------------------------------------------

    async def _single(self, req: Dict[str, Any]) -> AsyncGenerator[StreamChunk, None]:
        async with self._client() as client:
            resp = await client.post(self._url, headers=self._headers, json=req)
        if resp.status_code >= 400:
            raise self._error_from(resp.status_code, resp.text)
        data = resp.json()
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        reasoning = msg.get("reasoning_content") or ""
        text = msg.get("content") or ""
        calls = [{"id": c.get("id") or "", "name": (c.get("function") or {}).get("name") or "",
                  "arguments": (c.get("function") or {}).get("arguments") or ""} for c in (msg.get("tool_calls") or [])]
        if reasoning:
            yield ReasoningChunk(content=reasoning)
        for chunk in self._finish(text, reasoning, calls, choice.get("finish_reason"), data.get("usage"), emit_text=True):
            yield chunk

    # ------------------------------------------------------------------
    # Streaming
    # ------------------------------------------------------------------

    async def _stream(self, req: Dict[str, Any]) -> AsyncGenerator[StreamChunk, None]:
        text_parts: List[str] = []
        reasoning_parts: List[str] = []
        acc: Dict[int, Dict[str, str]] = {}      # tool-call index -> {id, name, arguments}
        finish: Optional[str] = None
        usage: Optional[Dict[str, Any]] = None
        n_chunks = 0

        async with self._client() as client:
            async with client.stream("POST", self._url, headers=self._headers, json=req) as resp:
                if resp.status_code >= 400:
                    raise self._error_from(resp.status_code, (await resp.aread()).decode("utf-8", "replace"))
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue                     # blank keep-alives and ":" comments
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload)
                    except ValueError:
                        logger.warning("%s_handler -- unparseable stream line", self.PROVIDER, extra={"line": payload[:120]})
                        continue
                    if isinstance(chunk, dict) and chunk.get("error"):
                        err = chunk["error"] if isinstance(chunk["error"], dict) else {"message": str(chunk["error"])}
                        raise self.ERROR_CLASS(f"{self.DISPLAY} stream error: {err.get('message')}", type=err.get("type"),
                                               code=str(err["code"]) if err.get("code") else None)
                    n_chunks += 1
                    # Usage: top level (OpenAI shape, a final chunk with no choices) or inside the last choice.
                    if isinstance(chunk.get("usage"), dict):
                        usage = chunk["usage"]
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0]
                    if isinstance(choice.get("usage"), dict):
                        usage = choice["usage"]
                    delta = choice.get("delta") or {}

                    if delta.get("reasoning_content"):
                        reasoning_parts.append(delta["reasoning_content"])
                        yield ReasoningChunk(content=delta["reasoning_content"])
                    if delta.get("content"):
                        text_parts.append(delta["content"])
                        yield TextChunk(content=delta["content"])
                    for tc in delta.get("tool_calls") or []:
                        idx = tc.get("index") if isinstance(tc.get("index"), int) else 0
                        slot = acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] = fn["name"]
                        if fn.get("arguments"):
                            slot["arguments"] += fn["arguments"]
                    if choice.get("finish_reason"):
                        finish = choice["finish_reason"]

        if n_chunks == 0:
            logger.warning("%s_handler -- empty stream", self.PROVIDER, extra={"model": self.model})
            yield ErrorChunk(
                message=(f"{self.DISPLAY} returned an empty streaming response with no content. The request may have been "
                         "silently rate-limited or rejected. Trying next provider in fallback chain if configured."),
                provider=self.PROVIDER, error_type="provider_down",
            )
            return
        calls = [acc[i] for i in sorted(acc)]
        for chunk in self._finish("".join(text_parts), "".join(reasoning_parts), calls, finish, usage, emit_text=False):
            yield chunk

    # ------------------------------------------------------------------
    # Shared tail: tool calls / finish marker / usage / replay record
    # ------------------------------------------------------------------

    def _finish(self, text: str, reasoning: str, calls: List[Dict[str, str]], finish: Optional[str],
                usage: Optional[Dict[str, Any]], *, emit_text: bool):
        """The chunks that end a model call. ``emit_text``: the text was not streamed yet (non-streaming response)."""
        if calls:
            yield from build_tool_calls([(c["id"], c["name"], c["arguments"]) for c in calls], finish)
        elif emit_text:
            yield TextChunk(content=text, finish_reason=finish)
        else:
            yield TextChunk(content="", finish_reason=finish)
        if isinstance(usage, dict):
            yield make_usage_chunk(self.normalise_usage(usage), provider=self.PROVIDER, model=self.model)

        # The exact assistant message, to be handed back verbatim on the next step (replay policy: use_wire) --
        # except arguments that cannot be read, which must not go back into the history.
        if calls or reasoning:
            wire: Dict[str, Any] = {"role": "assistant", "content": text or None}
            if reasoning:
                wire["reasoning_content"] = reasoning
            if calls:
                wire["tool_calls"] = [
                    {"id": c["id"], "type": "function",
                     "function": {"name": c["name"], "arguments": history_arguments(c["arguments"])}}
                    for c in calls
                ]
            yield AssistantRecordChunk(provider=self.PROVIDER, model=self.model, wire=wire)
