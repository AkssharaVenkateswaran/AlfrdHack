from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import db
import drafter
import guesser
import loader
import pipeline
from loader import WORKED_DIR, document, load_bank_lines, load_stripe
from matcher import match_bank_lines, match_card_receipts, stripe_payouts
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
    tracker_copy = {**another, "kind": "costs"}
    matches, unresolved = match_bank_lines([line], [first, tracker_copy])
    assert matches == {"bank-1": first}
    assert not unresolved
    matches, unresolved = match_bank_lines([line, {**line, "id": "bank-2"}], [first])
    assert not matches
    assert set(unresolved) == {"bank-1", "bank-2"}
    matches, unresolved = match_bank_lines([line, {**line, "id": "bank-2", "date": "2026-07-10"}], [first])
    assert matches == {"bank-2": first}
    assert set(unresolved) == {"bank-1"}


def test_photo_receipt_uses_ocr_row_and_preserves_card_type(monkeypatch):
    extracted = "BRIXTON BARISTA SUPPLY\npate: 11/09/2026\nCard ending 5678\nRef: CD-0057\nTOTAL £94.80\n"
    monkeypatch.setattr(loader.subprocess, "run", lambda *_args, **_kwargs: SimpleNamespace(stdout=extracted))
    path = loader.CLIENT_DIR / "receipts" / "IMG_4505.jpg"
    receipt = loader.photo_document(path, "tesseract")
    assert receipt["amount"] == Decimal("-94.80")
    assert receipt["kind"] == "credit-card-receipt"
    assert receipt["evidence"] == [loader.source(path, 5, "TOTAL £94.80")]


def test_usd_reference_is_only_matched_within_fx_tolerance():
    line = {"id": "bank-1", "date": "2026-10-28", "description": "HALFMOON COFFEE BAR LCR-1220 LESS 7.00 FEE",
            "amount": Decimal("2921.69")}
    invoice = document("sales-invoices", "Halfmoon Coffee Bar", [date(2026, 9, 28), date(2026, 10, 28)],
                       Decimal("4000"), [{"file": "invoice.pdf", "row": 21}], "LCR-1220", "USD")
    matches, unresolved = match_bank_lines([line], [invoice])
    assert not unresolved
    assert matches["bank-1"]["kind"] == "fx-difference"
    assert matches["bank-1"]["evidence"][-1]["file"].endswith("exchange_rates_summary.csv")
    for bad_line in ({**line, "amount": Decimal("2400")}, {**line, "description": "HALFMOON COFFEE BAR LCR-9999"},
                     {**line, "date": "2026-11-05"}, {**line, "amount": Decimal("-2921.69")}):
        assert not match_bank_lines([bad_line], [invoice])[0]


def test_receipt_gaps_come_from_statement_not_query_list():
    charge = document("card-spend", "Example Coffee Ltd", [date(2026, 9, 10)], Decimal("-24.80"),
                      [{"file": "card.pdf", "row": 3, "page": 1}])
    receipt = document("credit-card-receipt", "Example Coffee", [date(2026, 9, 10)], Decimal("-24.80"),
                       [{"file": "receipt.pdf", "row": 4}])
    unsupported = {**charge, "amount": Decimal("-32.10"), "evidence": [{"file": "card.pdf", "row": 4, "page": 1}]}
    wrong_month = {**unsupported, "dates": (date(2026, 8, 10),)}
    matches, gaps = match_card_receipts([charge, receipt, unsupported, wrong_month], {"2026-09"})
    assert set(matches) == {"lar-card-card-1-3"}
    assert len(gaps) == 1
    assert gaps[0]["statement_evidence"] == unsupported["evidence"][0]
    assert gaps[0]["amount"] == Decimal("-32.10")
    assert (gaps[0]["page"], gaps[0]["line"]) == (1, 4)


def test_card_statement_rows_record_page_and_line():
    path = loader.CLIENT_DIR / "card" / "Thameside_Card_2026-11-20.pdf"
    spends = [d for d in loader.pdf_documents(path, "card") if d["kind"] == "card-spend"]
    royal = next(d for d in spends if d["amount"] == Decimal("-285.00"))
    assert (royal["evidence"][0]["page"], royal["evidence"][0]["line"]) == (1, 35)
    assert loader.location(royal["evidence"][0]).endswith("Thameside_Card_2026-11-20.pdf, page 1, line 35")


