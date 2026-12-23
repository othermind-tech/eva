# providers/balance.py
#
# Provider account balance (TR-11): one normalised answer for GET /providers/{provider}/balance.
#
# Which providers have a balance API (official documentation, checked 2026-11-13):
#   Kimi (moonshot)   GET /v1/users/me/balance      -> USD, cash + voucher               (live-verified)
#   DeepSeek          GET /user/balance             -> one entry per currency (CNY / USD) (live-verified)
#   Ollama Cloud      GET https://ollama.com/api/balance -> USD credits, or legacy percent windows
#   OpenAI, Anthropic NONE: their documented endpoints report past spend and need an organisation admin credential,
#                     not the remaining credit.
#   Ollama (local)    no billing.
# Every other provider answers "supported: false" with a plain reason: EVA reads no balance for it.
#
# The answer for every provider:
#   provider, supported, reason (why not, when unsupported), available (one number in `currency`, or None when the
#   account holds several currencies or only a percentage), currency, usable (will a call work: True / False / None
#   when unknown), details (provider-specific amounts, never summed across currencies), source ("provider_api" |
#   "none"), as_of (ISO-8601 UTC time the figure was read), stale (True when it is an older figure served because the
#   provider could not be reached).
#
# Rules: the key is never part of an answer, an error or the cache key; answers are cached for CACHE_SECONDS (Ollama
# Cloud allows 10 requests a minute per user); when the provider rate-limits or is down the last good figure is served
# marked stale, and only without one does the caller get an error.  A key the provider rejects is reported as 424, not
# 401: the frontend treats a 401 as an expired EVA session.

from __future__ import annotations

import hashlib
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from providers import credentials
from providers import registry as _registry
from providers.capability.base import ProviderAPIError, ProviderKeyError

CACHE_SECONDS = 60

# Why a provider has no balance, in words a user can read.
_UNSUPPORTED: Dict[str, str] = {
    "openai": ("OpenAI has no balance API. Its documented endpoint (GET /v1/organization/costs) reports past spend and "
               "needs an Admin API key. The remaining credit is shown at platform.openai.com under Settings > Billing."),
    "anthropic": ("Anthropic has no balance API. Its usage and cost reports show spend, not remaining credit, and need "
                  "an organisation admin credential. The remaining credit is shown on the Cost page of the Claude Console."),
    "ollama": "Local Ollama has no billing, so there is no balance.",
}
_GENERIC_UNSUPPORTED = "EVA does not read an account balance for this provider (no balance API has been verified for it)."


class BalanceError(Exception):
    """A failure the endpoint turns into an HTTP error: status, a stable code, a readable message, an optional Retry-After."""

    def __init__(self, status: int, code: str, message: str, retry_after: Optional[int] = None):
        super().__init__(message)
        self.status, self.code, self.message, self.retry_after = status, code, message, retry_after


# (provider, key fingerprint) -> (fetched_at, answer). The fingerprint is a hash: the key itself is never stored here.
_CACHE: Dict[Tuple[str, str], Tuple[float, Dict[str, Any]]] = {}
_now: Callable[[], float] = time.time     # tests replace this


def clear_cache() -> None:
    _CACHE.clear()


def _fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _answer(provider: str, **fields: Any) -> Dict[str, Any]:
    base = {"provider": provider, "supported": True, "reason": None, "available": None, "currency": None,
            "usable": None, "details": None, "source": "provider_api", "as_of": None, "stale": False}
    base.update(fields)
    return base


# ---------------------------------------------------------------------------
# Per-provider readers: call the provider's API, return the provider-specific part of the answer
# ---------------------------------------------------------------------------

async def _read_moonshot(key: str) -> Dict[str, Any]:
    from providers.capability.moonshot.provider_api import get_balance
    raw = await get_balance(api_key=key)
    available = raw.get("available")
    return {"available": available, "currency": "USD",
            "usable": None if available is None else available > 0,       # <= 0: inference fails with exceeded_current_quota_error
            "details": {"voucher_usd": raw.get("voucher"), "cash_usd": raw.get("cash")}}


async def _read_deepseek(key: str) -> Dict[str, Any]:
    from providers.capability.deepseek.provider_api import get_balance
    raw = await get_balance(api_key=key)
    balances = raw.get("balances") or []
    one = balances[0] if len(balances) == 1 else None     # several currencies are never added together
    return {"available": one.get("total") if one else None, "currency": one.get("currency") if one else None,
            "usable": raw.get("is_available"),
            "details": {"is_available": raw.get("is_available"), "balances": balances}}


