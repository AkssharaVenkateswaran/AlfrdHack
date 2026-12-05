"""FastAPI app exposing the pipeline. Run: uvicorn api:app --reload"""

from __future__ import annotations

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

import claims
import db
import pipeline
import rules

load_dotenv()
db.init_db()

app = FastAPI(title="AlfrdHack API")


class StatusChange(BaseModel):
    status: str
    actor: str
    reason: str | None = None


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.get("/items")
def list_items(status: str | None = None) -> list[dict]:
    return db.list_items(status)


@app.post("/gap-analysis")
def gap_analysis() -> list[dict]:
    items = pipeline.run_gap_analysis()
    db.bulk_upsert_items(items)
    return items


@app.get("/chaser")
def chaser() -> dict:
    return {"text": pipeline.draft_chaser(db.list_items("open"))}


@app.post("/items/{item_id}/status")
def set_status(item_id: str, change: StatusChange) -> dict:
    try:
        return db.update_status(item_id, change.status, change.actor, change.reason)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/messages/{message_id}/process")
def process_message(message_id: str) -> dict:
    try:
        extracted = claims.extract_claims(message_id)
    except KeyError as e:
        raise HTTPException(404, str(e))
    return {"claims": extracted, "changes": rules.process_reply(message_id)}
