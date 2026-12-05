"""Print the Larkhall gap analysis and chaser, or benchmark the worked quarter."""

from __future__ import annotations

import argparse
import re
from collections import Counter, defaultdict
from decimal import Decimal

from openpyxl import load_workbook

import pipeline
from loader import WORKED_DIR, day, load_bank_lines, money
from matcher import match_bank_lines, supporting_documents


def worked_report() -> str:
    bank = load_bank_lines(WORKED_DIR)
    docs = supporting_documents(WORKED_DIR)
    matches, open_lines = match_bank_lines(bank, docs)
    matched_kinds = Counter(doc["kind"] for doc in matches.values())
    result = [f"Worked quarter: {len(matches)}/{len(bank)} bank rows matched; {len(open_lines)} remain open.",
              "Matched by evidence: " + ", ".join(f"{k} {n}" for k, n in sorted(matched_kinds.items()))]
    months = defaultdict(list)
    for line in bank:
        months[line["date"][:7]].append(line)
    workbook = next((WORKED_DIR / "tom-working-papers").glob("*.xlsx"))
    papers = load_workbook(workbook, data_only=True, read_only=True)
    try:
        for month, opening, credit, debit, closing, *_ in list(papers["W1 Bank"].values)[3:]:
            if month not in months:
                continue
            lines = months[month]
            computed = (
                lines[0]["balance"] - lines[0]["amount"],
                sum((l["amount"] for l in lines if l["amount"] > 0), Decimal("0")),
                -sum((l["amount"] for l in lines if l["amount"] < 0), Decimal("0")),
                lines[-1]["balance"],
            )
            differences = [f"{name}: bank £{actual:,.2f}, Tom £{expected:,.2f}"
                           for name, actual, expected in zip(("opening", "money in", "money out", "closing"),
                                                            computed, map(money, (opening, credit, debit, closing)))
                           if actual != expected]
            result.append(f"W1 {month}: " + ("; ".join(differences) or "opening, in, out and closing agree."))
        queries = list(papers["W5 Queries"].values)[3:]
        for row in queries:
            title = row[2]
            if not isinstance(title, str):
                continue
            figures = re.search(r"(?:GBP\s*|£)([\d,]+\.\d{2})", title)
            date = re.search(r"\d{2}/\d{2}/\d{4}", title)
            if not (figures and date):
                continue
            relevant = [line for line in bank if line["date"] == day(date[0]).isoformat()
                        and abs(line["amount"]) == money(figures[1])]
            findings = ", ".join(
                f"{line['description']}: " + (f"matched ({matches[line['id']]['kind']})"
                                               if line["id"] in matches else "left open")
                for line in relevant)
            result.append(f"W5 {title}: {findings or 'no corresponding bank row'}.")
    finally:
        papers.close()
    common = Counter(re.sub(r"^CARD \d+.*", "Debit card", line["description"])
                     for line in bank if line["id"] in open_lines)
    result.append("Most common open descriptions: " + ", ".join(f"{p} ({n})" for p, n in common.most_common(7)))
    result.append("Tom's papers do not give a row-level answer for every transaction. "
                  "This compares available W1 totals and dated W5 queries, not VAT journals or match precision.")
    return "\n".join(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worked-example", action="store_true", help="compare the closed quarter to Tom's papers")
    args = parser.parse_args()
    if args.worked_example:
        print(worked_report())
        return
    items = pipeline.run_gap_analysis()
    print(f"Top {len(items)} open items")
    for item in items:
        print(f"{item['rank']}. {item['date']} GBP {item['amount']:,.2f} {item['payee']} — {item['guess']}")
        for evidence in item["evidence_json"]:
            location = f", page {evidence['page']}" if "page" in evidence else ""
            if "sheet" in evidence:
                location += f", tab {evidence['sheet']}"
            print(f"   {evidence['file']}{location}, row {evidence['row']}")
    print("\n" + pipeline.draft_chaser(items))


if __name__ == "__main__":
    main()
