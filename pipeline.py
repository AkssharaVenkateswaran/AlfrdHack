"""Gap analysis over the open quarter and the chaser message built from it.

Baseline only: flags bank lines with no invoice reference and no known
recurring counterparty, ranked by size. Replace the heuristics with real
evidence matching (Stripe, TillPoint, bills, card statements, receipts).
"""

from __future__ import annotations

import csv
import re
from decimal import Decimal
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "data"
CLIENT_DIR = DATA_DIR / "clients" / "larkhall"

INVOICE_REF = re.compile(r"\b(LCR|BCI|MGC|ACT|PM|NF|BE|VC|SA|SRS|MHS|DL|KK)-[\w-]+\b")
KNOWN_COUNTERPARTIES = (
    "STRIPE PAYMENTS", "TILLPOINT", "CASH DEPOSIT", "STOCKWELL ARCHES", "ALDERWAY",
    "HMRC", "THAMESIDE CARD", "HARBOURSIDE", "PAYLOOM", "INTL PAY FEE", "INTL WIRE FEE",
    "MONTHLY ACCOUNT FEE", "HALFMOON", "SALARY",
)


def load_bank_lines(client_dir: Path = CLIENT_DIR) -> list[dict]:
    """Read every Format A bank CSV in ``client_dir/bank`` with Decimal amounts.

    Each dict has ``id, source_file, bank_row, date (YYYY-MM-DD), type, description, amount``.
    ``bank_row`` counts the CSV header as row 1, matching the starter ID scheme.
    """
    lines: list[dict] = []
    for path in sorted((client_dir / "bank").glob("*.csv")):
        rel = path.relative_to(DATA_DIR.parent).as_posix()
        with path.open(encoding="cp1252", newline="") as f:
            for row_num, row in enumerate(csv.DictReader(f), start=2):
                credit = (row["Credit Amount"] or "").strip()
                debit = (row["Debit Amount"] or "").strip()
                amount = Decimal(credit) if credit else -Decimal(debit or "0")
                dd, mm, yyyy = row["Transaction Date"].split("/")
                lines.append({
                    "id": f"lar-bank-{path.stem.replace('-', '')}-{row_num:04d}",
                    "source_file": rel,
                    "bank_row": row_num,
                    "date": f"{yyyy}-{mm}-{dd}",
                    "type": row["Transaction Type"],
                    "description": row["Transaction Description"].strip(),
                    "amount": amount,
                })
    return lines


def _is_explained(line: dict) -> bool:
    desc = line["description"].upper()
    return bool(INVOICE_REF.search(desc)) or any(k in desc for k in KNOWN_COUNTERPARTIES)


def run_gap_analysis(limit: int = 5) -> list[dict]:
    """Return the top ``limit`` unexplained items, shaped like ``db.items`` rows.

    Keys: id, bank_row, source_file, amount (Decimal), payee, date, question, guess,
    guess_source, confidence (Decimal 0-1), rank, status, reason, evidence_json (list).
    """
    candidates = [l for l in load_bank_lines() if not _is_explained(l)]
    candidates.sort(key=lambda l: abs(l["amount"]), reverse=True)
    items = []
    for rank, line in enumerate(candidates[:limit], start=1):
        direction = "received" if line["amount"] > 0 else "paid"
        items.append({
            "id": line["id"],
            "bank_row": line["bank_row"],
            "source_file": line["source_file"],
            "amount": line["amount"],
            "payee": line["description"],
            "date": line["date"],
            "question": (
                f"£{abs(line['amount']):,.2f} {direction} on {line['date']} "
                f"({line['description']}): what was this for?"
            ),
            "guess": None,
            "guess_source": None,
            "confidence": Decimal("0"),
            "rank": rank,
            "status": "open",
            "reason": "No invoice reference or known counterparty in bank description",
            "evidence_json": [{"file": line["source_file"], "row": line["bank_row"], "text": line["description"]}],
        })
    return items


def draft_chaser(items: list[dict], client_name: str = "Maya") -> str:
    """Write one client message asking about ``items``, numbered in rank order."""
    if not items:
        return f"Hi {client_name}, nothing outstanding from us this quarter. Thanks!"
    lines = [f"Hi {client_name}, it's Keane & Keith. {len(items)} quick things for your VAT return:"]
    for n, item in enumerate(sorted(items, key=lambda i: i.get("rank") or 0), start=1):
        lines.append(f"{n}. {item['question']}")
    lines.append("Reply here or send a voice note, whichever's easier.")
    return "\n".join(lines)