def test_guesser_uses_payee_profile_and_past_receipts(monkeypatch):
    monkeypatch.setattr(guesser, "openai_json", lambda *_: None)
    profile = [{"file": "PROFILE.md", "row": 21, "line": 21, "text": "2. **Online shop (Stripe):** bean bags"},
               {"file": "PROFILE.md", "row": 22, "line": 22, "text": "3. **Market stall (TillPoint + cash tin)**"}]
    statement = {"file": "card.pdf", "row": 35, "page": 1, "line": 35, "text": "20/11/2026 ROYAL MAIL ONLINE £285.00"}
    royal = {"id": "card-1", "date": "2026-11-20", "description": "ROYAL MAIL ONLINE", "amount": Decimal("-285"),
             "statement_evidence": statement}
    atm = {"id": "bank-1", "date": "2026-11-14", "description": "CASH WITHDRAWAL ATM BRIXTON",
           "amount": Decimal("-300"), "source_file": "bank.csv", "bank_row": 31}
    item = {"file": "receipt.pdf", "row": 10, "page": 1, "line": 10,
            "text": "Online Shop Parcel Labels 0% £156.00 £0.00 £156.00"}
    receipt = {**document("credit-card-receipt", "Royal Mail Online RECEIPT", [date(2026, 6, 12)],
                          Decimal("-156"), [{"file": "receipt.pdf", "row": 13, "page": 1}], "CD-0009"),
               "details": [item]}
    guesses = guesser.guess_items([royal, atm], [], [receipt], profile)
    assert guesses["card-1"]["guess"].startswith("postage for customer orders")
    assert guesses["card-1"]["sources"] == [profile[0], item]
    assert guesses["bank-1"] == {"guess": "cash withdrawal, ask what it was used for", "confidence": "low",
                                 "sources": [profile[1]]}
    monkeypatch.setattr(guesser, "openai_json", lambda *_: {
        "guesses": [{"id": "card-1", "guess": "a business card purchase", "confidence": "low", "source_ids": [0]}],
    })
    assert guesser.guess_items([royal], [], [receipt], profile)["card-1"]["guess"].startswith("postage")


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
    read_workbook = loader.load_workbook

    def reject_query_workbook(path, *args, **kwargs):
        assert "query-lists" not in path.parts
        return read_workbook(path, *args, **kwargs)

    monkeypatch.setattr(loader, "load_workbook", reject_query_workbook)
    prior_fx = next(l for l in load_bank_lines(loader.CLIENT_DIR) if "MGC-2026-0815" in l["description"])
    db.init_db()
    db.upsert_item({"id": prior_fx["id"], "amount": prior_fx["amount"], "rank": 1,
                    "evidence_json": [guesser.bank_evidence(prior_fx)]})
    items = pipeline.run_gap_analysis()
    assert [item["rank"] for item in items] == [1, 2, 3, 4, 5]
    saved = db.list_items("open")
    assert len(saved) > len(items)
    assert sum(item["rank"] is not None for item in saved) == 5
    assert any(item["payee"] == "CASH WITHDRAWAL ATM BRIXTON" for item in saved)
    assert any(item["payee"] == "CARD 1234 LONDON DIRECT ONLINE" for item in saved)
    assert all(item["evidence"][0]["file"] == item["source_file"]
               and item["evidence"][0]["row"] > 0
               and (item["evidence"][0]["row"] == item["bank_row"] or item["evidence"][0]["page"] > 0)
               for item in saved)
    assert any(item["bank_row"] is None for item in items)
    assert all(item["source_page"] and item["source_line"] for item in saved if item["bank_row"] is None)
    assert all(item["guess"] != "a business card purchase" for item in saved)
    royal = [item for item in saved if item["payee"] == "ROYAL MAIL ONLINE"]
    assert royal and all(item["guess"].startswith("postage for customer orders") and "PROFILE.md" in item["guess_source"]
                         for item in royal)
    assert all("query-lists" not in evidence["file"] for item in saved for evidence in item["evidence"])
    assert db.get_item(prior_fx["id"])["status"] == "held"
    assert db.get_item(prior_fx["id"])["rank"] is None
    monkeypatch.setattr(drafter, "openai_json", lambda *_: {"questions": ["missing facts"]})
    chaser = pipeline.draft_chaser(saved)
    assert sum(line[:2].endswith(".") for line in chaser.splitlines()) == 5
    assert chaser.count("Could you send the receipt?") == sum(item["bank_row"] is None for item in items)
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
