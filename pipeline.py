"""Run Larkhall gap analysis and draft the owner chaser."""

from __future__ import annotations

import db
from drafter import draft_chaser as draft_chaser
from guesser import CONFIDENCE, bank_evidence, guess_items
from loader import CLIENT_DIR, WORKED_DIR, load_bank_lines
from matcher import match_bank_lines, match_card_receipts, supporting_documents
from ranker import rank_items


def run_gap_analysis(limit: int = 5) -> list[dict]:
    """Persist all unexplained rows; return up to five ranked open db.items rows.

    Each row includes the signed Decimal amount, original bank file and row,
    a guess, Decimal confidence, and its evidence in evidence_json.
    """
    bank = load_bank_lines(CLIENT_DIR)
    docs = supporting_documents(CLIENT_DIR)
    matches, open_lines = match_bank_lines(bank, docs)
    receipt_matches, receipt_gaps = match_card_receipts(docs, {line["date"][:7] for line in bank})
    db.init_db()
    existing = {item["id"]: item for item in db.list_items()}
    reviewed = {item_id for item_id, item in existing.items() if item["status"] != "open"}
    for item_id, match in {**matches, **receipt_matches}.items():
        if item_id not in existing or item_id in reviewed:
            continue
        if match["kind"] == "fx-difference":
            status = "held"
            reason = "Invoice matched within FX tolerance; review the exchange difference internally"
        else:
            status = "cleared"
            reason = "Matched to a card receipt" if item_id in receipt_matches else "Matched to supporting evidence"
        db.update_status(item_id, status, "gap-analysis", reason)
        previous = existing[item_id]
        db.upsert_item({**previous, "status": status, "rank": None, "reason": reason,
                        "evidence_json": [*previous["evidence"][:1], *match["evidence"]]})
    unresolved = [line for line in bank if line["id"] in open_lines and line["id"] not in reviewed]
    unresolved.extend(line for line in receipt_gaps if line["id"] not in reviewed)
    guesses = guess_items(unresolved, [*load_bank_lines(WORKED_DIR), *bank], docs)
    items = []
    priorities = {}
    for line in unresolved:
        item_id = line["id"]
        answer = guesses[line["id"]]
        direction = "received" if line["amount"] > 0 else "paid"
        evidence = answer["sources"]
        statement = line.get("statement_evidence")
        original = statement or bank_evidence(line)
        question = f"£{abs(line['amount']):,.2f} {direction} on {line['date']} ({line['description']}): what was this for?"
        if statement:
            priorities[item_id] = 1
            reason = "Missing receipt for card statement charge"
            question = f"Could you send the receipt for £{abs(line['amount']):,.2f} on {line['date']} ({line['description']})?"
            if answer["guess"] == "unknown":
                answer = {"guess": "a business card purchase", "confidence": "low"}
                evidence = [statement]
        else:
            reason = open_lines[item_id]
            if line["type"] in {"CPT", "DEB"} and line["amount"] < 0:
                priorities[item_id] = 0
        items.append({
            "id": item_id, "bank_row": line["bank_row"], "source_file": line["source_file"],
            "amount": line["amount"], "payee": line["description"], "date": line["date"],
            "question": question,
            "guess": answer["guess"],
            "guess_source": "; ".join(f"{src['file']}:{src['row']}" for src in evidence) or None,
            "confidence": CONFIDENCE[answer["confidence"]], "status": "open",
            "reason": reason,
            "evidence_json": [original, *(e for e in evidence if e != original)],
        })
    top = rank_items(items, limit, priorities)
    db.bulk_upsert_items(items)
    return top
