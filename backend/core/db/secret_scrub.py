# core/db/secret_scrub.py
"""
S-13: mask EVA-managed credentials in every database write.

A SQLAlchemy ``before_flush`` hook on the Session class (the async session wraps one), so it covers every table
and every writer, including ones added later: before a new or changed row is written, each string, and each string
inside a JSON value, that contains a credential EVA has read from its credential store (core/security/known_secrets.py)
has that credential replaced by ``***REDACTED:<name>***``.

Only attributes that are already loaded are looked at (an expired attribute would need a database read inside the
flush, which an async session cannot do), and an attribute is written back only when something was masked, so rows
without a credential are untouched. With nothing registered the hook returns at once.
"""

from __future__ import annotations

import logging

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from core.security import known_secrets

logger = logging.getLogger(__name__)
_installed = False


def _scrub_instance(obj) -> None:
    state = inspect(obj)
    for attr in state.mapper.column_attrs:
        key = attr.key
        if key not in state.dict:
            continue                                   # not loaded: leave it, never trigger a read in a flush
        value = state.dict[key]
        if isinstance(value, (str, dict, list)):
            masked = known_secrets.mask_obj(value)
            if masked is not value:
                setattr(obj, key, masked)


def _before_flush(session, flush_context, instances) -> None:
    if not known_secrets.has_secrets():
        return
    for obj in list(session.new) + list(session.dirty):
        try:
            _scrub_instance(obj)
        except Exception:                              # a masking problem must never block a write, but it must be seen
            logger.warning("secret scrub: could not check a row before writing it", exc_info=True)


def install() -> None:
    """Attach the hook once per process."""
    global _installed
    if _installed:
        return
    event.listen(Session, "before_flush", _before_flush)
    _installed = True
