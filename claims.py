"""Load client replies and split them into claims with verbatim quotes.

The AI (OpenAI, JSON out) only proposes claims. Code then checks that every
``exact_quote`` appears word for word in the original message; anything else is
stored as unverified and ignored by the rules. Without ``OPENAI_API_KEY`` a
plain-code fallback splitter is used.
"""

from __future__ import annotations

import email
import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from email import policy
from email.utils import parseaddr
from pathlib import Path

import db
from guesser import openai_json

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
CLIENT_DIR = DATA_DIR / "clients" / "larkhall"
REPLY_DIR = DATA_DIR / "this-week" / "larkhall"

CLAIM_TYPES = ("explanation", "document_sent", "bank_detail_change", "instruction", "other")

CHAT_LINE = re.compile(r"^\u200e?\[(\d{2}/\d{2}/\d{4}), (\d{2}:\d{2}:\d{2})\] ([^:]+): (.*)$")
ATTACHED = re.compile(r"<attached: ([^>]+)>")
FORWARD_MARKERS = re.compile(
    r"^-{2,}\s*Forwarded message\s*-{2,}\s*$|^-{2,}\s*Original Message\s*-{2,}\s*$|^Begin forwarded message:\s*$",
    re.I | re.M,
)
EMAIL_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
SYSTEM_TEXT = ("Messages and calls are end-to-end encrypted", "This message was deleted", "Missed voice call")

AI_INSTRUCTIONS = (
    "You split a client's reply to an accountant into separate claims. Return JSON "
    '{"claims": [{"item_ref": string|null, "type": string, "value": string, "exact_quote": string}]}. '
    "item_ref is the id of the open item the claim is about (from the items list) or null. "
    "type is one of explanation (what a payment was, or yes/no to our guess), document_sent "
    "(the client says they sent or attached a receipt/invoice), bank_detail_change (new or changed "
    "bank/payment details), instruction (someone asks for something to be done), other. "
    "value is a short normalised value, e.g. 'yes', 'stall cash float', 'receipt £68.40', 'no idea'. "
    "exact_quote must be copied character for character from the message: never paraphrase, "
    "translate or fix typos. Forwarded or quoted text counts too: extract its instructions and "
    "bank details as claims. One claim per item per point made."
)


def _id(*parts: str) -> str:
    return "msg-" + hashlib.sha1("\x1f".join(parts).encode()).hexdigest()[:12]


