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
| `claims.py` | `extract_claims(message_id)` stores and returns claims with verbatim quotes. |
| `rules.py` | `process_reply(message_id)` returns the status changes applied. |
| `voice.py` | `speak(text)` returns an audio path or None. `transcribe(audio_path)` returns text. |
| `api.py` | FastAPI stubs over the above. |
| `app.py` | Streamlit placeholder page. |
