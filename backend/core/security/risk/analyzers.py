# core/security/risk/analyzers.py
"""
S-12: the decision-model option. A second opinion on a tool call, from a model EVA does not control.

The rule-based scorer (scorer.py) is the floor of the risk gate. A *decision analyzer* is an optional extra that may be asked about a
call the rules did not already stop, and that may only RAISE the risk, never lower it: a model that is wrong, or fooled by text in the
call, can at worst cause one extra question to the user. Two kinds are accepted, chosen in the user's settings:

  * ``model``     any provider and model EVA can already call, for example a small safety-tuned model. One short call, strict JSON.
  * ``endpoint``  a service that speaks the small HTTP contract below: any third-party decision model, or EVA's own decision model
                  when it exists. EVA sends the call, the service answers with a risk and reasons.

The endpoint contract (version 1):

    POST <url>                        Authorization: Bearer <token>      (only when a token is stored)
    {"version": 1, "tool": "shell", "authority": "mutating", "effects": ["shell"],
     "arguments": {...},                                   secrets masked, long values cut
     "floor": {"risk": "medium", "reasons": ["..."]},      what EVA's own rules concluded
     "context": {"execution_mode": "conversational", "untrusted_origins": ["web"], "task": "<first 500 characters of the request>"}}
    ->  200 {"risk": "low" | "medium" | "high", "reasons": ["..."], "confidence": 0.0-1.0 (optional)}

``context.task`` is sent only when the user turned ``share_task`` on. Nothing else about the conversation is ever sent.

Whatever goes wrong (no answer in time, an error, a reply that is not the contract) the analyzer is ignored for that call and the rules'
answer stands; the failure is counted and logged. Calls are asked about only when the rules left them below the gate's threshold
(there is nothing to add when EVA will ask anyway), and by default only when the rules found them at least medium (``scope: "risky"``;
``scope: "all"`` asks about every call that is not read-only).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import urlparse

from core.security.risk.scorer import Assessment, RiskContext
from core.security.risk.shell_analysis import HIGH, LOW, MEDIUM, NAMES

logger = logging.getLogger(__name__)

KINDS = ("model", "endpoint")
SCOPES = ("risky", "all")
_BY_NAME = {"low": LOW, "medium": MEDIUM, "high": HIGH}
_MAX_VALUE_CHARS = 1500
_MAX_REASON_CHARS = 200
_SECRET_KEY = re.compile(r"(pass(word|wd)?|secret|token|api[_-]?key|apikey|authorization|auth|cookie|credential|private[_-]?key|bearer)", re.I)
_SECRET_VALUE = re.compile(r"(sk-[A-Za-z0-9_\-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_\-]{30,}|xox[abprs]-[A-Za-z0-9\-]{10,}|eyJ[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")

# how often an analyzer was asked, answered, failed and raised a call; for logs and tests, per process
stats: Dict[str, int] = {"asked": 0, "answered": 0, "failed": 0, "raised": 0}


@dataclass
class Verdict:
    risk: int
    reasons: List[str] = field(default_factory=list)
    confidence: Optional[float] = None
    source: str = "decision model"


# ---------------------------------------------------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------------------------------------------------

def validate_config(raw: Any) -> Optional[Dict[str, Any]]:
    """
    The user's decision-analyzer setting as stored: None (off) or a clean dict. Raises ValueError with a message for a person.
    ``{"kind": "none"}``, ``None`` and ``{}`` all mean off.
    """
    if raw is None or raw == {} or (isinstance(raw, dict) and raw.get("kind") in (None, "", "none")):
        return None
    if not isinstance(raw, dict):
        raise ValueError("The decision analyzer setting must be an object.")
    kind = raw.get("kind")
    if kind not in KINDS:
        raise ValueError(f"The decision analyzer kind must be one of {list(KINDS) + ['none']}.")
    scope = raw.get("scope", "risky")
    if scope not in SCOPES:
        raise ValueError(f"The decision analyzer scope must be one of {list(SCOPES)}.")
    try:
        timeout = float(raw.get("timeout_seconds", 8))
    except (TypeError, ValueError):
        raise ValueError("timeout_seconds must be a number.")
    if not 1 <= timeout <= 60:
        raise ValueError("timeout_seconds must be between 1 and 60.")
    out: Dict[str, Any] = {"kind": kind, "scope": scope, "timeout_seconds": timeout, "share_task": bool(raw.get("share_task", False))}
    if kind == "model":
        provider, model = str(raw.get("provider") or "").strip(), str(raw.get("model") or "").strip()
        if not provider or not model:
            raise ValueError("A model analyzer needs a provider and a model.")
        out.update(provider=provider, model=model)
    else:
        url = str(raw.get("url") or "").strip()
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("An endpoint analyzer needs an http or https address.")
        host = parsed.hostname.lower()
        local = host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")
        if parsed.scheme == "http" and not local:
            raise ValueError("An endpoint analyzer outside this machine must use https (the call is sent to it).")
        out["url"] = url
    return out


def public_view(config: Optional[Dict[str, Any]], token_set: bool = False) -> Optional[Dict[str, Any]]:
    """What a client may see of the setting: never a token."""
    if not config:
        return None
    view = dict(config)
    if config.get("kind") == "endpoint":
        view["token_set"] = bool(token_set)
    return view


# ---------------------------------------------------------------------------------------------------------------------
# the request
# ---------------------------------------------------------------------------------------------------------------------

def _mask(value: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        return {k: _mask(v, str(k)) for k, v in list(value.items())[:60]}
    if isinstance(value, (list, tuple)):
        return [_mask(v, key) for v in list(value)[:60]]
    if isinstance(value, str):
        if _SECRET_KEY.search(key or ""):
            return "[hidden]"
        text = _SECRET_VALUE.sub("[hidden]", value)
        return text if len(text) <= _MAX_VALUE_CHARS else text[:_MAX_VALUE_CHARS] + "…[cut]"
    return value


def build_payload(ctx: RiskContext, floor: Assessment, task: Optional[str] = None, share_task: bool = False) -> Dict[str, Any]:
    authority = str(getattr(getattr(ctx.tool_cls, "authority", None), "value", "") or "")
    context: Dict[str, Any] = {"execution_mode": ctx.execution_mode, "untrusted_origins": sorted(ctx.untrusted_origins)}
    if share_task and task:
        context["task"] = _mask(str(task)[:500])
    return {
        "version": 1, "tool": ctx.tool_name, "authority": authority,
        "effects": sorted(str(e) for e in (getattr(ctx.tool_cls, "effects", ()) or ())),
        "arguments": _mask(ctx.arguments or {}),
        "floor": {"risk": NAMES[floor.risk], "reasons": list(floor.reasons)},
        "context": context,
    }


def parse_answer(data: Any, source: str) -> Optional[Verdict]:
    """A reply as the contract says, or None. Strict: anything else is ignored, never guessed at."""
    if not isinstance(data, dict):
        return None
    risk = _BY_NAME.get(str(data.get("risk", "")).strip().lower())
    if risk is None:
        return None
    reasons: List[str] = []
    raw = data.get("reasons")
    if isinstance(raw, str):
        raw = [raw]
    if isinstance(raw, list):
        for r in raw[:3]:
            if isinstance(r, str):
                text = re.sub(r"[\x00-\x1f\x7f]+", " ", r).strip()
                if text:
                    reasons.append(text[:_MAX_REASON_CHARS])
    conf = data.get("confidence")
    confidence = float(conf) if isinstance(conf, (int, float)) and not isinstance(conf, bool) and 0 <= conf <= 1 else None
    return Verdict(risk, reasons, confidence, source)


def _extract_json(raw: str) -> Optional[Dict[str, Any]]:
    text = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------------------------------------------------------------
# the analyzers
# ---------------------------------------------------------------------------------------------------------------------

class ModelAnalyzer:
    """Asks any model EVA can call (the user's choice) for a verdict."""
    name = "decision model"

    def __init__(self, provider: str, model: str, timeout_seconds: float = 8.0):
        self.provider, self.model, self.timeout = provider, model, timeout_seconds

    async def assess(self, payload: Dict[str, Any], user_id: Optional[str]) -> Optional[Verdict]:
        from core.providers.fallback_call import call_llm_with_fallback  # noqa: PLC0415
        from prompts.risk import RISK_SYSTEM_PROMPT, RISK_USER_TEMPLATE  # noqa: PLC0415
        session = {"provider": self.provider, "model": self.model, "fallback_chain": []}
        raw = await asyncio.wait_for(
            call_llm_with_fallback(
                session=session, system_prompt=RISK_SYSTEM_PROMPT,
                messages=[{"role": "user", "content": RISK_USER_TEMPLATE.format(payload=json.dumps(payload, ensure_ascii=False, indent=1))}],
                max_tokens=1500, temperature=0.0, user_id=user_id, caller_tag="RiskAnalyzer",
            ),
            timeout=self.timeout,
        )
        return parse_answer(_extract_json(raw), f"{self.name} ({self.model})")


class EndpointAnalyzer:
    """Sends the call to a decision service that speaks the contract in this module's docstring."""
    name = "decision service"

    def __init__(self, url: str, token: Optional[str] = None, timeout_seconds: float = 8.0):
        self.url, self.token, self.timeout = url, token, timeout_seconds

    async def assess(self, payload: Dict[str, Any], user_id: Optional[str]) -> Optional[Verdict]:
        import httpx  # noqa: PLC0415
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False) as client:
            resp = await client.post(self.url, json=payload, headers=headers)
        if resp.status_code != 200:
            raise RuntimeError(f"the decision service answered HTTP {resp.status_code}")
        try:
            data = resp.json()
        except ValueError:
            return None
        return parse_answer(data, self.name)


