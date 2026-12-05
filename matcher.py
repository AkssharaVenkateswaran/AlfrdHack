"""Deterministic, exact-amount bank reconciliation."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

from rapidfuzz import fuzz

from loader import CLIENT_DIR, DATA_DIR, WORKED_DIR, csv_rows, day, document, load_bank_lines, load_documents, load_stripe, load_till, money, source

REFERENCE = re.compile(r"\b[A-Z]{2,5}-(?:[A-Z0-9]+-)*\d+\b")
NAME_SCORE = 83
FX_SPREAD_LIMIT = Decimal("0.05")


def references(text):
    return set(REFERENCE.findall(text.upper()))


def clean_payee(text):
    text = REFERENCE.sub("", text.upper())
    text = re.sub(r"^CARD \d+\s+", "", text)
    text = re.sub(r"\b(?:LIMITED|LTD|PLC|SALARY|REMITTANCE|LESS \d+\.\d+ FEE)\b", "", text)
    return " ".join(re.findall(r"[A-Z0-9]+", text))


def name_score(left, right):
    return fuzz.ratio(clean_payee(left), clean_payee(right))


def stripe_payouts(records):
    groups = defaultdict(list)
    for row in records:
        if row["payout_id"]:
            groups[row["payout_id"]].append(row)
    for payout, rows in groups.items():
        dates = {r["date"] for r in rows}
        if len(dates) != 1 or {r["currency"] for r in rows} != {"GBP"}:
            continue
        if len({r["id"] for r in rows}) != len(rows):
            continue
        if any(r["gross"] - r["fee"] != r["net"] for r in rows):
            continue
        amount = sum((r["gross"] - r["fee"] for r in rows), Decimal("0"))
        yield document("stripe", "Stripe Payments UK Ltd", dates, amount,
                       [r["evidence"] for r in rows], payout)


def till_settlements(records):
    holiday_path = DATA_DIR / "reference" / "bank-holidays.json"
    holidays = {day(entry["date"]) for entry in json.loads(holiday_path.read_text())["england-and-wales"]["events"]}
    groups = defaultdict(list)
    for row in records:
        if row["is_card"] and row["date"].weekday() == 5:
            groups[row["date"]].append(row)
    for saturday, rows in groups.items():
        settlement = saturday + timedelta(days=1)
        while settlement.weekday() >= 5 or settlement in holidays:
            settlement += timedelta(days=1)
        card_total = sum((r["amount"] for r in rows), Decimal("0"))
        net = (card_total * Decimal("0.9825")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        yield document("till", "TillPoint Settlement", [settlement], net, [r["evidence"] for r in rows])


def supporting_documents(client_dir=CLIENT_DIR):
    dirs = [client_dir, WORKED_DIR] if client_dir.resolve() == CLIENT_DIR else [client_dir]
    docs = [doc for path in dirs for doc in load_documents(path)]
    docs.extend(stripe_payouts(load_stripe(client_dir)))
    docs.extend(till_settlements(row for path in dirs for row in load_till(path)))
    return docs


def _document_key(doc):
    if doc["ref"]:
        return "reference", doc["ref"], doc["amount"]
    if doc["kind"] in {"card-payment", "insurance"}:
        return doc["kind"], doc["amount"], doc["dates"]
    first = doc["evidence"][0]
    return first["file"], first.get("page"), first.get("sheet"), first["row"]


def _fx_match(line, doc, rate_record):
    if (doc["ref"] not in references(line["description"])
            or name_score(line["description"], doc["payee"]) < NAME_SCORE
            or doc["amount"] * line["amount"] <= 0):
        return None
    gap = min(abs((day(line["date"]) - d).days) for d in doc["dates"])
    if gap > 7 or rate_record is None:
        return None
    rate, rate_source = rate_record
    expected = abs(doc["amount"]) / rate
    fee = re.search(r"\bLESS (\d+\.\d{2}) FEE\b", line["description"].upper())
    gross = abs(line["amount"]) + (money(fee[1]) if fee and line["amount"] > 0 else Decimal("0"))
    if abs(gross - expected) > expected * FX_SPREAD_LIMIT:
        return None
    return {**doc, "kind": "fx-difference", "evidence": [*doc["evidence"], rate_source]}


def match_bank_lines(lines, documents):
    """Return {bank id: document}, {bank id: reason} without assigning evidence twice."""
    amounts = defaultdict(list)
    usd = defaultdict(list)
    for doc in documents:
        if doc["currency"] == "GBP" and doc["kind"] not in {"card-spend", "credit-card-receipt"}:
            amounts[doc["amount"]].append(doc)
        elif doc["currency"] == "USD" and doc["ref"] and doc["kind"] in {"bills", "sales-invoices"}:
            usd[doc["ref"]].append(doc)
    rates = {}
    if usd:
        path = DATA_DIR / "reference" / "exchange_rates" / "exchange_rates_summary.csv"
        rates = {r["month"]: (money(r["USD_per_GBP"]), source(path, n, f"{r['month']} USD/GBP {r['USD_per_GBP']}"))
                 for n, r in csv_rows(path) if r["USD_per_GBP"]}
    proposals, open_lines = {}, {}
    for line in lines:
        bank_day, payee = day(line["date"]), line["description"]
        refs = references(payee)
        candidates = {}
        for doc in amounts[line["amount"]]:
            ref = doc["ref"]
            same_ref = ref in refs
            if refs and ref and not same_ref:
                continue
            distance = min(abs((bank_day - d).days) for d in doc["dates"])
            score = name_score(payee, doc["payee"])
            if distance > 7 or score < NAME_SCORE:
                continue
            quality = (same_ref, distance == 0, score, -distance)
            key = _document_key(doc)
            existing = candidates.get(key)
            if existing is None or quality > existing[0]:
                candidates[key] = quality, doc
        if not candidates:
            for ref in refs:
                for doc in usd[ref]:
                    period = min(doc["dates"]).isoformat()[:7]
                    if match := _fx_match(line, doc, rates.get(period)):
                        candidates[_document_key(doc)] = (True, False, 0, 0), match
        if not candidates:
            open_lines[line["id"]] = "No supporting document with exact GBP amount, similar payee and date within 7 days"
            continue
        best = max(c[0] for c in candidates.values())
        picks = [(key, doc) for key, (quality, doc) in candidates.items() if quality == best]
        if len(picks) != 1:
            open_lines[line["id"]] = "Multiple supporting documents are equally plausible"
            continue
        key, doc = picks[0]
        proposals[line["id"]] = key, doc, best
    best_use = {}
    for key, _, quality in proposals.values():
        if key not in best_use or quality > best_use[key]:
            best_use[key] = quality
    uses = Counter(key for key, _, quality in proposals.values() if quality == best_use[key])
    matches = {}
    for bank_id, (key, doc, quality) in proposals.items():
        if uses[key] == 1 and quality == best_use[key]:
            matches[bank_id] = doc
        else:
            open_lines[bank_id] = "The same supporting document fits more than one bank row"
    return matches, open_lines


def reconcile(client_dir=CLIENT_DIR):
    bank = load_bank_lines(client_dir)
    return match_bank_lines(bank, supporting_documents(client_dir))


def owner_query_items(bank, documents, queries):
    """Locate the accountant's existing queries in original bank/statement records."""
    confirmed, receipt_gaps = {}, []
    receipts = [doc for doc in documents if doc["kind"] == "credit-card-receipt"]
    for when, payee, amount, kind, query_source in queries:
        if kind == "purpose":
            candidates = [line for line in bank if day(line["date"]) == when and abs(line["amount"]) == amount
                          and clean_payee(payee) in clean_payee(line["description"])]
            if len(candidates) == 1:
                confirmed[candidates[0]["id"]] = query_source
            continue
        candidates = [doc for doc in documents if doc["kind"] == "card-spend" and when in doc["dates"]
                      and doc["amount"] == -amount and name_score(doc["payee"], payee) >= NAME_SCORE]
        if len(candidates) != 1 or any(doc["amount"] == -amount and when in doc["dates"]
                                      and name_score(doc["payee"], payee) >= NAME_SCORE for doc in receipts):
            continue
        charge = candidates[0]
        ref = charge["evidence"][0]
        statement = ref["file"].rsplit("/", 1)[-1].removesuffix(".pdf")
        receipt_gaps.append({
            "id": f"lar-card-{statement}-{ref['page']}-{ref['row']}",
            "date": when.isoformat(), "amount": charge["amount"], "description": charge["payee"],
            "source_file": ref["file"], "bank_row": None, "statement_evidence": ref,
            "query_evidence": query_source,
        })
    return confirmed, receipt_gaps
