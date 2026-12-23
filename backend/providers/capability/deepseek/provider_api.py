# providers/capability/deepseek/provider_api.py
#
# Live provider functions for DeepSeek, https://api.deepseek.com (TR-05).
#
# DeepSeek's API is OpenAI-compatible and has no official Python SDK, so this module (like the handler,
# providers/handlers/deepseek_handler.py) uses plain httpx.
#
# Authentication:
#   Authorization: Bearer <DEEPSEEK_API_KEY>
#
# Key resolution (all functions that accept api_key):
#   1. Explicit api_key param  -- passed from the user session
#   2. Key in the OS credential store (providers.credentials; never os.environ)
#   3. Raises ProviderKeyError
#
# The response shapes parsed here come from DeepSeek's documentation; they have not been confirmed against the live
# API yet (no key was available when this was written) and are parsed tolerantly.

from __future__ import annotations

from typing import Any, Dict, List, Optional

import httpx

from providers import credentials as _credentials
from providers.capability.base import (
    LiveModel,
    ProviderAPIError,
    ProviderKeyError,
    ProviderStatus,
    RateLimitInfo,
)

PROVIDER = "deepseek"
ENV_KEY = "DEEPSEEK_API_KEY"
BASE_URL = "https://api.deepseek.com"
_TIMEOUT = httpx.Timeout(20.0, connect=10.0)
_TRANSPORT: Optional[httpx.AsyncBaseTransport] = None   # tests inject an httpx.MockTransport; production leaves it None


def is_available(api_key: Optional[str] = None) -> bool:
    """True if a DeepSeek API key is present (explicit or stored)."""
    return _credentials.is_configured(PROVIDER, api_key)


def _resolve_key(api_key: Optional[str] = None) -> str:
    key = _credentials.resolve_api_key(PROVIDER, api_key)
    if not key:
        raise ProviderKeyError(
            "DeepSeek API key not configured. "
            f"Add it under Profile -> API Keys (POST /secrets/{PROVIDER}). "
            "Keys can be created at https://platform.deepseek.com"
        )
    return key


async def _get(path: str, key: str) -> Dict[str, Any]:
    """GET {BASE_URL}{path}; returns the parsed JSON body. Never puts the key in an error message."""
    async with httpx.AsyncClient(timeout=_TIMEOUT, transport=_TRANSPORT) as client:
        resp = await client.get(BASE_URL + path, headers={"Authorization": f"Bearer {key}"})
    if resp.status_code >= 400:
        err = ProviderAPIError(f"DeepSeek GET {path} -> HTTP {resp.status_code}: {resp.text[:200].replace(key, '<redacted>')}")
        err.status_code = resp.status_code
        retry = resp.headers.get("retry-after", "")
        err.retry_after = int(retry) if retry.isdigit() else None
        raise err
    try:
        body = resp.json()
    except ValueError as exc:
        raise ProviderAPIError(f"DeepSeek GET {path} returned a non-JSON body") from exc
    return body if isinstance(body, dict) else {}


async def list_models(api_key: Optional[str] = None) -> List[LiveModel]:
    """The models this key can use (GET /models), sorted by id."""
    key = _resolve_key(api_key)
    try:
        body = await _get("/models", key)
    except (ProviderKeyError, ProviderAPIError):
        raise
    except Exception as exc:
        raise ProviderAPIError(f"DeepSeek list_models failed: {type(exc).__name__}") from exc
    items = [m for m in (body.get("data") or []) if isinstance(m, dict) and m.get("id")]
    return [LiveModel(model_id=m["id"], display_name=m.get("name") or m["id"], context_window=_as_int(m.get("context_window")),
                      owned_by=m.get("owned_by") or "deepseek", active=True,
                      created_at=str(m["created"]) if m.get("created") else None)
            for m in sorted(items, key=lambda m: m["id"])]


async def get_model_info(model_id: str, api_key: Optional[str] = None) -> Optional[LiveModel]:
    """One model record, or None when this key cannot use it."""
    for m in await list_models(api_key):
        if m.model_id == model_id:
            return m
    return None


async def validate_api_key(api_key: Optional[str] = None) -> bool:
    """True if the key is accepted (a lightweight GET /models)."""
    try:
        await list_models(api_key)
        return True
    except Exception:
        return False


def _as_int(value: Any) -> Optional[int]:
    """GET /models gives `context_window` (input plus output tokens) as an integer; anything else is unknown."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if value > 0 else None


def _as_float(value: Any) -> Optional[float]:
    """DeepSeek reports money as strings ("110.00"); accept numbers too."""
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


async def get_balance(api_key: Optional[str] = None) -> Dict[str, Any]:
    """
    The account balance (GET /user/balance).

    Returns {"is_available": bool | None, "balances": [{"currency", "total", "granted", "topped_up"}, ...]}; a figure
    DeepSeek did not report is None. ``is_available`` False means the balance is too low to call the API.
    """
    key = _resolve_key(api_key)
    try:
        body = await _get("/user/balance", key)
    except (ProviderKeyError, ProviderAPIError):
        raise
    except Exception as exc:
        raise ProviderAPIError(f"DeepSeek get_balance failed: {type(exc).__name__}") from exc
    infos = [i for i in (body.get("balance_infos") or []) if isinstance(i, dict)]
    return {
        "is_available": body.get("is_available") if isinstance(body.get("is_available"), bool) else None,
        "balances": [{"currency": i.get("currency"), "total": _as_float(i.get("total_balance")),
                      "granted": _as_float(i.get("granted_balance")), "topped_up": _as_float(i.get("topped_up_balance"))}
                     for i in infos],
    }


async def get_rate_limits(api_key: Optional[str] = None, model: Optional[str] = None) -> RateLimitInfo:
    """DeepSeek does not document per-account limits in response headers: nothing to report."""
    return RateLimitInfo()


async def get_status(api_key: Optional[str] = None) -> ProviderStatus:
    """Key presence, validity and live model count. Never raises; errors are captured in ProviderStatus.error."""
    if not is_available(api_key):
        return ProviderStatus(provider=PROVIDER, api_key_configured=False)
    try:
        models = await list_models(api_key)
        return ProviderStatus(provider=PROVIDER, api_key_configured=True, key_valid=True, live_model_count=len(models))
    except Exception as exc:
        return ProviderStatus(provider=PROVIDER, api_key_configured=True, key_valid=False, error=str(exc))
