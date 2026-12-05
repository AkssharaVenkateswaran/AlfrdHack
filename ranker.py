"""Rank by amount at stake, discounted for uncertain guesses."""

from decimal import Decimal


def rank_items(items, limit=5, priorities=None):
    priorities = priorities or {}
    ordered = sorted(items, key=lambda item: (
        priorities.get(item["id"], 2),
        -abs(item["amount"]) * (Decimal("0.5") + item["confidence"] / 2),
        -abs(item["amount"]), item["date"], item["id"],
    ))
    for n, item in enumerate(ordered, 1):
        item["rank"] = n if n <= limit else None
    return ordered[:limit]
