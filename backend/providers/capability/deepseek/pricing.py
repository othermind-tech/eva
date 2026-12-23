# providers/capability/deepseek/pricing.py
#
# What a DeepSeek call costs (TR-11a).
#
# DeepSeek's API returns token counts, split into prompt-cache hits and misses, but no cost, and its prices depend on the
# time of day: the off-peak price is half the peak price, and peak is 01:00-04:00 and 06:00-10:00 UTC from Monday to Friday
# (Chinese public holidays are off-peak all day). LiteLLM's table holds one key per schedule and differs between versions,
# so DeepSeek models are priced here from DeepSeek's own published rates (config/settings.py: DEEPSEEK_PRICES_PER_M and the
# schedule constants). A model that is not in the table returns None and the caller falls back to LiteLLM.
#
# The time used is the one the caller gives (the run's end, in practice "now"); a run that crosses a boundary is priced at
# the rate in force when it ended.

from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional, Tuple

from config import settings


def _peak_windows() -> List[Tuple[float, float]]:
    """DEEPSEEK_PEAK_HOURS_UTC ("1-4,6-10") as [(1.0, 4.0), (6.0, 10.0)]; anything unreadable is skipped."""
    windows: List[Tuple[float, float]] = []
    for part in str(settings.DEEPSEEK_PEAK_HOURS_UTC).split(","):
        start, _, end = part.strip().partition("-")
        try:
            windows.append((float(start), float(end)))
        except ValueError:
            continue
    return windows


def _offpeak_dates() -> set:
    return {d.strip() for d in str(settings.DEEPSEEK_OFFPEAK_DATES).split(",") if d.strip()}


def is_peak(at: Optional[datetime.datetime] = None) -> bool:
    """Is ``at`` (UTC; a naive time is taken as UTC; default now) inside DeepSeek's peak hours?"""
    at = at or datetime.datetime.now(datetime.timezone.utc)
    at = at.replace(tzinfo=datetime.timezone.utc) if at.tzinfo is None else at.astimezone(datetime.timezone.utc)
    if at.weekday() >= 5:                                   # Saturday, Sunday: off-peak all day
        return False
    if at.date().isoformat() in _offpeak_dates():           # a Chinese public holiday on a weekday
        return False
    hour = at.hour + at.minute / 60.0
    return any(start <= hour < end for start, end in _peak_windows())


def _rates(model: str) -> Optional[Dict[str, Any]]:
    """The off-peak rates (USD per 1M tokens) of a model, or None when it is not in the table."""
    name = str(model or "").strip().lower()
    name = name.split("/")[-1]                              # "deepseek/deepseek-flash" -> "deepseek-flash"
    rates = settings.DEEPSEEK_PRICES_PER_M.get(name)
    if not isinstance(rates, dict) or not all(isinstance(rates.get(k), (int, float)) for k in ("cache_hit", "cache_miss", "output")):
        return None
    return rates


def price_call(model: str, prompt_tokens: int, completion_tokens: int, cached_tokens: int = 0,
               at: Optional[datetime.datetime] = None) -> Optional[float]:
    """
    USD cost of one call, or None when the model is not in the table.

    ``prompt_tokens`` is the whole input (cache hits included), ``cached_tokens`` the part that hit DeepSeek's cache
    (``prompt_cache_hit_tokens``); the rest is billed as a miss. ``completion_tokens`` includes the reasoning tokens.
    """
    rates = _rates(model)
    if rates is None:
        return None
    prompt = max(int(prompt_tokens or 0), 0)
    hit = min(max(int(cached_tokens or 0), 0), prompt)
    miss = prompt - hit
    out = max(int(completion_tokens or 0), 0)
    multiplier = float(settings.DEEPSEEK_PEAK_MULTIPLIER) if is_peak(at) else 1.0
    return (hit * rates["cache_hit"] + miss * rates["cache_miss"] + out * rates["output"]) * multiplier / 1_000_000
