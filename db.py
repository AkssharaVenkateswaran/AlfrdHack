"""SQLite storage for items, messages, claims and the status audit trail.

Money is stored as TEXT and read back as ``decimal.Decimal`` (columns declared
``DECIMAL``). Never pass floats for money.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

DB_PATH = Path(os.environ.get("ALFRD_DB_PATH", Path(__file__).resolve().parent / "alfrd.db"))

STATUSES = ("open", "cleared", "conflicting", "held")

sqlite3.register_adapter(Decimal, str)
sqlite3.register_converter("DECIMAL", lambda b: Decimal(b.decode()))

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id            TEXT PRIMARY KEY,
    bank_row      INTEGER,
    source_file   TEXT,
    source_page   INTEGER,
    source_line   INTEGER,
    amount        DECIMAL NOT NULL,
    payee         TEXT,
    date          TEXT,
    question      TEXT,
    guess         TEXT,
    guess_source  TEXT,
    confidence    DECIMAL,
    rank          INTEGER,
    status        TEXT NOT NULL DEFAULT 'open'
                  CHECK (status IN ('open', 'cleared', 'conflicting', 'held')),
    reason        TEXT,
    evidence_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS messages (
    id            TEXT PRIMARY KEY,
    sender        TEXT,
    channel       TEXT,
    time          TEXT,
    original_file TEXT,
    raw_text      TEXT
);
CREATE TABLE IF NOT EXISTS claims (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id  TEXT NOT NULL REFERENCES messages(id),
    item_id     TEXT REFERENCES items(id),
    type        TEXT,
    value       TEXT,
    exact_quote TEXT,
    verified    INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id    TEXT NOT NULL REFERENCES items(id),
    old_status TEXT,
    new_status TEXT NOT NULL,
    actor      TEXT NOT NULL,
    time       TEXT NOT NULL,
    reason     TEXT
);
"""

ITEM_COLUMNS = (
    "id", "bank_row", "source_file", "source_page", "source_line", "amount", "payee", "date", "question", "guess",
    "guess_source", "confidence", "rank", "status", "reason", "evidence_json",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check_money(value: Any, field: str) -> None:
    if isinstance(value, float):
        raise TypeError(f"{field} must be Decimal or str, not float")


def get_connection(path: Path | str | None = None) -> sqlite3.Connection:
    """Open a connection with Decimal conversion, dict-like rows and foreign keys on."""
    conn = sqlite3.connect(str(path or DB_PATH), detect_types=sqlite3.PARSE_DECLTYPES)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(path: Path | str | None = None) -> None:
    """Create all tables if they do not exist."""
    with get_connection(path) as conn:
        conn.executescript(SCHEMA)
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(events)")}
        if "reason" not in columns:
            conn.execute("ALTER TABLE events ADD COLUMN reason TEXT")
        item_columns = {row["name"] for row in conn.execute("PRAGMA table_info(items)")}
        for column in ("source_page", "source_line"):
            if column not in item_columns:
                conn.execute(f"ALTER TABLE items ADD COLUMN {column} INTEGER")


def upsert_item(item: dict, conn: sqlite3.Connection | None = None) -> None:
    """Insert or replace an item. ``evidence_json`` may be a list/dict or a JSON string."""
    _check_money(item.get("amount"), "amount")
    _check_money(item.get("confidence"), "confidence")
    row = {col: item.get(col) for col in ITEM_COLUMNS}
    row["status"] = row["status"] or "open"
    if row["status"] not in STATUSES:
        raise ValueError(f"invalid status: {row['status']}")
    if not isinstance(row["evidence_json"], str):
        row["evidence_json"] = json.dumps(row["evidence_json"] or [])
    sql = (
        f"INSERT OR REPLACE INTO items ({', '.join(ITEM_COLUMNS)}) "
        f"VALUES ({', '.join(':' + c for c in ITEM_COLUMNS)})"
    )
    own = conn is None
    conn = conn or get_connection()
    try:
        conn.execute(sql, row)
        conn.commit()
    finally:
        if own:
            conn.close()


def get_item(item_id: str, conn: sqlite3.Connection | None = None) -> dict | None:
    """Return one item as a dict (evidence decoded to ``evidence``), or None."""
    own = conn is None
    conn = conn or get_connection()
    try:
        row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        return _item_dict(row) if row else None
    finally:
        if own:
            conn.close()


def list_items(status: str | None = None, conn: sqlite3.Connection | None = None) -> list[dict]:
    """Return items ordered by rank, optionally filtered by status."""
    own = conn is None
    conn = conn or get_connection()
    try:
        if status:
            rows = conn.execute("SELECT * FROM items WHERE status = ? ORDER BY rank", (status,))
        else:
            rows = conn.execute("SELECT * FROM items ORDER BY rank")
        return [_item_dict(r) for r in rows]
    finally:
        if own:
            conn.close()


def _item_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["evidence"] = json.loads(d.get("evidence_json") or "[]")
    return d


def insert_message(message: dict, conn: sqlite3.Connection | None = None) -> str:
    """Insert or replace a message (keys: id, sender, channel, time, original_file, raw_text)."""
    cols = ("id", "sender", "channel", "time", "original_file", "raw_text")
    own = conn is None
    conn = conn or get_connection()
    try:
        conn.execute(
            f"INSERT OR REPLACE INTO messages ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
            tuple(message.get(c) for c in cols),
        )
        conn.commit()
        return message["id"]
    finally:
        if own:
            conn.close()


def get_message(message_id: str, conn: sqlite3.Connection | None = None) -> dict | None:
    own = conn is None
    conn = conn or get_connection()
    try:
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        return dict(row) if row else None
    finally:
        if own:
            conn.close()


def insert_claim(claim: dict, conn: sqlite3.Connection | None = None) -> int:
    """Insert a claim (keys: message_id, item_id, type, value, exact_quote, verified). Returns its id."""
    own = conn is None
    conn = conn or get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO claims (message_id, item_id, type, value, exact_quote, verified) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                claim["message_id"], claim.get("item_id"), claim.get("type"),
                None if claim.get("value") is None else str(claim["value"]),
                claim.get("exact_quote"), int(bool(claim.get("verified"))),
            ),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        if own:
            conn.close()