async def _read_ollama_cloud(key: str) -> Dict[str, Any]:
    from providers.capability.ollama_cloud.provider_api import get_balance
    raw = await get_balance(api_key=key)
    shape = raw.get("shape")
    if shape == "usd":
        parts = [v for v in (raw.get("included_usd"), raw.get("purchased_usd")) if v is not None]
        available = sum(parts) if parts else None
        return {"available": available, "currency": "USD", "usable": None if available is None else available > 0,
                "details": {"plan": "usd", "included_usd": raw.get("included_usd"), "allowance_usd": raw.get("allowance_usd"),
                            "purchased_usd": raw.get("purchased_usd"),
                            "period_from": raw.get("period_from"), "period_until": raw.get("period_until")}}
    if shape == "legacy":
        percents = [w.get("remaining_percent") for w in (raw.get("session"), raw.get("weekly")) if w]
        known = [p for p in percents if p is not None]
        purchased = raw.get("purchased_usd")
        if any(p > 0 for p in known) or (purchased or 0) > 0:
            usable: Optional[bool] = True
        else:
            usable = False if known else None
        return {"available": None, "currency": None, "usable": usable,
                "details": {"plan": "legacy_percent", "session": raw.get("session"), "weekly": raw.get("weekly"),
                            "purchased_usd": purchased}}
    return {"available": None, "currency": None, "usable": None, "details": {"plan": "unknown", "purchased_usd": raw.get("purchased_usd")}}


_READERS: Dict[str, Callable[[str], Awaitable[Dict[str, Any]]]] = {
    "moonshot": _read_moonshot,
    "deepseek": _read_deepseek,
    "ollama_cloud": _read_ollama_cloud,
}


def has_balance_api(provider: str) -> bool:
    return _registry.canonical_name(provider) in _READERS


def unsupported_answer(provider: str) -> Dict[str, Any]:
    p = _registry.canonical_name(provider)
    return _answer(p, supported=False, reason=_UNSUPPORTED.get(p, _GENERIC_UNSUPPORTED), source="none")


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def _as_error(exc: Exception) -> BalanceError:
    """Translate whatever a provider reader raised into the failure the caller sees."""
    if isinstance(exc, ProviderKeyError):
        return BalanceError(424, "EVA_KEY_NOT_CONFIGURED", "No API key is stored for this provider.")
    status = getattr(exc, "status_code", None) if isinstance(exc, ProviderAPIError) else None
    if status in (401, 403):
        return BalanceError(424, "EVA_KEY_REJECTED", "The provider did not accept the stored API key.")
    if status == 429:
        return BalanceError(429, "EVA_BALANCE_RATE_LIMITED", "The provider is rate-limiting balance requests; try again shortly.",
                            retry_after=getattr(exc, "retry_after", None))
    return BalanceError(502, "EVA_BALANCE_UNAVAILABLE", "The provider could not be reached or returned an unexpected answer.")


async def get_balance(provider: str, api_key: Optional[str] = None) -> Dict[str, Any]:
    """
    The normalised balance of `provider`'s account (see the module header). `api_key` is an explicit key for this call;
    otherwise the stored key is used. Raises BalanceError for a missing or rejected key and for a provider failure with
    no earlier figure to fall back on. Providers without a balance API answer supported=False, never an error.
    """
    p = _registry.canonical_name(provider)
    reader = _READERS.get(p)
    if reader is None:
        return unsupported_answer(p)

    key = credentials.resolve_api_key(p, api_key)
    if not key:
        raise _as_error(ProviderKeyError("no key"))

    cache_key = (p, _fingerprint(key))
    now = _now()
    cached = _CACHE.get(cache_key)
    if cached and now - cached[0] < CACHE_SECONDS:
        return dict(cached[1])

    try:
        part = await reader(key)
    except Exception as exc:                        # noqa: BLE001 -- every provider failure maps to a BalanceError or stale data
        error = _as_error(exc)
        if error.code in ("EVA_BALANCE_RATE_LIMITED", "EVA_BALANCE_UNAVAILABLE") and cached:
            return {**cached[1], "stale": True}
        raise error from None                       # the original exception text may carry request details: not chained

    answer = _answer(p, as_of=_iso(now), **part)
    _CACHE[cache_key] = (now, answer)
    return dict(answer)
