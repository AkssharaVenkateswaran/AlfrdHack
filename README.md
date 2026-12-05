# AlfrdHack

Agent that closes Larkhall Coffee Roasters' Sep to Nov 2026 quarter from the raw Keane & Keith data pack, finds the gaps, chases the client in one message, and updates items from their replies.

- Data pack: `data/` (see `data/README.md`). Notes on formats and traps: `DATA_NOTES.md`.
- Open quarter: `data/clients/larkhall`. New replies: `data/this-week/larkhall`. Answer key: `data/worked-examples/larkhall`.

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env   # add OPENAI_API_KEY and ELEVENLABS_API_KEY; never commit .env
```

## Run

```bash
streamlit run app.py          # UI
uvicorn api:app --reload      # API, docs at /docs
python data/starter/check.py  # validate the pack's starter data
```

## Modules

| File | Contract |
| --- | --- |
| `db.py` | SQLite tables `items`, `messages`, `claims`, `events`. Money is `Decimal`, never float. `update_status()` always writes an `events` row. Statuses: `open`, `cleared`, `conflicting`, `held`. |
| `pipeline.py` | `run_gap_analysis()` returns the top 5 items with guess and evidence. `draft_chaser(items)` returns message text. |
| `claims.py` | `extract_claims(message)` splits a reply (file path, message id or dict) into claims via AI JSON (plain-code fallback without `OPENAI_API_KEY`); quotes not found word for word are stored `verified=0` and ignored. |
| `rules.py` | `process_reply(message)` applies cleared/open/conflicting/held in plain code, raises warning flags, and returns claims, items, flags, summary and changes. Held/conflicting only move via `resolve_item(item_id, status, person)`. |
| `voice.py` | `speak(text)` returns an audio path or None. `transcribe(audio_path)` returns text. |
| `api.py` | FastAPI stubs over the above. |
| `app.py` | Streamlit placeholder page. |

## Chase engine

Finds the bank lines in the open quarter (Sep to Nov 2026) that the data cannot explain, ranks the top 5, and drafts one chaser message to Maya. It ranks blind from the data and does not read Tom's query list.

- `loader.py` reads the bank, card, bills, receipts, sales invoices, Stripe, till, payroll, loan, insurance and remittance files, and keeps the source file and row for every record.
- `matcher.py` pairs each bank row with a document by exact Decimal amount, fuzzy payee (RapidFuzz) and a 7-day date window. Stripe payouts are checked net of refunds and fees. USD payments within 5% of the HMRC rate count as FX differences. Anything left becomes an `open` item in `db.py`.
- `guesser.py` guesses the real purpose from the payee name, `PROFILE.md` and similar past payments (earlier receipts, card statement lines and bank rows), e.g. Royal Mail -> postage for customer orders, ATM -> cash withdrawal, ask what it was used for. It uses OpenAI (`OPENAI_API_KEY`) when set and otherwise plain rules. Each guess cites the profile lines and past rows it used, or says `unknown`.
- Card statement charges keep their PDF page and line (`source_page`, `source_line`).
- `ranker.py` ranks by money at stake, with a penalty for low confidence. Unexplained cash and debit-card spends rank first.
- `drafter.py` writes one message asking Maya to reply "yes" or correct each guess.

```bash
pip install -r requirements.txt
python run_engine.py   # prints the top 5 with source file and row, then the chaser
```
