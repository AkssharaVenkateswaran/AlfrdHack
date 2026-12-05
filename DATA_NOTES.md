# DATA_NOTES (Larkhall)

Open quarter: `data/clients/larkhall` (1 Sep to 30 Nov 2026, VAT period ends Nov, due 7 Jan). New replies: `data/this-week/larkhall`. Answer key: `data/worked-examples/larkhall` (Jun to Aug, closed by Tom).

## Real formats
- **Bank** `bank/YYYY-MM.csv`: cp1252, CRLF. `Transaction Date` (DD/MM/YYYY), `Transaction Type` (FPI, FPO, BGC, DEB, DD, SO, DEP, CPT, CHG, PAY), `Sort Code`, `Account Number`, `Transaction Description`, `Debit Amount`, `Credit Amount`, `Balance`. One of debit/credit is blank. Row ids count the header as row 1 (`lar-bank-202609-0007`).
- **Stripe** `stripe/payout_reconciliation_*.csv`: `automatic_payout_effective_at, automatic_payout_id, available_on, balance_transaction_id, created, currency, description, fee, gross, net, reporting_category` (charge, refund, dispute). Times are UTC. `balance_change_from_activity_*.csv` has the same columns minus the two payout ones.
- **TillPoint** `till/items-*.csv`: Square layout, money as `£21.60`. Key columns are `Date`, `Category` (Hot Drinks / Coffee Beans), `Gross Sales`, `Net Sales`, `Tax` (always blank), `Transaction ID`.
- **Card** `card/Thameside_Card_*.pdf`: text PDF with `Date | Merchant / Description | Amount`. The statement closes on the 20th; its balance is paid by `DD THAMESIDE CARD SERVICES` on the 5th.
- **Bills/invoices**: text PDFs (`pdfplumber` works). Bluebell also ships Peppol UBL XML in `bills/e-invoices/`. Sales invoices are `sales-invoices/LCR-NNNN.pdf`.
- **Messages**: `.eml` (quoted-printable, UTF-8). WhatsApp `_chat.txt` lines are `[DD/MM/YYYY, HH:MM:SS] Sender: text`; attachments look like `\u200e<attached: 0000000N-PHOTO-...jpg>`. Voice notes are `.opus`, with text in `transcripts/<stem>.txt`.
- **Client spreadsheet** `spreadsheet/Larkhall accounts 2026-27.xlsx`: tabs Sales, Online, Market, Costs, Green coffee, Wages, VAT, Cafes, Bank, Notes, plus a hidden Old tab (ignore it). Dates are in mixed formats (`01/09/2026`, `02-Sep-26`, `2026-09-03`).
- **Starter**: `data/starter/data/bank_lines.jsonl` holds every bank line in the common shape (floats; convert with `Decimal(str(x))`). `data/starter/check.py` validates it.

## Matched vs unmatched
A bank line is **matched** when one evidence chain explains it:
- Invoice number in the description (`... LCR-1121`, `BLUEBELL COFFEE IMPORT BCI-5482`), plus a matching PDF.
- A Stripe payout whose `automatic_payout_id` rows net to the exact `STRIPE PAYMENTS UK LTD` credit.
- `TILLPOINT SETTLEMENT` equal to Saturday card `Net Sales` minus 1.75%, landing the next working day.
- A `CASH DEPOSIT BRANCH MARKET` equal to the Market tab cash tin.
- A recurring line backed by a schedule (rent SO, loan, PAYE, card DD, HMRC VAT).

A line is **unmatched** when it has no reference and no document. Examples are ATM withdrawals, unknown `CARD 1234 ...` spends and card-statement merchants with no receipt. Tom's open queries (`firm/query-lists/Query lists Nov 2026.xlsx`, email `2026-11-27_1415_tom_query_list_q3.eml`) are the ground-truth gap list:
- £300 ATM Brixton, 14 Nov
- £84 LONDON DIRECT ONLINE, 3 Oct
- Five card spends missing receipts: £68.40, £126.00, £82.80, £144.00 and £92.40

## Worked-example answers (Tom's working papers .xlsx)
| Tab | Contents |
| --- | --- |
| W1 Bank | Opening/in/out/closing per month, variance 0 |
| W2 Sales | Sales by channel |
| W3 Purchases | Purchases and input VAT |
| W4 VAT return | Box 1 3436.27, Box 4 1904.10, Box 5 1532.17, Box 6 104679, Box 7 63187 |
| W5 Queries | Each query with how it was asked and the journal that resolved it |
| W6 Journals | Adjustment journals |
| W7 Trial balance | Opening TB for September; bank 30078.71 |

Example W5 entry: £250 FPO to M FERNANDES was a reimbursed label printer, booked Dr 0030 208.33 / Dr 2201 41.67 / Cr 2320.

## Traps
- **Payouts are net.** Gross up Stripe (gross minus refunds minus fees) and TillPoint (minus 1.75%). Never book the payout as one sale.
- **Refunds/disputes** (Oct): refund #LK-2622 −£28.00; chargeback #LK-2635 −£42.00 plus a £20.00 fee.
- **VAT:** beans are 0%, but hot drinks are 20% (VAT fraction 1/6). TillPoint `Tax` is blank and Maya's VAT tab puts the whole market at 0%, which is wrong. Machine rental (£95) and cups are 20%. Rent is exempt (no option to tax). Halfmoon USD exports are 0%: convert at the HMRC monthly rate in `data/reference/`, then book the £7 fee and FX differences separately.
- **Duplicates:** this-week WhatsApp repeats the full chat history word for word, so dedupe on (timestamp, sender, text). No exact duplicate rows exist in the Sep to Nov bank CSVs.
- **Cross-period:** Sep bank includes Q2 items. Examples: TillPoint 1 Sep for 29 Aug (bank holiday 31 Aug), Bluebell BCI-5482 £8,400 for an August bill, and HMRC VAT £1,532.17 on 12 Oct for Q2.
- **USD bills** carry a bank FX spread plus a £9.50 `INTL PAY FEE`. One Meridian bill is "Not entered" in the spreadsheet.
- **Fraud:** the 20 Nov "new bank details" email comes from `bluebell-coffee.test`; the real domain is `bluebellcoffee.test`. Do not update the payee.
- **New this week:** the voice note says the £300 ATM was the stall float. Maya found receipts for £68.40 and £126.00, and has "no idea" about the £84. The Steamline deal email (1,400 kg/month, 60-day terms) is advice, not a ledger item.
