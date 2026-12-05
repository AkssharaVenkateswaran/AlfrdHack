from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import db
import drafter
import guesser
import loader
import pipeline
from loader import WORKED_DIR, document, load_bank_lines, load_stripe
from matcher import match_bank_lines, stripe_payouts
from run_engine import worked_report


def test_bank_provenance_and_stripe_refund():
    line = load_bank_lines(WORKED_DIR)[0]
    assert line["bank_row"] == 2
    assert line["source_file"].endswith("/bank/2026-06.csv")
    assert isinstance(line["amount"], Decimal)
    records = load_stripe(WORKED_DIR)
    payout = next(p for p in stripe_payouts(records) if p["ref"] == "po_1TmLk20260703a")
    transactions = [r for r in records if r["payout_id"] == payout["ref"]]
    assert any(r["gross"] == Decimal("-45") and r["category"] == "refund" for r in transactions)
    assert payout["amount"] == Decimal("1838.60")
    assert payout["evidence"] == [r["evidence"] for r in transactions]


def test_exact_amount_date_fuzzy_payee_and_ambiguity():
    line = {"id": "bank-1", "date": "2026-07-03", "description": "VOLT AND CO",
            "amount": Decimal("-402.00")}
    first = document("bills", "Volt and Co Ltd", [date(2026, 7, 10)], Decimal("-402.00"),
                     [{"file": "first.pdf", "row": 7}])
    wrong_amount = {**first, "amount": Decimal("-402.01")}
    too_far = {**first, "dates": (date(2026, 7, 11),)}
    wrong_name = {**first, "payee": "Bluebell Coffee Imports"}
    matches, unresolved = match_bank_lines([line], [first, wrong_amount, too_far, wrong_name])
    assert matches == {"bank-1": first}
    assert not unresolved
    another = {**first, "evidence": [{"file": "another.pdf", "row": 7}]}
    matches, unresolved = match_bank_lines([line], [first, another])
    assert not matches
    assert "Multiple" in unresolved["bank-1"]
    matches, unresolved = match_bank_lines([line, {**line, "id": "bank-2"}], [first])
    assert not matches
    assert set(unresolved) == {"bank-1", "bank-2"}
    matches, unresolved = match_bank_lines([line, {**line, "id": "bank-2", "date": "2026-07-10"}], [first])
    assert matches == {"bank-2": first}
    assert set(unresolved) == {"bank-1"}


def test_photo_receipt_uses_ocr_row_and_preserves_card_type(monkeypatch):
    extracted = "BRIXTON BARISTA SUPPLY\nDate: 11/09/2026\nCard ending 5678\nRef: CD-0057\nTOTAL £94.80\n"
    monkeypatch.setattr(loader.subprocess, "run", lambda *_args, **_kwargs: SimpleNamespace(stdout=extracted))
    path = loader.CLIENT_DIR / "receipts" / "IMG_4505.jpg"
    receipt = loader.photo_document(path, "tesseract")
    assert receipt["amount"] == Decimal("-94.80")
    assert receipt["kind"] == "credit-card-receipt"
    assert receipt["evidence"] == [loader.source(path, 5, "TOTAL £94.80")]


def test_guesser_falls_back_and_rejects_unavailable_sources(monkeypatch):
    line = {"id": "bank-2", "date": "2026-07-03", "description": "Card 1234 Volt and Co", "amount": Decimal("-30")}
    earlier = {**line, "id": "bank-1", "date": "2026-06-10", "source_file": "bank.csv", "bank_row": 2}
    monkeypatch.setattr(guesser, "openai_json", lambda *_: None)
    guesses = guesser.guess_items([line], [earlier], [])
    assert guesses["bank-2"]["confidence"] == "low"
    assert guesses["bank-2"]["sources"] == [guesser.bank_evidence(earlier)]
    monkeypatch.setattr(guesser, "openai_json", lambda *_: {
        "guesses": [{"id": "bank-2", "guess": "office supplies", "confidence": "high", "source_ids": [99]}],
    })
    assert guesser.guess_items([line], [earlier], [])["bank-2"] == {
        "guess": "unknown", "confidence": "low", "sources": [],
    }


def test_pipeline_saves_all_open_items_and_drafts_top_five(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "gap-analysis.db")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    items = pipeline.run_gap_analysis()
    assert [item["rank"] for item in items] == [1, 2, 3, 4, 5]
    saved = db.list_items("open")
    assert len(saved) > len(items)
    assert sum(item["rank"] is not None for item in saved) == 5
    assert any(item["payee"] == "CASH WITHDRAWAL ATM BRIXTON" for item in saved)
    assert any(item["payee"] == "CARD 1234 LONDON DIRECT ONLINE" for item in saved)
    assert all(item["evidence"][0]["file"] == item["source_file"]
               and item["evidence"][0]["row"] == item["bank_row"] for item in saved)
    monkeypatch.setattr(drafter, "openai_json", lambda *_: {"questions": ["missing facts"]})
    chaser = pipeline.draft_chaser(saved)
    assert sum(line[:2].endswith(".") for line in chaser.splitlines()) == 5
    for item in items:
        assert item["payee"] in chaser
        assert f"£{abs(item['amount']):,.2f}" in chaser
        assert item["date"] in chaser


def test_worked_report_compares_tom_queries():
    report = worked_report()
    print(report)
    assert "W1 2026-06" in report and "W1 2026-08" in report
    assert "M FERNANDES: left open" in report
    assert "STRIPE PAYMENTS UK LTD: matched (stripe)" in report