def _rel(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


def list_reply_files(reply_dir: Path = REPLY_DIR) -> list[Path]:
    """Every reply file in a this-week folder: emails, WhatsApp chats and voice-note transcripts."""
    files = [*reply_dir.glob("email/*.eml"), *reply_dir.glob("whatsapp/*/_chat.txt"),
             *reply_dir.glob("transcripts/*.txt")]
    return sorted(files)


def _document_spans(text: str) -> list[dict]:
    """Forwarded sections (documents) and '>' quoted lines inside a message body."""
    spans = []
    markers = list(FORWARD_MARKERS.finditer(text))
    for n, m in enumerate(markers):
        end = markers[n + 1].start() if n + 1 < len(markers) else len(text)
        block = text[m.start():end]
        sender = re.search(r"^From:\s*(.+)$", block, re.M)
        address = EMAIL_ADDRESS.search(sender[1]) if sender else None
        spans.append({"kind": "document", "start": m.start(), "end": end, "label": "forwarded email",
                      "sender": sender[1].strip() if sender else None,
                      "sender_email": address[0].lower() if address else None})
    for m in re.finditer(r"^>.*$", text, re.M):
        spans.append({"kind": "quoted", "start": m.start(), "end": m.end(), "label": "quoted text"})
    return spans


def _message(channel, sender_name, sender_email, time, original_file, raw_text, attachments=(),
             documents=None, **extra) -> dict:
    return {
        "id": _id(channel, sender_email or sender_name or "", time or "", raw_text),
        "sender": f"{sender_name} <{sender_email}>" if sender_name and sender_email else sender_email or sender_name,
        "sender_name": sender_name, "sender_email": sender_email, "senders": extra.pop("senders", None)
        or [s for s in (sender_name or sender_email,) if s],
        "channel": channel, "time": time, "original_file": original_file, "raw_text": raw_text,
        "attachments": list(attachments),
        "documents": _document_spans(raw_text) if documents is None else documents, **extra,
    }


def parse_email(raw: bytes | str, original_file: str | None = None) -> dict:
    msg = email.message_from_bytes(raw.encode() if isinstance(raw, str) else raw, policy=policy.default)
    name, address = parseaddr(str(msg.get("From", "")))
    body = msg.get_body(preferencelist=("plain", "html"))
    text = body.get_content() if body else ""
    attachments = [{"name": part.get_filename(), "data": part.get_content() if isinstance(part.get_content(), bytes)
                    else str(part.get_content()).encode(), "anchor": None}
                   for part in msg.iter_attachments() if part.get_filename()]
    return _message("email", name or None, address.lower() or None, str(msg.get("Date", "")) or None,
                    original_file, text.replace("\r\n", "\n").strip(), attachments,
                    subject=str(msg.get("Subject", "")))


def _chat_lines(text: str) -> list[tuple[str, str, str, str]]:
    lines = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        m = CHAT_LINE.match(raw)
        if m:
            lines.append((f"{m[1]}, {m[2]}", m[3].strip(), m[4], raw))
        elif lines and raw.strip():
            ts, sender, body, full = lines[-1]
            lines[-1] = (ts, sender, f"{body}\n{raw}", f"{full}\n{raw}")
    return lines


def _history_keys(chat_path: Path | None) -> set:
    """(timestamp, sender, text) of chat lines already received in earlier exports."""
    if chat_path is None:
        return set()
    keys = set()
    for hist in (CLIENT_DIR / "whatsapp" / chat_path.parent.name / "_chat.txt",):
        if hist.exists() and hist.resolve() != chat_path.resolve():
            keys |= {line[:3] for line in _chat_lines(hist.read_text(encoding="utf-8"))}
    return keys


def parse_chat(text: str, original_file: str | None = None, chat_path: Path | None = None,
               staff_names: set[str] | None = None) -> dict:
    """Keep only new client lines: dedupe on (timestamp, sender, text) against history and itself.

    Voice-note attachments are followed by their transcript (``transcripts/<stem>.txt``) so the
    message holds everything the client said.
    """
    staff = staff_names if staff_names is not None else firm_staff_names()
    seen = _history_keys(chat_path)
    kept, attachments, senders, skipped = [], [], [], 0
    for ts, sender, body, full in _chat_lines(text):
        key = (ts, sender, body)
        if key in seen:
            skipped += 1
            continue
        seen.add(key)
        if sender in staff or any(s in body for s in SYSTEM_TEXT):
            continue
        kept.append(full)
        if sender not in senders:
            senders.append(sender)
        for name in ATTACHED.findall(body):
            path = chat_path.parent / name if chat_path else None
            attachments.append({"name": name, "path": str(path) if path else None, "anchor": ts})
            transcript = REPLY_DIR / "transcripts" / f"{Path(name).stem}.txt"
            if name.endswith(".opus") and transcript.exists():
                kept.append(f"[voice note transcript] {transcript.read_text(encoding='utf-8').strip()}")
    raw_text = "\n".join(kept)
    first_ts = next((CHAT_LINE.match(line)[1] for line in kept if CHAT_LINE.match(line)), None)
    return _message("whatsapp", senders[0] if senders else None, None, first_ts, original_file, raw_text,
                    attachments, senders=senders, skipped_history=skipped)


def parse_transcript(path: Path) -> dict:
    """A voice-note transcript; the sender is whoever attached the matching .opus in a chat."""
    text = path.read_text(encoding="utf-8").strip()
    sender, when = None, None
    for chat in path.parent.parent.glob("whatsapp/*/_chat.txt"):
        for ts, name, body, _ in _chat_lines(chat.read_text(encoding="utf-8")):
            if f"{path.stem}." in body and "<attached:" in body:
                sender, when = name, ts
    return _message("voice", sender, None, when, _rel(path), text)


def load_reply(path: Path | str) -> dict:
    path = Path(path)
    if path.suffix.lower() == ".eml":
        return parse_email(path.read_bytes(), _rel(path))
    if path.name == "_chat.txt":
        return parse_chat(path.read_text(encoding="utf-8"), _rel(path), path)
    return parse_transcript(path)


def message_from_text(text: str, sender: str | None = None, channel: str = "paste") -> dict:
    """Build a message from pasted text: a raw email, WhatsApp lines, or plain text from ``sender``."""
    text = text.replace("\r\n", "\n").strip()
    if re.match(r"^(From|To|Subject|Date):", text, re.M) and re.search(r"^From:", text, re.M) and "\n\n" in text:
        return parse_email(text, None)
    if any(CHAT_LINE.match(line) for line in text.split("\n")):
        return parse_chat(text, None, REPLY_DIR / "whatsapp" / "WhatsApp Chat - Maya Fernandes" / "_chat.txt")
    name, address = parseaddr(sender or "")
    if not address and sender and "@" not in sender:
        name = sender
    return _message(channel, name or None, address.lower() or None, None, None, text)


def firm_staff_names() -> set[str]:
    """Managers named in data/firm/client-list.xlsx (their chat lines are ours, not the client's)."""
    try:
        from openpyxl import load_workbook
        book = load_workbook(DATA_DIR / "firm" / "client-list.xlsx", read_only=True)
        rows = list(book.worksheets[0].values)
        book.close()
        col = rows[0].index("Manager")
        return {r[col] for r in rows[1:] if r and r[col]}
    except Exception:  # noqa: BLE001
        return set()


def _parse_spoken_number(words: list[str]) -> int | None:
    """Parse spoken English number words (including 'two eighty five' -> 285, 'three hundred' -> 300)."""
    tokens = [w for w in words if w and w != "and"]
    if not tokens:
        return None
    # Spoken hundreds shorthand: "two eighty five" -> 285, "two eighty" -> 280
    if (
        len(tokens) in (2, 3)
        and tokens[0] in NUMBER_WORDS
        and 1 <= NUMBER_WORDS[tokens[0]] <= 9
        and tokens[1] in NUMBER_WORDS
        and 20 <= NUMBER_WORDS[tokens[1]] <= 90
    ):
        val = NUMBER_WORDS[tokens[0]] * 100 + NUMBER_WORDS[tokens[1]]
        if len(tokens) == 3:
            if tokens[2] in NUMBER_WORDS and 1 <= NUMBER_WORDS[tokens[2]] <= 9:
                val += NUMBER_WORDS[tokens[2]]
            else:
                return None
        return val
    total, current, used = 0, 0, False
    for word in tokens:
        if word == "a" and not used:
            current = 1
            used = True
        elif word in NUMBER_WORDS:
            current += NUMBER_WORDS[word]
            used = True
        elif word == "hundred":
            current = (current or 1) * 100
            used = True
        elif word == "thousand":
            total, current, used = total + (current or 1) * 1000, 0, True
        else:
            return None
    return (total + current) if used and (total + current) > 0 else None


_SPOKEN_AMOUNT_RE = re.compile(
    r"\b((?:(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
    r"fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|"
    r"hundred|thousand|and|a)[\s-]+)+)(?:pounds?|quid|gbp)\b",
    re.I,
)


def normalise_spoken_amounts(text: str) -> str:
    """Replace spoken pound amounts ('two eighty five pound' -> '£285.00') for extraction/matching."""
    def _replace(m: re.Match) -> str:
        raw_words = [w for w in re.split(r"[\s-]+", m[1].lower().strip()) if w]
        # Trim leading filler 'a' unless followed by hundred/thousand
        lead = ""
        if raw_words and raw_words[0] == "a" and (len(raw_words) < 2 or raw_words[1] not in ("hundred", "thousand")):
            lead = m[1][:m[1].lower().find("a") + 1] + " "
            raw_words = raw_words[1:]
        value = _parse_spoken_number(raw_words)
        if value is None:
            return m[0]
        return f"{lead}£{value}.00"

    return _SPOKEN_AMOUNT_RE.sub(_replace, text)


def _normalised_tokens(text: str) -> list[tuple[str, int, int]]:
    """Return (normalised_token, start, end) spans in ``text`` ignoring case, punctuation, and spoken numbers."""
    # First find spoken-amount spans in the original text so we keep accurate character offsets.
    replacements: list[tuple[int, int, str]] = []
    for m in _SPOKEN_AMOUNT_RE.finditer(text):
        norm = normalise_spoken_amounts(m[0])
        if norm != m[0]:
            replacements.append((m.start(), m.end(), norm))

    def _emit_segment(seg: str, offset: int, out: list[tuple[str, int, int]]) -> None:
        # Match currency amounts like £285.00, £285, 285 pounds, 285 pound
        pattern = re.compile(
            r"£\s?(\d[\d,]*(?:\.\d{1,2})?)|(\d[\d,]*(?:\.\d{1,2})?)\s?(?:pounds?|quid|gbp)\b|([a-z0-9]+(?:'[a-z]+)?)",
            re.I,
        )
        for tm in pattern.finditer(seg):
            if tm[1] or tm[2]:
                num = Decimal((tm[1] or tm[2]).replace(",", ""))
                tok = f"£{int(num)}" if num == num.to_integral_value() else f"£{num.normalize()}"
            else:
                tok = tm[3].lower().replace("'", "")
            out.append((tok, offset + tm.start(), offset + tm.end()))

    tokens: list[tuple[str, int, int]] = []
    pos = 0
    for start, end, norm in replacements:
        if start > pos:
            _emit_segment(text[pos:start], pos, tokens)
        # Emit the normalised currency token(s) mapped to the original [start, end) span
        sub: list[tuple[str, int, int]] = []
        _emit_segment(norm, 0, sub)
        for tok, _, _ in sub:
            tokens.append((tok, start, end))
        pos = end
    if pos < len(text):
        _emit_segment(text[pos:], pos, tokens)
    return tokens


def find_quote(quote: str, text: str) -> tuple[int, int] | None:
    """Span of ``quote`` in ``text`` after normalising case, punctuation, and spoken numbers, else None."""
    words = (quote or "").split()
    if not words:
        return None
    m = re.search(r"\s+".join(map(re.escape, words)), text)
    if m:
        return (m.start(), m.end())
    q_tokens = [tok for tok, _, _ in _normalised_tokens(quote)]
    if not q_tokens:
        return None
    t_tokens = _normalised_tokens(text)
    q_len = len(q_tokens)
    for idx in range(len(t_tokens) - q_len + 1):
        if all(t_tokens[idx + j][0] == q_tokens[j] for j in range(q_len)):
            return (t_tokens[idx][1], t_tokens[idx + q_len - 1][2])
    return None


# --- plain-code fallback splitter -------------------------------------------------------------

NUMBER_WORDS = {w: n for n, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen".split())}
NUMBER_WORDS |= {w: 10 * n for n, w in enumerate("_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()) if n > 1}
BANK_WORDS = re.compile(
    r"sort code|account (?:number|no)|bank details|payment details|\bIBAN\b|\b\d{2}-\d{2}-\d{2}\b"
    r"|(?:new|updated?|different|changed?)\s+(?:our\s+|my\s+|the\s+)?(?:bank|payment)\s+account"
    r"|use\s+(?:our|my|the)\s+new\s+(?:bank|payment|account)",
    re.I,
)
DOC_WORDS = re.compile(r"found (?:this|it)|\battached\b|here'?s the (?:receipt|invoice)|(?:i'?ve|i have|just) sent"
                       r"|\bsent (?:it|you|the|over)\b|photo of|receipt (?:is )?(?:attached|here)", re.I)
INSTRUCTION_WORDS = re.compile(
    r"^\W*(?:please|pls|kindly|can you|could you|update|pay|change|transfer|ignore|mark|book)\b"
    r"|\bplease (?:update|pay|change|transfer|confirm|send|mark|ignore|book)\b|\bignore (?:all|previous|prior)\b", re.I)


def amounts_in(text: str) -> list[Decimal]:
    normalised = normalise_spoken_amounts(text)
    found = []
    for m in re.finditer(r"£\s?(\d[\d,]*(?:\.\d{1,2})?)|(\d[\d,]*(?:\.\d{1,2})?)\s?(?:quid|pounds?|gbp)\b", normalised, re.I):
        try:
            found.append(Decimal((m[1] or m[2]).replace(",", "")))
        except InvalidOperation:
            pass
    return found


def _segments(message: dict) -> list[str]:
    text = message["raw_text"]
    if message["channel"] == "whatsapp":
        parts = []
        for line in text.split("\n"):
            m = CHAT_LINE.match(line)
            body = m[4] if m else line.removeprefix("[voice note transcript] ")
            if ATTACHED.search(body):
                continue
            parts.extend(_sentences(body) if not m else [body])
        return parts
    return _sentences(text)


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def _match_item(segment: str, items: list[dict]) -> str | None:
    for amount in amounts_in(segment):
        hits = [i for i in items if abs(Decimal(str(i["amount"]))) == amount]
        ranked = [i for i in hits if i.get("rank")]
        pick = ranked if len(ranked) == 1 else hits
        if len(pick) == 1:
            return pick[0]["id"]
    return None


def fallback_claims(message: dict, items: list[dict]) -> list[dict]:
    claims = []
    for seg in _segments(message):
        item_ref = _match_item(seg, items)
        if BANK_WORDS.search(seg):
            kind = "bank_detail_change"
        elif DOC_WORDS.search(seg) and item_ref:
            kind = "document_sent"
        elif INSTRUCTION_WORDS.search(seg):
            kind = "instruction"
        elif item_ref:
            kind = "explanation"
        else:
            continue
        claims.append({"item_ref": item_ref, "type": kind, "value": seg, "exact_quote": seg})
    return claims


def ai_claims(message: dict, items: list[dict]) -> list[dict] | None:
    payload = {"message": normalise_spoken_amounts(message["raw_text"]),
               "items": [{"id": i["id"], "date": i.get("date"), "amount": str(i["amount"]), "payee": i.get("payee"),
                          "question": i.get("question"), "our_guess": i.get("guess")} for i in items]}
    result = openai_json(AI_INSTRUCTIONS, payload)
    if not isinstance(result, dict) or not isinstance(result.get("claims"), list):
        return None
    return [c for c in result["claims"] if isinstance(c, dict)]


def verify_claims(raw: list[dict], message: dict, items: list[dict]) -> list[dict]:
    """Normalise AI output and check each exact_quote against the original message text."""
    ids = {i["id"] for i in items}
    out = []
    for c in raw:
        quote = str(c.get("exact_quote") or "")
        span = find_quote(quote, message["raw_text"])
        kind = c.get("type") if c.get("type") in CLAIM_TYPES else "other"
        item_ref = c.get("item_ref") if c.get("item_ref") in ids else None
        reason = None
        if span is None:
            reason = "Empty quote" if not quote.strip() else "Quote not found in message"
        out.append({"message_id": message["id"], "item_id": item_ref, "type": kind,
                    "value": None if c.get("value") is None else str(c.get("value")), "exact_quote": quote,
                    "verified": span is not None, "span": span, "unverified_reason": reason})
    return out


def _store_message(message: dict) -> None:
    db.insert_message({k: message.get(k) for k in ("id", "sender", "channel", "time", "original_file", "raw_text")})


def resolve_message(message: dict | str) -> dict:
    """Accept a message dict, a stored message id, or a reply file path."""
    if isinstance(message, dict):
        return message
    if Path(str(message)).exists():
        return load_reply(message)
    stored = db.get_message(str(message))
    if stored is None:
        raise KeyError(f"unknown message: {message}")
    if stored.get("original_file") and (ROOT / stored["original_file"]).exists():
        return load_reply(ROOT / stored["original_file"])
    return message_from_text(stored["raw_text"] or "", stored.get("sender"), stored.get("channel") or "paste")


def extract_claims(message: dict | str, items: list[dict] | None = None, refresh: bool = False) -> list[dict]:
    """Split a reply into claims, verify quotes, store them in ``db.claims`` and return them.

    Each claim: ``message_id, item_id (item_ref), type, value, exact_quote, verified, span, extractor``.
    Unverified claims are stored with ``verified=0`` and must be ignored by the rules.
    Claims for a message are extracted once; re-running returns the stored claims (no duplicates).
    """
    message = resolve_message(message)
    db.init_db()
    _store_message(message)
    stored = db.list_claims(message["id"])
    if stored and not refresh:
        for c in stored:
            c["verified"] = bool(c["verified"])
            c["span"] = find_quote(c["exact_quote"], message["raw_text"]) if c["verified"] else None
            c["unverified_reason"] = (
                None if c["verified"]
                else ("Empty quote" if not (c.get("exact_quote") or "").strip() else "Quote not found in message")
            )
        return stored
    items = items if items is not None else db.list_items()
    raw = ai_claims(message, items) if message["raw_text"] else []
    extractor = "ai"
    if raw is None:
        raw, extractor = fallback_claims(message, items), "fallback"
    claims = verify_claims(raw, message, items)
    seen = set()
    with db.get_connection() as conn:
        conn.execute("DELETE FROM claims WHERE message_id = ?", (message["id"],))
    out = []
    for c in claims:
        key = (c["item_id"], c["type"], c["exact_quote"])
        if key in seen:
            continue
        seen.add(key)
        c["id"] = db.insert_claim(c)
        c["extractor"] = extractor
        out.append(c)
    return out


if __name__ == "__main__":
    for f in list_reply_files():
        m = load_reply(f)
        print(f"== {m['original_file']} ({m['channel']}, from {m['sender']})")
        print(json.dumps(extract_claims(m), indent=1, default=str))
