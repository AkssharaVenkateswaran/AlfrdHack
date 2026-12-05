"""Extract structured claims from a stored message."""

from __future__ import annotations

import db


def extract_claims(message_id: str) -> list[dict]:
    """Extract claims from message ``message_id`` and store them in ``db.claims``.

    Each claim dict has ``message_id, item_id, type, value, exact_quote, verified``.
    ``exact_quote`` must be a verbatim substring of the message's ``raw_text``.
    Returns the stored claims (with ``id``).

    Stub: returns [] until an extractor (e.g. OpenAI via OPENAI_API_KEY) is wired in.
    """
    message = db.get_message(message_id)
    if message is None:
        raise KeyError(f"unknown message: {message_id}")
    return []
