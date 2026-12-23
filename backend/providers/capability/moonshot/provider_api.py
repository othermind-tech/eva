# providers/capability/moonshot/provider_api.py
#
# Live provider functions for Moonshot AI (Kimi), https://platform.moonshot.ai
# (TR-06).
#
# Moonshot exposes an OpenAI-compatible REST API at https://api.moonshot.ai/v1
# (the mainland-China platform, api.moonshot.cn, is a separate account system:
# a key only works on the host it was issued for).  EVA's handler talks to it
# with a thin httpx client (providers/handlers/moonshot_handler.py), and so
# does this module -- there is no official Moonshot Python SDK.
#
# Authentication:
#   Authorization: Bearer <MOONSHOT_API_KEY>
#
# Key resolution (all functions that accept api_key):
#   1. Explicit api_key param  -- passed from the user session
#   2. Key in the OS credential store (providers.credentials; never os.environ)
#   3. Raises ProviderKeyError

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

PROVIDER = "moonshot"
ENV_KEY = "MOONSHOT_API_KEY"
BASE_URL = "https://api.moonshot.ai/v1"
_TIMEOUT = httpx.Timeout(20.0, connect=10.0)
_TRANSPORT: Optional[httpx.AsyncBaseTransport] = None   # tests inject an httpx.MockTransport; production leaves it None


# ---------------------------------------------------------------------------
# Key helpers
# ---------------------------------------------------------------------------

def is_available(api_key: Optional[str] = None) -> bool:
    """True if a Moonshot API key is present (explicit or stored)."""
    return _credentials.is_configured(PROVIDER, api_key)


def _resolve_key(api_key: Optional[str] = None) -> str:
    key = _credentials.resolve_api_key(PROVIDER, api_key)
    if not key:
        raise ProviderKeyError(
            "Moonshot (Kimi) API key not configured. "
            f"Add it under Profile -> API Keys (POST /secrets/{PROVIDER}). "
            "Keys can be created at https://platform.moonshot.ai"
        )
    return key


async def _get(path: str, key: str) -> Dict[str, Any]:
    """GET {BASE_URL}{path}; returns the parsed JSON body. Never puts the key in an error message."""
    async with httpx.AsyncClient(timeout=_TIMEOUT, transport=_TRANSPORT) as client:
        resp = await client.get(BASE_URL + path, headers={"Authorization": f"Bearer {key}"})
    if resp.status_code >= 400:
        err = ProviderAPIError(f"Moonshot GET {path} -> HTTP {resp.status_code}: {resp.text[:200].replace(key, '<redacted>')}")
        err.status_code = resp.status_code
        retry = resp.headers.get("retry-after", "")
        err.retry_after = int(retry) if retry.isdigit() else None
        raise err
    try:
        body = resp.json()
    except ValueError as exc:
        raise ProviderAPIError(f"Moonshot GET {path} returned a non-JSON body") from exc
    return body if isinstance(body, dict) else {}


# ---------------------------------------------------------------------------
# Live functions
# ---------------------------------------------------------------------------

def _live_model(item: Dict[str, Any]) -> LiveModel:
    created = item.get("created")
    return LiveModel(
        model_id=item["id"],
        display_name=item["id"],
        # Moonshot reports the window as "context_length" on some models; absent otherwise.
        context_window=item.get("context_length") if isinstance(item.get("context_length"), int) else None,
        owned_by=item.get("owned_by") or "moonshot",
        active=True,
        created_at=str(created) if created else None,
    )


async def list_models(api_key: Optional[str] = None) -> List[LiveModel]:
    """The models this key can use (GET /v1/models), sorted by id."""
    key = _resolve_key(api_key)
    try:
        body = await _get("/models", key)
    except ProviderKeyError:
        raise
    except ProviderAPIError:
        raise
    except Exception as exc:
        raise ProviderAPIError(f"Moonshot list_models failed: {type(exc).__name__}") from exc
    items = [m for m in (body.get("data") or []) if isinstance(m, dict) and m.get("id")]
    return [_live_model(m) for m in sorted(items, key=lambda m: m["id"])]


async def get_model_info(model_id: str, api_key: Optional[str] = None) -> Optional[LiveModel]:
    """One model record, or None when this key cannot use it."""
    for m in await list_models(api_key):
        if m.model_id == model_id:
            return m
    return None


async def validate_api_key(api_key: Optional[str] = None) -> bool:
    """True if the key is accepted (a lightweight GET /v1/models)."""
    try:
        await list_models(api_key)
        return True
    except Exception:
        return False


async def get_balance(api_key: Optional[str] = None) -> Dict[str, Optional[float]]:
    """
    The account balance (GET /v1/users/me/balance), in the account's currency.

    Returns {"available": ..., "voucher": ..., "cash": ...}; a field Moonshot did not report is None.
    Moonshot wraps the figures as {"data": {"available_balance", "voucher_balance", "cash_balance"}, ...}.
    """
    key = _resolve_key(api_key)
    try:
        body = await _get("/users/me/balance", key)
    except (ProviderKeyError, ProviderAPIError):
        raise
    except Exception as exc:
        raise ProviderAPIError(f"Moonshot get_balance failed: {type(exc).__name__}") from exc
    data = body.get("data") if isinstance(body.get("data"), dict) else body

    def num(name: str) -> Optional[float]:
        v = data.get(name)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    return {"available": num("available_balance"), "voucher": num("voucher_balance"), "cash": num("cash_balance")}


async def get_rate_limits(api_key: Optional[str] = None, model: Optional[str] = None) -> RateLimitInfo:
    """Moonshot documents its limits per account tier, not in response headers: nothing to report."""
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
