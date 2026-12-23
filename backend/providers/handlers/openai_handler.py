# providers/handlers/openai_handler.py

import logging
from typing import List, Dict, Any, AsyncGenerator, Optional
from utils.tool_normalizer import build_tool_calls, history_arguments
from openai import AsyncOpenAI

from config.settings import OPENAI_API_MODE
from core.types import (
    AssistantRecordChunk,
    TextChunk,
    ReasoningChunk,
    ErrorChunk,
    UsageChunk,
    StreamChunk,
)
from providers import openai_responses as _rsp
from core.error_handling import classify_error
from providers.usage import make_usage_chunk
from providers.replay import policy_for, prepare_outgoing

_REPLAY_POLICY = policy_for("openai")  # TR-01: what this provider needs back in assistant messages

logger = logging.getLogger(__name__)

# V6.7 -- process-lifetime, in-memory cache of models observed to need
# max_completion_tokens instead of max_tokens. Seeded lazily from
# param_support.py's known-prefix list (o1/o3/o4/gpt-5 -- zero-latency
# fast path for today's known reasoning models) and grown at runtime when
# an unlisted model rejects the wrong name -- see _create_with_token_param_retry().
# No hardcoded list to maintain as OpenAI ships new model names: confirmed
# that neither litellm's public
# get_supported_openai_params() nor its real request-transform code has a
# reliable per-model answer for this, and litellm itself has an open,
# unresolved bug in exactly this area -- so "let the API be the source of
# truth, learn once, remember" is the more robust choice here than trying
# to out-guess OpenAI's own model naming.
_LEARNED_TOKEN_LIMIT_PARAM: Dict[str, str] = {}

# TR-03 (Responses API): features an OpenAI account or model refused, learned once and remembered for the process, in the same
# spirit as the token-limit cache above: let the API be the source of truth instead of guessing per model name.
#   _LEARNED_NO_SUMMARY    -- reasoning summaries refused (on some accounts they need a verified organisation)
#   _LEARNED_NO_ENCRYPTED  -- ``include: reasoning.encrypted_content`` refused (reasoning then cannot be replayed statelessly)
_LEARNED_NO_SUMMARY: set = set()
_LEARNED_NO_ENCRYPTED: set = set()


class OpenAIResponseError(Exception):
    """A failure the Responses API reported inside a stream (``response.failed`` or an ``error`` event), shaped like the SDK's
    status errors (``status_code``) so EVA's error classifier treats it the way it treats an HTTP error."""

    _STATUS = {"rate_limit_exceeded": 429, "insufficient_quota": 429, "server_error": 500, "service_unavailable": 503,
               "invalid_prompt": 400, "context_length_exceeded": 400, "invalid_api_key": 401}

    def __init__(self, code: Optional[str], message: str):
        super().__init__(message or (code or "the OpenAI response failed"))
        self.code = code
        self.status_code = self._STATUS.get(code or "")


def _is_wrong_token_param_error(exc: Exception) -> bool:
    """
    Detects OpenAI's specific "you sent max_tokens/max_completion_tokens
    but this model wants the other one" rejection, so create_message can
    retry once with the corrected name rather than failing the whole turn.
    Matches on the structured `.param` field (set by openai's own SDK from
    the parsed error body -- see core/error_handling.py's structured
    classifier) plus a loose message check, not a blind "any 400" catch --
    an unrelated validation error must not trigger a pointless retry.
    """
    param = getattr(exc, "param", None)
    if param not in ("max_tokens", "max_completion_tokens"):
        return False
    msg = str(exc).lower()
    return "not supported" in msg or "unsupported" in msg or "not permitted" in msg


