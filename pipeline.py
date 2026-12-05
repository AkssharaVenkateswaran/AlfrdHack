"""Run Larkhall gap analysis and draft the owner chaser."""

from __future__ import annotations

import db
from drafter import draft_chaser as draft_chaser
from guesser import CONFIDENCE, bank_evidence, guess_items
from loader import CLIENT_DIR, WORKED_DIR, load_bank_lines
from matcher import match_bank_lines, supporting_documents
from ranker import rank_items


def run_gap_analysis(limit: int = 5) -> list[dict]:
    """Persist all unexplained rows; return up to five ranked open db.items rows.

    Each row includes the signed Decimal amount, original bank file and row,
    a guess, Decimal confidence, and its evidence in evidence_json.
    """
    bank = load_bank_lines(CLIENT_DIR)
    docs = supporting_documents(CLIENT_DIR)
    _, open_lines = match_bank_lines(bank, docs)
    db.init_db()
    reviewed = {item["id"] for item in db.list_items() if item["status"] != "open"}
    unresolved = [line for line in bank if line["id"] in open_lines and line["id"] not in reviewed]
    guesses = guess_items(unresolved, [*load_bank_lines(WORKED_DIR), *bank], docs)
    items = []
    for line in unresolved:
        answer = guesses[line["id"]]
        direction = "received" if line["amount"] > 0 else "paid"
        evidence = answer["sources"]
        items.append({
            "id": line["id"], "bank_row": line["bank_row"], "source_file": line["source_file"],
            "amount": line["amount"], "payee": line["description"], "date": line["date"],
            "question": f"£{abs(line['amount']):,.2f} {direction} on {line['date']} ({line['description']}): what was this for?",
            "guess": answer["guess"],
            "guess_source": "; ".join(f"{src['file']}:{src['row']}" for src in evidence) or None,
            "confidence": CONFIDENCE[answer["confidence"]], "status": "open",
            "reason": open_lines[line["id"]], "evidence_json": [bank_evidence(line), *evidence],
        })
    top = rank_items(items, limit)
    db.bulk_upsert_items(items)
    return top