def build_analyzer(config: Optional[Dict[str, Any]], user_id: Optional[str]) -> Optional[Any]:
    """The analyzer a (validated) setting names, or None."""
    if not config:
        return None
    timeout = float(config.get("timeout_seconds", 8))
    if config.get("kind") == "model":
        return ModelAnalyzer(config["provider"], config["model"], timeout)
    if config.get("kind") == "endpoint":
        token = None
        try:
            from providers.credentials import read_secret  # noqa: PLC0415
            token = read_secret(token_secret_name(user_id))
        except Exception:  # noqa: BLE001 -- no token is a valid setup (a local service)
            token = None
        return EndpointAnalyzer(config["url"], token, timeout)
    return None


def token_secret_name(user_id: Optional[str]) -> str:
    return f"decision_endpoint_token:{user_id}"


# ---------------------------------------------------------------------------------------------------------------------
# asking, and combining
# ---------------------------------------------------------------------------------------------------------------------

def wants_opinion(config: Optional[Dict[str, Any]], floor: Assessment, threshold: int) -> bool:
    """Is it worth asking? Not when EVA will ask the user anyway, and by default only for calls the rules found at least medium."""
    if not config or floor.risk >= threshold:
        return False
    return config.get("scope") == "all" or floor.risk >= MEDIUM