class OpenAIHandler:
    """
    OpenAI handler
    - Supports tool calling (function calling)
    - Supports reasoning (V6.7: full level range -- see create_message)
    """

    def __init__(self, config: Dict[str, Any]):
        self.client = AsyncOpenAI(api_key=config["api_key"])
        self.model = config["model"]

        self.dispatcher = config.get("dispatcher")
        self.tool_classes = config.get("tool_classes", {})
        self.provider_tools = config.get("provider_tools", [])

        # V6.4/V6.7: optional max_tokens/temperature. token_limit_param
        # starts from param_support.py's known-prefix seed (o1/o3/o4/gpt-5)
        # but is re-checked against the runtime-learned cache on every
        # create_message() call below, since that cache can grow after
        # __init__ ran (a long-lived handler instance, or a second
        # instance for the same model in the same process).
        self._api = (config.get("openai_api") or OPENAI_API_MODE or "responses").strip().lower()
        if self._api not in ("responses", "chat"):
            logger.warning("openai_handler: unknown EVA_OPENAI_API %r, using the Responses API", self._api)
            self._api = "responses"
        self._max_tokens = config.get("max_tokens")
        self._temperature = config.get("temperature")
        self._token_limit_param = "max_tokens"
        if self._max_tokens is not None or self._temperature is not None:
            from core.providers.param_support import get_param_support  # noqa: PLC0415
            _support = get_param_support("openai", self.model)
            self._token_limit_param = _support.token_limit_param
            if self._temperature is not None and not _support.supports_temperature:
                logger.debug(
                    "openai_handler: temperature requested but unsupported for this model — omitting",
                    extra={"model": self.model},
                )
                self._temperature = None

    async def _create_with_token_param_retry(self, req: Dict[str, Any]):
        """
        Calls the OpenAI API with whichever token-limit param name is
        currently in `req`; on the specific "wrong name for this model"
        rejection, swaps to the other name, remembers it in
        _LEARNED_TOKEN_LIMIT_PARAM for every future call to this model in
        this process, and retries exactly once. See module docstring for
        why this replaces trying to pre-guess every current/future
        reasoning model name.
        """
        try:
            return await self.client.chat.completions.create(**req)
        except Exception as exc:
            if not _is_wrong_token_param_error(exc):
                raise
            wrong_param = getattr(exc, "param", None)
            if wrong_param not in req:
                raise  # error wasn't actually about a param we sent -- don't loop
            other_param = "max_completion_tokens" if wrong_param == "max_tokens" else "max_tokens"
            req[other_param] = req.pop(wrong_param)
            _LEARNED_TOKEN_LIMIT_PARAM[self.model] = other_param
            logger.info(
                "openai_handler: model needs %s not %s — retrying once and remembering for future calls",
                other_param, wrong_param,
                extra={"model": self.model},
            )
            return await self.client.chat.completions.create(**req)

    # ------------------------------------------------------------------
    # TR-03: the Responses API path (the default)
    # ------------------------------------------------------------------

    def _build_responses_request(self, system_prompt: str, messages: List[Dict[str, Any]], stream: bool,
                                 reasoning: Optional[str]) -> Dict[str, Any]:
        reasoning_enabled = reasoning not in (None, "off")
        req: Dict[str, Any] = {
            "model": self.model,
            "input": _rsp.convert_messages(messages, model=self.model),
            "stream": stream,
            # Stateless towards OpenAI: EVA keeps the conversation, so nothing is stored on their side and a reasoning item can
            # only be replayed in its encrypted form.
            "store": False,
        }
        if self.model not in _LEARNED_NO_ENCRYPTED:
            req["include"] = ["reasoning.encrypted_content"]
        if system_prompt:
            req["instructions"] = system_prompt
        if self.provider_tools:
            req["tools"] = _rsp.convert_tools(self.provider_tools)
            req["tool_choice"] = "auto"
        if reasoning_enabled:
            req["reasoning"] = {"effort": reasoning}
            if self.model not in _LEARNED_NO_SUMMARY:
                req["reasoning"]["summary"] = "auto"
        if self._max_tokens is not None:
            req["max_output_tokens"] = max(16, int(self._max_tokens))     # the API's minimum is 16
        if self._temperature is not None:
            req["temperature"] = self._temperature
        return req

    def _learn_from_rejection(self, exc: Exception, req: Dict[str, Any]) -> bool:
        """
        A request feature this account or model refuses: drop it, remember it, and say the request should be tried again.
        Matches the structured ``param`` of the API's error (set by the SDK from the response body) or its wording, never a bare 400.
        """
        param = getattr(exc, "param", None) or ""
        msg = str(exc).lower()
        summary = (req.get("reasoning") or {}).get("summary")
        if summary and (param == "reasoning.summary" or "reasoning summar" in msg
                        or ("verif" in msg and "organization" in msg and "summar" in msg)):
            req["reasoning"].pop("summary", None)
            _LEARNED_NO_SUMMARY.add(self.model)
            logger.info("openai_handler: reasoning summaries are refused for %s; retrying without and remembering", self.model)
            return True
        if req.get("include") and (param == "include" or "encrypted_content" in msg):
            req.pop("include", None)
            _LEARNED_NO_ENCRYPTED.add(self.model)
            # reasoning items cannot be replayed from now on: this request and the later ones are built without them
            req["input"] = _rsp.without_reasoning(req["input"])
            logger.info("openai_handler: encrypted reasoning is refused for %s; retrying without and remembering", self.model)
            return True
        return False

    async def _responses_create(self, req: Dict[str, Any]):
        for _ in range(2):
            try:
                return await self.client.responses.create(**req)
            except Exception as exc:  # noqa: BLE001
                if not self._learn_from_rejection(exc, req):
                    raise
        return await self.client.responses.create(**req)

    @staticmethod
    def _finish_reason(response: Any, has_calls: bool) -> str:
        details = getattr(response, "incomplete_details", None)
        reason = getattr(details, "reason", None) if details is not None else None
        if reason == "max_output_tokens":
            return "length"
        if reason:
            return str(reason)
        return "tool_calls" if has_calls else "stop"

    def _finish_chunks(self, response: Any, *, emit_text: bool, reasoning_enabled: bool):
        """The chunks that end a model call: text or tool calls, the finish marker, usage and the replay record."""
        wire = _rsp.output_to_wire(getattr(response, "output", None))
        summary = _rsp.summarise_output(wire)
        calls = summary["calls"]
        if emit_text and reasoning_enabled and summary["reasoning"]:
            yield ReasoningChunk(content=summary["reasoning"])
        finish = self._finish_reason(response, bool(calls))
        if calls:
            for chunk in build_tool_calls([(c["id"], c["name"], c["arguments"]) for c in calls], finish):
                yield chunk
        elif emit_text:
            yield TextChunk(content=summary["text"], finish_reason=finish)
        else:
            yield TextChunk(content="", finish_reason=finish)
        usage = _rsp.usage_view(getattr(response, "usage", None))
        if usage is not None:
            yield make_usage_chunk(usage, provider="openai", model=self.model)
        # The model's own output items (reasoning, message, function calls), handed back verbatim on the next step
        # -- except arguments that cannot be read, which must not go back into the history.
        for item in wire:
            if item.get("type") == "function_call":
                item["arguments"] = history_arguments(item.get("arguments"))
        if calls or any(i.get("type") == "reasoning" for i in wire):
            yield AssistantRecordChunk(provider="openai", model=self.model, wire={"output": wire})

    async def _create_message_responses(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        stream: bool = True,
        reasoning: Optional[str] = None,
    ) -> AsyncGenerator[StreamChunk, None]:
        reasoning_enabled = reasoning not in (None, "off")
        req = self._build_responses_request(system_prompt, messages, stream, reasoning)
        try:
            if not stream:
                response = await self._responses_create(req)
                error = getattr(response, "error", None)
                if error is not None:
                    raise OpenAIResponseError(getattr(error, "code", None), getattr(error, "message", "") or "")
                for chunk in self._finish_chunks(response, emit_text=True, reasoning_enabled=reasoning_enabled):
                    yield chunk
                return

            _raw_stream = await self._responses_create(req)
            final = None
            summary_parts = 0
            async with _raw_stream as events:
                async for ev in events:
                    kind = getattr(ev, "type", "")
                    if kind in ("response.output_text.delta", "response.refusal.delta"):
                        if getattr(ev, "delta", None):
                            yield TextChunk(content=ev.delta)
                    elif kind in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
                        if reasoning_enabled and getattr(ev, "delta", None):
                            yield ReasoningChunk(content=ev.delta)
                    elif kind == "response.reasoning_summary_part.added":
                        if reasoning_enabled and summary_parts:
                            yield ReasoningChunk(content="\n\n")           # a new summary paragraph
                        summary_parts += 1
                    elif kind in ("response.completed", "response.incomplete"):
                        final = ev.response
                    elif kind == "response.failed":
                        error = getattr(ev.response, "error", None)
                        raise OpenAIResponseError(getattr(error, "code", None), getattr(error, "message", "") or "")
                    elif kind == "error":
                        raise OpenAIResponseError(getattr(ev, "code", None), getattr(ev, "message", "") or "")
            if final is None:
                raise OpenAIResponseError(None, "The OpenAI stream ended before the response was complete (the connection dropped or timed out).")
            for chunk in self._finish_chunks(final, emit_text=False, reasoning_enabled=reasoning_enabled):
                yield chunk

        except Exception as e:
            _err_type = classify_error(e)
            logger.error(
                "openai_handler_exception",
                exc_info=e,
                extra={
                    "model": self.model,
                    "exc_class": type(e).__name__,
                    "eva_error_type": _err_type.value,
                    "error": str(e)[:400],
                },
            )
            yield ErrorChunk(message=str(e), provider="openai", error_type=_err_type.value)

    async def create_message(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        stream: bool = True,
        reasoning: Optional[str] = None,
    ) -> AsyncGenerator[StreamChunk, None]:
        """One model call. The Responses API by default (TR-03); EVA_OPENAI_API=chat keeps the older chat completions path."""
        if self._api == "chat":
            async for chunk in self._create_message_chat(system_prompt, messages, stream, reasoning):
                yield chunk
        else:
            async for chunk in self._create_message_responses(system_prompt, messages, stream, reasoning):
                yield chunk

    async def _create_message_chat(
        self,
        system_prompt: str,
        messages: List[Dict[str, str]],
        stream: bool = True,
        reasoning: Optional[str] = None,
    ) -> AsyncGenerator[StreamChunk, None]:
        """
        The chat completions path (EVA_OPENAI_API=chat).

        reasoning: V6.7 -- one of core.providers.reasoning_support.
        REASONING_LEVELS ("minimal"/"low"/"medium"/"high"/"xhigh"), or
        None/"off" to disable. Passed straight through as OpenAI's own
        `reasoning.effort` -- no EVA-side level mapping needed, OpenAI
        already accepts this exact vocabulary. Which levels a specific
        model actually supports isn't reliably knowable in advance (see
        module docstring); an unsupported level surfaces as a normal
        classified provider error rather than being pre-validated here.
        """
        reasoning_enabled = reasoning not in (None, "off")

        messages = prepare_outgoing(messages, _REPLAY_POLICY)   # TR-01: private keys never reach the provider

        if system_prompt:
            messages = [{"role": "system", "content": system_prompt}] + messages

        token_limit_param = _LEARNED_TOKEN_LIMIT_PARAM.get(self.model, self._token_limit_param)

        # Prompt caching: no request-side config needed. OpenAI automatically
        # caches (and discounts) the longest matching prompt prefix across
        # requests to the same model, with no opt-in parameter and no
        # request-shape change required, for prompts over roughly 1024
        # tokens (verified against OpenAI's own prompt-caching docs, July
        # 2026). EVA's baseline system prompt (platform preamble + tool
        # manifest) already clears that floor, so the repeated identical
        # sends within one execution's ReAct loop (see core/agent_engine.py)
        # should already benefit here with zero code changes.
        req: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": stream,
        }

        if self.provider_tools:
            req["tools"] = self.provider_tools
            req["tool_choice"] = "auto"

        if reasoning_enabled:
            req["reasoning"] = {"effort": reasoning}

        if stream:
            # Without this OpenAI sends no usage at all on a streamed call.
            req["stream_options"] = {"include_usage": True}

        if self._max_tokens is not None and token_limit_param:
            req[token_limit_param] = self._max_tokens
        if self._temperature is not None:
            req["temperature"] = self._temperature

        try:
            # =============================================
            # NON-STREAMING
            # =============================================
            if not stream:
                response = await self._create_with_token_param_retry(req)
                choice = response.choices[0]
                msg = choice.message

                # reasoning
                r = getattr(msg, "reasoning", None)
                if reasoning_enabled and r:
                    yield ReasoningChunk(content=r)

                # tool call?
                if getattr(msg, "tool_calls", None):
                    for chunk in build_tool_calls(
                            [(c.id, c.function.name, c.function.arguments) for c in msg.tool_calls], choice.finish_reason):
                        yield chunk
                    return

                # text output
                yield TextChunk(
                    content=msg.content or "",
                    finish_reason=choice.finish_reason,
                )

                # usage
                if getattr(response, "usage", None):
                    yield make_usage_chunk(response.usage, provider="openai", model=self.model)
                return

            # =============================================
            # STREAMING
            # =============================================
            # In OpenAI SDK 1.x, chat.completions.create() is async def and
            # returns a coroutine.  Await it first to get the AsyncStream, then
            # use the stream as a context manager for proper resource cleanup.
            _raw_stream = await self._create_with_token_param_retry(req)
            async with _raw_stream as stream_resp:
                # OpenAI fragments tool-call arguments across multiple streaming
                # deltas. Accumulate and yield complete ToolCallChunks only when
                # finish_reason == "tool_calls".
                _tc_acc: dict = {}  # index → {id, name, arguments}

                _usage_emitted = False
                async for chunk in stream_resp:
                    if not chunk.choices:
                        # With stream_options.include_usage the final chunk
                        # carries the usage and NO choices -- it used to be
                        # skipped here, so streamed calls reported no usage.
                        if getattr(chunk, "usage", None) and not _usage_emitted:
                            _usage_emitted = True
                            yield make_usage_chunk(chunk.usage, provider="openai", model=self.model)
                        continue

                    choice = chunk.choices[0]
                    delta = choice.delta

                    # reasoning
                    if reasoning_enabled and getattr(delta, "reasoning", None):
                        yield ReasoningChunk(content=delta.reasoning)

                    # Accumulate tool-call fragments (do NOT yield individual deltas)
                    if getattr(delta, "tool_calls", None):
                        for c in delta.tool_calls:
                            idx = c.index if c.index is not None else 0
                            if idx not in _tc_acc:
                                _tc_acc[idx] = {"id": "", "name": "", "arguments": ""}
                            if c.id:
                                _tc_acc[idx]["id"] = c.id
                            _fn = getattr(c, "function", None)
                            if _fn and _fn.name:
                                _tc_acc[idx]["name"] = _fn.name
                            if _fn and _fn.arguments:
                                _tc_acc[idx]["arguments"] += _fn.arguments

                    # text
                    if getattr(delta, "content", None):
                        yield TextChunk(content=delta.content)

                    if choice.finish_reason is not None:
                        if _tc_acc and choice.finish_reason in ("tool_calls", "length"):
                            # Yield the assembled tool calls -- also when cut off ("length"), never drop them
                            for call_chunk in build_tool_calls(
                                    [(_tc_acc[i]["id"], _tc_acc[i]["name"], _tc_acc[i]["arguments"]) for i in sorted(_tc_acc)],
                                    choice.finish_reason):
                                yield call_chunk
                        else:
                            yield TextChunk(content="", finish_reason=choice.finish_reason)

                    if getattr(chunk, "usage", None) and not _usage_emitted:
                        _usage_emitted = True
                        yield make_usage_chunk(chunk.usage, provider="openai", model=self.model)

        except Exception as e:
            _err_type = classify_error(e)
            logger.error(
                "openai_handler_exception",
                exc_info=e,
                extra={
                    "model": self.model,
                    "exc_class": type(e).__name__,
                    "eva_error_type": _err_type.value,
                    "error": str(e)[:400],
                },
            )
            # Use EVA's error taxonomy so FALLBACK_ERROR_TYPES matching works.
            yield ErrorChunk(
                message=str(e),
                provider="openai",
                error_type=_err_type.value,
            )
