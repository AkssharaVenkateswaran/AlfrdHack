"""Load Larkhall evidence with original CSV, worksheet or extracted-text row numbers."""

from __future__ import annotations

import csv
import json
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pdfplumber
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
CLIENT_DIR = DATA_DIR / "clients" / "larkhall"
WORKED_DIR = DATA_DIR / "worked-examples" / "larkhall"
MONEY = r"[-−]?[£$][\d,]+\.\d{2}"
DMY = r"\d{2}/\d{2}/\d{4}"


def money(value) -> Decimal:
    return Decimal(str(value).translate(str.maketrans("−", "-", "£$,")))


def day(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if "/" in value:
        return datetime.strptime(value, "%d/%m/%Y").date()
    if len(value) == 9:
        return datetime.strptime(value, "%d-%b-%y").date()
    return date.fromisoformat(value[:10])


def source(path: Path, row: int, text: str, **location) -> dict:
    path = path.resolve()
    return {"file": str(path.relative_to(ROOT) if path.is_relative_to(ROOT) else path),
            "row": row, "text": text, **location}


def location(src: dict) -> str:
    """Human-readable place in a source file: page and line for PDFs, tab and row for sheets."""
    if src.get("page") is not None:
        return f"{src['file']}, page {src['page']}, line {src.get('line', src.get('row'))}"
    if src.get("sheet"):
        return f"{src['file']}, tab {src['sheet']}, row {src['row']}"
    if src.get("line") is not None:
        return f"{src['file']}, line {src['line']}"
    return f"{src['file']}, row {src['row']}"


def load_profile(client_dir: Path = CLIENT_DIR) -> list[dict]:
    path = client_dir / "PROFILE.md"
    if not path.exists():
        return []
    return [source(path, n, text.strip(), line=n)
            for n, text in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if text.strip() and not text.startswith("#")]


def csv_rows(path: Path, encoding: str = "utf-8-sig"):
    with path.open(encoding=encoding, newline="") as f:
        yield from enumerate(csv.DictReader(f), 2)


def load_bank_lines(client_dir: Path = CLIENT_DIR) -> list[dict]:
    lines = []
    for path in sorted((client_dir / "bank").glob("*.csv")):
        for n, row in csv_rows(path, "cp1252"):
            credit = row["Credit Amount"].strip()
            lines.append({
                "id": f"lar-bank-{path.stem.replace('-', '')}-{n:04d}",
                "source_file": source(path, n, "")["file"],
                "bank_row": n,
                "date": day(row["Transaction Date"]).isoformat(),
                "type": row["Transaction Type"],
                "description": row["Transaction Description"].strip(),
                "amount": money(credit) if credit else -money(row["Debit Amount"].strip() or "0"),
                "balance": money(row["Balance"]),
            })
    return lines


def document(kind, payee, dates, amount, evidence, ref=None, currency="GBP"):
    return {"kind": kind, "payee": payee, "dates": tuple(dates), "amount": amount,
            "ref": ref, "currency": currency, "evidence": evidence}


def pdf_rows(path):
    with pdfplumber.open(path) as pdf:
        return [source(path, n, text, page=p, line=n)
                for p, page in enumerate(pdf.pages, 1)
                for n, text in enumerate((page.extract_text() or "").splitlines(), 1)]


def pdf_documents(path, kind):
    rows = pdf_rows(path)
    if not rows:
        return
    lines = [r["text"] for r in rows]
    dates = [day(m) for line in lines for m in re.findall(rf"\b(?:Due )?Date ({DMY})", line)]
    payee = re.split(r"\s(?:TAX INVOICE|COMMERCIAL INVOICE|VAT RECEIPT|CORRESPONDENCE|POLICY SCHEDULE)", lines[0])[0]
    ref_match = re.search(r"\bNumber ([A-Z]+-[\w-]+)", "\n".join(lines[:5]))
    ref = ref_match[1] if ref_match else None
    if kind in {"bills", "sales-invoices", "receipts"}:
        if kind == "sales-invoices":
            payee = lines[lines.index("BILL TO PAYMENT DETAILS") + 1].split(" Bank:")[0]
        elif kind == "receipts" and any("Paid By Card ending 5678" in line for line in lines):
            kind = "credit-card-receipt"
        header = next((i for i, line in enumerate(lines) if line.startswith("Item VAT Rate")), None)
        details = []
        if header is not None:
            details = [r for r in rows[header + 1:] if re.search(rf"{MONEY}$", r["text"])]
            details = details[:next((i for i, r in enumerate(details) if r["text"].startswith("Net ")), len(details))]
        for row in rows:
            m = re.fullmatch(rf"(?:Total Payable|Total Due|Paid) ({MONEY})", row["text"])
            if m and dates:
                doc = document(kind, payee, dates, money(m[1]) * (1 if kind == "sales-invoices" else -1),
                               [row], ref, "USD" if "$" in m[1] else "GBP")
                yield {**doc, "details": details}
                return
    elif kind == "remittances" and dates:
        combined = next((r for r in rows if "Total Sent:" in r["text"]), None)
        if combined:
            yield document(kind, payee, dates, money(re.search(MONEY, combined["text"])[0]),
                           [combined, *(r for r in rows if r["text"].startswith("LCR-"))])
        else:
            for row in rows:
                m = re.fullmatch(rf"(LCR-\d+) {DMY} {MONEY} {MONEY} ({MONEY})", row["text"])
                if m:
                    yield document(kind, payee, dates, money(m[2]), [row], m[1])
    elif kind == "card":
        for row in rows:
            line = row["text"]
            m = re.match(rf"Full balance of ({MONEY}).* on ({DMY})", line)
            if m:
                yield document("card-payment", "Thameside Card Services", [day(m[2])], -money(m[1]), [row])
            m = re.fullmatch(rf"({DMY}) (.+?) ({MONEY})", line)
            if m:
                payment = m[2].startswith("DIRECT DEBIT PAYMENT")
                yield document("card-payment" if payment else "card-spend",
                               "Thameside Card Services" if payment else m[2], [day(m[1])],
                               money(m[3]) if payment else -money(m[3]), [row])
    elif kind == "loan":
        for row in rows:
            m = re.match(rf"\d+ ({DMY}) {MONEY} ({MONEY}) ", row["text"])
            if m:
                yield document(kind, "Alderway Business Finance", [day(m[1])], -money(m[2]), [row])
    elif kind == "insurance":
        period = next((day(m[1]) for line in lines if (m := re.search(rf"({DMY}) to", line))), None)
        for row in rows:
            m = re.match(rf"TOTAL ANNUAL PREMIUM ({MONEY})$", row["text"], re.I)
            if m and period:
                yield document(kind, "Harbourside Insurance", [period], -money(m[1]), [row])
            m = re.match(r"Your annual premium of GBP ([\d,.]+)", row["text"])
            if m and period:
                yield document(kind, "Harbourside Insurance", [period], -money(m[1]), [row])
    elif kind == "payroll":
        pay_date = next((day(line.removeprefix("Pay Date ")) for line in lines if line.startswith("Pay Date ")), None)
        employee = next((line.removeprefix("Employee ").split(" (")[0] for line in lines if line.startswith("Employee ")), None)
        if employee and pay_date:
            for row in rows:
                m = re.match(rf"NET PAY TRANSFERRED.* ({MONEY})$", row["text"])
                if m:
                    yield document(kind, employee, [pay_date], -money(m[1]), [row])
        if "HMRC Payment" in lines and pay_date:
            due = day(lines[lines.index("HMRC Payment") + 1])
            row = rows[next(i for i, line in enumerate(lines) if "HMRC DUE" in line) + 1]
            yield document(kind, "HMRC PAYE NIC", [due], -money(re.findall(MONEY, row["text"])[-1]), [row])


def xml_document(path):
    root = ET.parse(path).getroot()
    payable = root.find("./{*}LegalMonetaryTotal/{*}PayableAmount")
    ref = root.findtext("./{*}ID")
    payee = root.findtext("./{*}AccountingSupplierParty/{*}Party/{*}PartyName/{*}Name")
    dates = [day(d) for tag in ("IssueDate", "DueDate") if (d := root.findtext(f"./{{*}}{tag}"))]
    n, line = next((n, line.strip()) for n, line in enumerate(path.read_text().splitlines(), 1)
                   if "<cbc:PayableAmount" in line)
    return document("bills", payee, dates, -money(payable.text), [source(path, n, line)], ref,
                    payable.get("currencyID"))


def photo_document(path, tesseract):
    try:
        extracted = subprocess.run([tesseract, str(path), "stdout", "--psm", "6"],
                                   capture_output=True, text=True, check=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    lines = extracted.splitlines()
    payee = next((line.strip() for line in lines if line.strip()), "")
    date_matches = set(re.findall(rf"\b{DMY}\b", extracted))
    total = next(((n, line, m[1]) for n, line in enumerate(lines, 1)
                  if (m := re.fullmatch(rf"\s*TOTAL\s+({MONEY})\s*", line, re.I))), None)
    if not payee or len(date_matches) != 1 or not total:
        return None
    try:
        receipt_date = day(date_matches.pop())
    except ValueError:
        return None
    kind = "credit-card-receipt" if re.search(r"Card\s+ending\s+5678\b", extracted, re.I) else "receipts"
    ref = re.search(r"\bRef:\s*([A-Z]+-\d+)", extracted, re.I)
    n, text, amount = total
    return document(kind, payee, [receipt_date], -money(amount), [source(path, n, text)], ref[1] if ref else None)


def spreadsheet_documents(path, bills):
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        for n, (saturday, _, cash, _, _, banked, *_) in enumerate(book["Market"].values, 1):
            if n > 3 and saturday and banked and cash is not None:
                yield document("cash-deposit", "Cash Deposit Branch Market", [day(banked)],
                               money(cash), [source(path, n, f"Market cash tin: {cash}", sheet="Market")])
        for n, (date_value, supplier, category, ref, _, amount, method, note) in enumerate(book["Costs"].values, 1):
            if (n > 4 and date_value and amount is not None and method in ("Debit Card", "Debit Card 1234", "Bank CHG")
                    and note and not re.search(r"\b(?:unidentified|unknown)\b", note, re.I)):
                yield document("costs", supplier, [day(date_value)], -money(amount),
                               [source(path, n, f"{supplier}: {category}; {note or ''}", sheet="Costs")], ref)
        usd_bills = {d["ref"]: d for d in bills if d["kind"] == "bills" and d["currency"] == "USD"}
        for n, (_, supplier, ref, currency, original, _, _, paid, *_) in enumerate(book["Green coffee"].values, 1):
            bill = usd_bills.get(ref)
            if n > 3 and bill and currency == "USD" and paid is not None and -money(original) == bill["amount"]:
                yield document("fx-payment", supplier, bill["dates"], -money(paid),
                               [source(path, n, f"{ref}: paid GBP {paid}", sheet="Green coffee"), *bill["evidence"]], ref)
    finally:
        book.close()


def load_documents(client_dir: Path = CLIENT_DIR) -> list[dict]:
    docs = [doc for kind in ("bills", "sales-invoices", "remittances", "receipts", "card", "loan", "insurance", "payroll")
            for path in sorted((client_dir / kind).glob("*.pdf")) for doc in pdf_documents(path, kind)]
    docs.extend(xml_document(path) for path in sorted((client_dir / "bills").rglob("*.xml")))
    if tesseract := shutil.which("tesseract"):
        for path in sorted((client_dir / "receipts").glob("*.jpg")):
            if doc := photo_document(path, tesseract):
                docs.append(doc)
    for path in sorted((client_dir / "spreadsheet").glob("*.xlsx")):
        docs.extend(spreadsheet_documents(path, docs))
    if client_dir.resolve() == CLIENT_DIR:
        path = DATA_DIR / "firm" / "hmrc-api" / "vat-payments-larkhall.json"
        lines = path.read_text().splitlines()
        rows = [n for n, text in enumerate(lines, 1) if '"amount":' in text]
        for n, item in zip(rows, json.loads("\n".join(lines), parse_float=Decimal)["payments"]):
            docs.append(document("vat", "HMRC VAT", [day(item["received"])], -money(item["amount"]),
                                 [source(path, n, lines[n - 1].strip())]))
    return docs


def load_stripe(client_dir: Path = CLIENT_DIR) -> list[dict]:
    records = []
    for path in sorted((client_dir / "stripe").glob("*.csv")):
        for n, row in csv_rows(path):
            records.append({
                "id": row["balance_transaction_id"], "payout_id": row.get("automatic_payout_id"),
                "date": day(row.get("automatic_payout_effective_at") or row["created"]),
                "currency": row["currency"].upper(), "category": row["reporting_category"],
                **{key: money(row[key]) for key in ("gross", "fee", "net")},
                "evidence": source(path, n, row["description"]),
            })
    return records


def load_till(client_dir: Path = CLIENT_DIR) -> list[dict]:
    return [{
        "id": row["Transaction ID"], "date": day(row["Date"]), "category": row["Category"],
        "amount": money(row["Net Sales"]), "is_card": bool(row["Card Brand"]),
        "evidence": source(path, n, f"{row['Category']}: {row['Net Sales']}"),
    } for path in sorted((client_dir / "till").glob("*.csv")) for n, row in csv_rows(path)]