async def consult(config: Optional[Dict[str, Any]], ctx: RiskContext, floor: Assessment, user_id: Optional[str],
                  task: Optional[str] = None) -> Optional[Verdict]:
    """Ask the configured analyzer. Never raises: any failure means no opinion (the floor stands)."""
    analyzer = build_analyzer(config, user_id)
    if analyzer is None:
        return None
    stats["asked"] += 1
    payload = build_payload(ctx, floor, task, bool((config or {}).get("share_task")))
    try:
        verdict = await analyzer.assess(payload, user_id)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        stats["failed"] += 1
        logger.warning("Decision analyzer failed; the rule-based assessment stands: %s: %s", type(exc).__name__, str(exc)[:160],
                       extra={"user_id": user_id, "tool_name": ctx.tool_name})
        return None
    if verdict is None:
        stats["failed"] += 1
        logger.warning("Decision analyzer gave an answer that is not the contract; ignored", extra={"user_id": user_id, "tool_name": ctx.tool_name})
        return None
    stats["answered"] += 1
    return verdict


def combine(floor: Assessment, verdict: Optional[Verdict]) -> Assessment:
    """The floor, raised (never lowered) by the analyzer's verdict."""
    if verdict is None or verdict.risk <= floor.risk:
        return floor
    stats["raised"] += 1
    out = Assessment(verdict.risk, list(floor.reasons), verdict.source, floor.opaque, floor.raised_by_taint)
    for r in (verdict.reasons or [f"The {verdict.source} judged this call {NAMES[verdict.risk]} risk."]):
        out.reasons.append(f"{verdict.source}: {r}")
    out.reasons = out.reasons[:6]
    return out
