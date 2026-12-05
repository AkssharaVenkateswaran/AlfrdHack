"""Turn verified claims from a client reply into item status changes."""

from __future__ import annotations

import db


def process_reply(message_id: str) -> list[dict]:
    """Apply rules to the claims extracted from ``message_id``.

    Returns the status changes made, each as returned by ``db.update_status``:
    ``{"item_id", "old_status", "new_status", "actor", "time"}``. Every change must go
    through ``db.update_status`` so the events table stays complete.

    Stub: no rules yet. Intended rules include clearing an item when a verified claim
    explains it, marking it ``conflicting`` when claims disagree, and ``held`` when the
    answer needs Fiona.
    """
    _ = db.list_claims(message_id)
    return []
