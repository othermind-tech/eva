# core/memory/selection.py
"""
Which agent-memory entries to show, and how to rank search results. Pure functions, no database.

Two uses:

* **Injection** (core/memory/long_term.py): a scope can hold far more entries than fit in the prompt (600 tokens). The old rule
  was "the newest 20, cut at the budget", which let twenty fresh notes push out a decision made three weeks ago. Now the
  entries are ordered by how much they matter, whole entries are kept until the budget is full, and the prompt says how many
  were left out and how to look them up with ``memory_recall``:

      1. entries that match the user's current message (at most MAX_RELEVANT, best match first)
      2. then by type: state, decision, error, success, artifact, note, anything else
      3. newest first within each of those

* **Search** (memory_recall): a query used to have to appear as one exact phrase ("database choice" never found "use Postgres
  for the database"). Now every word counts: an entry matches if it holds any word of the query, entries that hold the whole
  phrase come first, then entries by how many words they hold, then newest first.

Words are lower-cased runs of letters, digits and underscores, at least two long, without a short list of common English
words. A query made only of such words is searched as the plain phrase, as before.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Iterable, List, Sequence

# Most important first. An unknown type goes after all of these.
TYPE_PRIORITY = ("state", "decision", "error", "success", "artifact", "note")
MAX_RELEVANT = 5            # entries that match the current message are taken first, at most this many
MAX_ENTRY_CHARS = 400       # one long entry must not use the whole budget
CANDIDATE_CAP = 200         # how many rows a search ranks (the newest that contain any word)

_STOPWORDS = frozenset(
    "the and for with that this from are was were you your how what when where which who why can could would should about have has "
    "had not but use using used into than then them they their there here been being will just also any all out our its it's".split()
)
_WORD = re.compile(r"\w{2,}", re.UNICODE)


def query_words(text: str) -> List[str]:
    """The words of ``text`` that can tell entries apart: unique, in order, common words removed."""
    seen: List[str] = []
    for word in _WORD.findall((text or "").lower()):
        if word not in _STOPWORDS and word not in seen:
            seen.append(word)
    return seen


def like_escape(word: str) -> str:
    """``word`` safe inside a LIKE pattern written with ``escape="\\"`` (``%``, ``_`` and the escape itself are literal)."""
    return word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# ---------------------------------------------------------------------------------------------------------- search

def rank_matches(rows: Sequence[Any], query: str, text_of: Callable[[Any], str], limit: int) -> List[Any]:
    """
    Order ``rows`` (newest first) best match first and keep ``limit``; a row that holds no word of the query is dropped.
    The sort is stable, so equal matches stay newest first.
    """
    words = query_words(query)
    phrase = " ".join((query or "").lower().split())

    def score(row: Any) -> int:
        text = (text_of(row) or "").lower()
        points = sum(1 for word in words if word in text)
        if phrase and phrase in text:
            points += len(words) + 1                 # the whole phrase beats any number of separate words
        return points

    scored = [(score(row), row) for row in rows]
    kept = [pair for pair in scored if pair[0] > 0]                 # a result must hold a word (or the phrase) of the query
    return [row for _, row in sorted(kept, key=lambda pair: -pair[0])][: max(0, limit)]


# ------------------------------------------------------------------------------------------------------- injection

def _priority(entry_type: str) -> int:
    try:
        return TYPE_PRIORITY.index(entry_type)
    except ValueError:
        return len(TYPE_PRIORITY)


def clip(text: str, max_chars: int = MAX_ENTRY_CHARS) -> str:
    """One entry's text for the prompt: trimmed, and cut with an ellipsis if it is longer than ``max_chars``."""
    text = (text or "").strip()
    return text if len(text) <= max_chars else text[: max_chars - 1].rstrip() + "…"


def order_for_injection(entries: Iterable[Any], query: str, max_relevant: int = MAX_RELEVANT) -> List[Any]:
    """
    ``entries`` (newest first, as the database returns them) in the order they should be shown while they fit: the entries that
    match the current message first (best match first, at most ``max_relevant``), then everything else by type importance, then
    newest first. Each entry is listed once.
    """
    entries = list(entries)
    words = query_words(query)

    def hits(entry: Any) -> int:
        text = (getattr(entry, "content", "") or "").lower()
        return sum(1 for word in words if word in text)

    relevant: List[Any] = []
    if words:
        matching = [e for e in entries if hits(e) > 0]
        relevant = sorted(matching, key=lambda e: (-hits(e), _priority(getattr(e, "entry_type", ""))))[:max_relevant]
    taken = {id(e) for e in relevant}
    rest = sorted((e for e in entries if id(e) not in taken), key=lambda e: _priority(getattr(e, "entry_type", "")))
    return relevant + rest


def group_for_display(ordered: Sequence[Any]) -> List[tuple]:
    """``ordered`` (as ``order_for_injection`` returned it, possibly cut short) as ``[(entry_type, [entries]), ...]``,
    the types in importance order and the entries of a type in the order they were listed."""
    by_type: dict = {}
    for entry in ordered:
        by_type.setdefault(getattr(entry, "entry_type", ""), []).append(entry)
    return sorted(by_type.items(), key=lambda item: _priority(item[0]))