def list_claims(message_id: str | None = None, conn: sqlite3.Connection | None = None) -> list[dict]:
    own = conn is None
    conn = conn or get_connection()
    try:
        if message_id:
            rows = conn.execute("SELECT * FROM claims WHERE message_id = ? ORDER BY id", (message_id,))
        else:
            rows = conn.execute("SELECT * FROM claims ORDER BY id")
        return [dict(r) for r in rows]
    finally:
        if own:
            conn.close()


def update_status(
    item_id: str,
    new_status: str,
    actor: str,
    reason: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> dict:
    """Change an item's status and ALWAYS write an events row, in one transaction.

    Returns ``{"item_id", "old_status", "new_status", "actor", "time", "reason"}``.
    """
    if new_status not in STATUSES:
        raise ValueError(f"invalid status: {new_status}")
    own = conn is None
    conn = conn or get_connection()
    try:
        with conn:
            row = conn.execute("SELECT status FROM items WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise KeyError(f"unknown item: {item_id}")
            old_status = row["status"]
            time = _now()
            if reason is None:
                conn.execute("UPDATE items SET status = ? WHERE id = ?", (new_status, item_id))
            else:
                conn.execute(
                    "UPDATE items SET status = ?, reason = ? WHERE id = ?", (new_status, reason, item_id)
                )
            conn.execute(
                "INSERT INTO events (item_id, old_status, new_status, actor, time, reason) VALUES (?, ?, ?, ?, ?, ?)",
                (item_id, old_status, new_status, actor, time, reason),
            )
        return {"item_id": item_id, "old_status": old_status, "new_status": new_status, "actor": actor, "time": time,
                "reason": reason}
    finally:
        if own:
            conn.close()


def list_events(item_id: str | None = None, conn: sqlite3.Connection | None = None) -> list[dict]:
    own = conn is None
    conn = conn or get_connection()
    try:
        if item_id:
            rows = conn.execute("SELECT * FROM events WHERE item_id = ? ORDER BY id", (item_id,))
        else:
            rows = conn.execute("SELECT * FROM events ORDER BY id")
        return [dict(r) for r in rows]
    finally:
        if own:
            conn.close()


def bulk_upsert_items(items: Iterable[dict]) -> None:
    conn = get_connection()
    try:
        for item in items:
            upsert_item(item, conn)
    finally:
        conn.close()
