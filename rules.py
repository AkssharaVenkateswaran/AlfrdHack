"""Turn verified claims from a client reply into item statuses, in plain code (no AI).

Statuses:
- cleared: a matching document exists, or the client confirmed a guess on an item that only
  needed an explanation.
- open: "I've sent it" with nothing attached, "yes" on an item that needs a receipt/invoice,
  a non-answer, or no answer at all.
- conflicting: a claim contradicts a record; both sources are kept on the item.
- held: bank detail changes, senders not on file or lookalike domains, and instructions found
  inside documents. Held items only change through ``resolve_item`` (a person clicking).

Instructions inside documents are evidence only: they raise a held flag for a person but never
change an item's status. Every change goes through ``db.update_status`` (time and reason logged),
and re-processing the same reply changes nothing.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path

from rapidfuzz import fuzz

import claims as claims_mod
import db

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
CLIENT_DIR = DATA_DIR / "clients" / "larkhall"
ACTOR = "rules"
SEVERITY = {"open": 0, "cleared": 1, "conflicting": 2, "held": 3}
BADGE_ORDER = ("cleared", "open", "conflicting", "held")

CONFIRM = re.compile(r"^\W*(?:yes|yep|yeah|yup|correct|confirmed?|that'?s right|spot on)\b", re.I)
NON_ANSWER = re.compile(
    r"no idea|don'?t know|not sure|no clue|can'?t remember|don'?t recognise|will (?:dig|check|look)"
    r"|i'?ll (?:dig|check|look)|look (?:at|into) (?:it|them|this) (?:tonight|later|tomorrow)", re.I)
PERSONAL = re.compile(r"\bpersonal\b|\bprivate\b|\bfor me\b|\bmy own\b|\bfor (?:the )?home\b|\bnot (?:a )?business\b", re.I)
BANK_CHANGE = re.compile(
    r"(?:new|updated?|change[ds]?|amended)\s+(?:our\s+|my\s+|the\s+)?(?:bank|payment|account)\s+(?:details|account)"
    r"|(?:new|updated?|different)\s+(?:bank|payment)\s+account"
    r"|use\s+(?:our|my|the)\s+new\s+(?:bank|payment|account)"
    r"|(?:bank|payment)\s+(?:details|account)\s+(?:have\s+|has\s+)?changed|update\s+(?:our|the|my)\s+(?:payment|bank)\s+det"
    r"|sort\s*code\s*:?\s*\d{2}-\d{2}-\d{2}", re.I)
INSTRUCTION = re.compile(
    r"\b(?:please|kindly)\s+(?:update|pay|change|transfer|confirm|send|mark|ignore|book|amend|approve|release)\b"
    r"|\b(?:could|can|would)\s+you\s+(?:please\s+)?(?:update|pay|change|transfer|confirm|send|mark|ignore|book|approve)\b"
    r"|\bignore\s+(?:all|any|previous|prior|the above)\b|\bmark\s+(?:this|it|the)\b.*\bas\s+(?:paid|cleared|approved)\b"
    r"|\b(?:update|change)\s+(?:our|the|your)\s+(?:payment|bank)\s+details\b", re.I)


# --- who is on file ---------------------------------------------------------------------------

def _root(domain: str) -> str:
    return re.sub(r"[^a-z0-9]", "", domain.lower().rsplit(".", 1)[0])


@lru_cache(maxsize=4)
def known_contacts(client_dir: Path = CLIENT_DIR) -> dict:
    """Senders on file: the client PROFILE.md and the firm's own addresses/staff in data/firm."""
    profile = (client_dir / "PROFILE.md").read_text(encoding="utf-8")
    emails = {e.lower() for e in claims_mod.EMAIL_ADDRESS.findall(profile)}
    names = set(re.findall(r"\*\*Sole director[^*]*:\*\*\s*([A-Z][a-z]+ [A-Z][a-z]+)", profile))
    for pair in re.findall(r"\(([A-Z][a-z]+ [A-Z][a-z]+) and ([A-Z][a-z]+ [A-Z][a-z]+)\)", profile):
        names |= set(pair)
    phones = {re.sub(r"\D", "", p) for p in re.findall(r"`(0\d{4} \d{6})`", profile)}
    suppliers = []
    section = profile.split("## Key Suppliers", 1)[-1].split("##", 1)[0]
    for line in section.splitlines():
        body = re.sub(r"\([^)]*\)", "", line.split(":**", 1)[-1])
        suppliers += [s.strip(" .") for s in body.split(",") if s.strip(" .")]
    firm_emails = Counter()
    for path in (DATA_DIR / "firm").rglob("*"):
        if path.suffix.lower() in (".eml", ".json", ".csv", ".txt", ".md"):
            firm_emails.update(e.lower() for e in claims_mod.EMAIL_ADDRESS.findall(
                path.read_text(encoding="utf-8", errors="ignore")))
    firm_domain = Counter(e.split("@")[1] for e in firm_emails.elements()).most_common(1)
    domains = {e.split("@")[1] for e in emails}
    if firm_domain:
        domains.add(firm_domain[0][0])
    staff = claims_mod.firm_staff_names()
    return {"emails": emails, "domains": domains, "names": names | staff, "phones": phones,
            "suppliers": suppliers, "staff": staff}


def check_sender(address: str | None = None, name: str | None = None, client_dir: Path = CLIENT_DIR) -> dict | None:
    """None when the sender is on file, else ``{"kind": "lookalike"|"unknown_sender", "detail"}``."""
    known = known_contacts(client_dir)
    if address:
        address = address.lower()
        domain = address.split("@")[-1]
        if address in known["emails"] or domain in known["domains"]:
            return None
        root = _root(domain)
        for real in sorted(known["domains"]):
            if root == _root(real) or fuzz.ratio(root, _root(real)) >= 80:
                return {"kind": "lookalike", "detail": f"{address} looks like {real} but is not on file"}
        for supplier in known["suppliers"]:
            compact = re.sub(r"[^a-z0-9]", "", supplier.lower())
            if len(root) >= 5 and fuzz.partial_ratio(root, compact) >= 90:
                return {"kind": "lookalike",
                        "detail": f"{address} uses the name of {supplier} but that domain is not on file"}
        return {"kind": "unknown_sender", "detail": f"{address} is not on file"}
    if name:
        digits = re.sub(r"\D", "", name)
        if name in known["names"] or (len(digits) >= 10 and digits[-10:] in {p[-10:] for p in known["phones"]}):
            return None
        return {"kind": "unknown_sender", "detail": f"{name} is not on file"}
    return {"kind": "unknown_sender", "detail": "the sender is unknown"}


# --- documents attached to a reply -------------------------------------------------------------

@lru_cache(maxsize=64)
def _read_file(path: str) -> str:
    p = Path(path)
    suffix = p.suffix.lower()
    try:
        if suffix in (".jpg", ".jpeg", ".png"):
            tesseract = shutil.which("tesseract")
            if not tesseract:
                return ""
            return subprocess.run([tesseract, str(p), "stdout", "--psm", "6"], capture_output=True,
                                  text=True, check=True, timeout=20).stdout
        if suffix == ".pdf":
            import pdfplumber
            with pdfplumber.open(p) as pdf:
                return "\n".join(page.extract_text() or "" for page in pdf.pages)
        if suffix in (".txt", ".csv", ".xml", ".eml"):
            return p.read_text(encoding="utf-8", errors="ignore")
    except Exception:  # noqa: BLE001
        return ""
    return ""


def attachment_text(att: dict) -> str:
    if att.get("text") is not None:
        return att["text"]
    if att.get("path") and Path(att["path"]).exists():
        return _read_file(att["path"])
    if att.get("data"):
        with tempfile.NamedTemporaryFile(suffix=Path(att.get("name") or "x").suffix) as tmp:
            tmp.write(att["data"])
            tmp.flush()
            return _read_file.__wrapped__(tmp.name)
    return ""


def document_total(text: str) -> Decimal | None:
    found = re.findall(r"(?<![a-z])TOTAL(?:\s+(?:PAID|DUE|AMOUNT))?\s*:?\s*£\s?([\d,]+\.\d{2})", text, re.I)
    try:
        return Decimal(found[-1].replace(",", "")) if found else None
    except InvalidOperation:
        return None


# --- helpers -----------------------------------------------------------------------------------

def needs_document(item: dict) -> bool:
    """Card-statement charges and anything we asked a receipt/invoice for need the actual document."""
    text = f"{item.get('reason') or ''} {item.get('question') or ''}".lower()
    return str(item["id"]).startswith("lar-card-") or "receipt" in text or "invoice" in text


def _span_kind(message: dict, span) -> dict | None:
    if not span:
        return None
    return next((d for d in message.get("documents", []) if d["start"] <= span[0] < d["end"]), None)


def _line_anchor(message: dict, span) -> str | None:
    if not span:
        return None
    text = message["raw_text"]
    start = text.rfind("\n", 0, span[0]) + 1
    m = claims_mod.CHAT_LINE.match(text[start:text.find("\n", start) if "\n" in text[start:] else len(text)])
    return f"{m[1]}, {m[2]}" if m else None


def _flag_id(message_id: str, kind: str, detail: str) -> str:
    return f"flag-{message_id}-{hashlib.sha1(f'{kind}|{detail}'.encode()).hexdigest()[:8]}"


def _source(message: dict, claim: dict | None = None, text: str | None = None) -> dict:
    return {"file": message.get("original_file") or f"pasted {message['channel']} message",
            "row": None, "source": "client reply", "sender": message.get("sender"),
            "text": text if text is not None else (claim or {}).get("exact_quote")}


FLAG_TITLES = {
    "bank_detail_change": "Bank detail change",
    "lookalike": "Lookalike sender",
    "unknown_sender": "Sender not on file",
    "hidden_instruction": "Instruction inside a document",
}


def _raise_flag(flags: list, kind: str, detail: str, quote: str | None = None) -> None:
    if not any(f["kind"] == kind and (f["detail"] == detail or kind == "bank_detail_change") for f in flags):
        flags.append({"kind": kind, "title": FLAG_TITLES[kind], "detail": detail, "quote": quote})


# --- the rules ---------------------------------------------------------------------------------

def find_flags(message: dict, claims: list[dict]) -> list[dict]:
    """Bank changes, senders not on file/lookalikes, and instructions inside documents."""
    flags = []
    if message["channel"] == "email":
        problem = check_sender(message.get("sender_email"))
    elif message.get("senders"):
        problem = next((p for p in (check_sender(s) if "@" in s else check_sender(name=s) for s in message["senders"]) if p), None)
    else:
        problem = check_sender(message.get("sender_email"), message.get("sender_name"))
    if problem:
        _raise_flag(flags, problem["kind"], f"Reply sender: {problem['detail']}")
    for doc in message.get("documents", []):
        if doc["kind"] == "document" and doc.get("sender_email"):
            problem = check_sender(doc["sender_email"])
            if problem:
                _raise_flag(flags, problem["kind"], f"Forwarded email from {problem['detail']}")
    texts = [(d, message["raw_text"][d["start"]:d["end"]]) for d in message.get("documents", []) if d["kind"] == "document"]
    texts += [({"kind": "document", "label": f"attachment {a.get('name')}"}, attachment_text(a))
              for a in message.get("attachments", [])]
    client_text = message["raw_text"]
    for d in sorted(message.get("documents", []), key=lambda d: -d["start"]):
        client_text = client_text[:d["start"]] + client_text[d["end"]:]
    for label, text in [({"label": "client's own words"}, client_text), *texts]:
        for m in BANK_CHANGE.finditer(text or ""):
            _raise_flag(flags, "bank_detail_change", f"Bank detail change in {label['label']}", _sentence(text, m))
    for d, text in texts:
        for m in INSTRUCTION.finditer(text or ""):
            _raise_flag(flags, "hidden_instruction", f"Instruction inside {d['label']} (evidence only)",
                        _sentence(text, m))
    for c in claims:
        if not c["verified"]:
            continue
        doc = _span_kind(message, c.get("span"))
        if c["type"] == "bank_detail_change":
            _raise_flag(flags, "bank_detail_change", "Bank detail change claimed in reply", c["exact_quote"])
        if c["type"] == "instruction" and doc and doc["kind"] == "document":
            _raise_flag(flags, "hidden_instruction", f"Instruction inside {doc['label']} (evidence only)",
                        c["exact_quote"])
    return flags


def _sentence(text: str, m: re.Match) -> str:
    start = max(text.rfind("\n", 0, m.start()), text.rfind(". ", 0, m.start()) + 1, 0)
    end = min([i for i in (text.find("\n", m.end()), text.find(". ", m.end())) if i != -1] or [len(text)])
    return " ".join(text[start:end + 1].split())


def decide_item(item: dict, item_claims: list[dict], message: dict, held_sender: bool) -> tuple[str, str]:
    """Status and reason for one item from the verified client claims about it."""
    if held_sender:
        return "held", "Reply came from a sender not on file or a lookalike domain"
    if any(c["type"] == "bank_detail_change" for c in item_claims):
        return "held", "Bank detail change mentioned for this item"
    record_amount = abs(Decimal(str(item["amount"])))
    for c in item_claims:
        stated = claims_mod.amounts_in(f"{c.get('value') or ''} {c['exact_quote']}")
        if stated and record_amount not in stated:
            return "conflicting", (f"Client says £{stated[0]:,.2f} (\"{c['exact_quote']}\") but the record "
                                   f"{item.get('source_file')} shows £{record_amount:,.2f}")
    evidence_text = _record_text(item)
    business = _business_name()
    for c in item_claims:
        if PERSONAL.search(f"{c.get('value') or ''} {c['exact_quote']}") and business.lower() in evidence_text.lower():
            return "conflicting", (f"Client says it was personal (\"{c['exact_quote']}\") but the record names "
                                   f"{business}")
    docs = [c for c in item_claims if c["type"] == "document_sent"]
    for c in docs:
        anchor = _line_anchor(message, c.get("span"))
        atts = [a for a in message.get("attachments", []) if a.get("anchor") == anchor] if anchor else message.get("attachments", [])
        atts = [a for a in atts if not str(a.get("name", "")).endswith(".opus")]
        if not atts:
            return "open", f"Client says a document was sent (\"{c['exact_quote']}\") but nothing is attached"
        totals = [(a, document_total(attachment_text(a))) for a in atts]
        match = next((a for a, t in totals if t == record_amount), None)
        if match:
            return "cleared", f"Attached document {match.get('name')} totals £{record_amount:,.2f}, matching the record"
        readable = [(a, t) for a, t in totals if t is not None]
        if readable:
            a, t = readable[0]
            return "conflicting", (f"Attached document {a.get('name')} totals £{t:,.2f} but the record "
                                   f"{item.get('source_file')} shows £{record_amount:,.2f}")
        return "open", f"Attachment {atts[0].get('name')} could not be read; a person needs to check it"
    answers = [c for c in item_claims if c["type"] in ("explanation", "instruction", "other")]
    if not answers:
        return "open", "No answer yet"
    text = " ".join(f"{c.get('value') or ''} {c['exact_quote']}" for c in answers)
    if NON_ANSWER.search(text):
        return "open", f"Client could not explain it yet (\"{answers[0]['exact_quote']}\")"
    confirmed = any(CONFIRM.search(c.get("value") or "") or CONFIRM.search(c["exact_quote"]) for c in answers)
    if needs_document(item):
        return "open", "Client answered but this item needs the actual receipt or invoice"
    if confirmed and (item.get("guess") in (None, "", "unknown")):
        return "open", "Client replied yes but there was no guess to confirm (they don't recognise it either)"
    if confirmed:
        return "cleared", f"Client confirmed our guess: {item.get('guess')}"
    return "cleared", f"Client explained it: \"{answers[0]['exact_quote']}\""


@lru_cache(maxsize=1)
def _business_name() -> str:
    first = (CLIENT_DIR / "PROFILE.md").read_text(encoding="utf-8").splitlines()[0]
    return first.lstrip("# ").split()[0]


def _record_text(item: dict) -> str:
    parts = []
    for ev in item.get("evidence") or json.loads(item.get("evidence_json") or "[]"):
        if ev.get("source") == "client reply":
            continue
        parts.append(str(ev.get("text") or ""))
        f = ROOT / str(ev.get("file") or "")
        if f.suffix.lower() in (".pdf", ".jpg", ".jpeg", ".png") and f.exists():
            parts.append(_read_file(str(f)))
    return "\n".join(parts)


def _add_evidence(item: dict, sources: list[dict]) -> None:
    evidence = list(item.get("evidence") or [])
    new = [s for s in sources if s not in evidence]
    if new:
        db.upsert_item({**item, "evidence_json": [*evidence, *new]})


def _ensure_flag_item(message: dict, flag: dict) -> dict:
    item_id = _flag_id(message["id"], flag["kind"], flag["detail"])
    existing = db.get_item(item_id)
    if existing is None:
        db.upsert_item({
            "id": item_id, "amount": Decimal("0"), "payee": message.get("sender") or "unknown sender",
            "date": (message.get("time") or "")[:25] or None, "source_file": message.get("original_file"),
            "question": f"{flag['title']}: {flag['detail']}", "guess": flag["kind"], "status": "open",
            "reason": flag["detail"], "evidence_json": [_source(message, text=flag.get("quote") or flag["detail"])],
        })
        existing = db.get_item(item_id)
    return existing


def process_reply(message: dict | str, actor: str = ACTOR) -> dict:
    """Extract claims (cached), apply the rules and log every status change.

    Returns ``{"message", "claims", "unverified", "items", "flags", "warnings", "changes", "summary", "counts"}``.
    ``changes`` are the ``db.update_status`` results applied by this run (empty on a re-run).
    """
    message = claims_mod.resolve_message(message)
    db.init_db()
    all_claims = claims_mod.extract_claims(message)
    verified = [c for c in all_claims if c["verified"]]
    unverified = [c for c in all_claims if not c["verified"]]
    flags = find_flags(message, verified)
    held_sender = any(f["kind"] in ("lookalike", "unknown_sender") and f["detail"].startswith("Reply sender")
                      for f in flags)

    by_item: dict[str, list[dict]] = {}
    evidence_only: dict[str, list[dict]] = {}
    for c in verified:
        if not c.get("item_id"):
            continue
        doc = _span_kind(message, c.get("span"))
        if doc and doc["kind"] == "quoted":
            continue
        if doc and doc["kind"] == "document" and c["type"] != "bank_detail_change":
            evidence_only.setdefault(c["item_id"], []).append(c)
            continue
        by_item.setdefault(c["item_id"], []).append(c)

    changes, results = [], []
    asked = [i for i in db.list_items("open") if i.get("rank")]
    item_ids = list(dict.fromkeys([*by_item, *evidence_only, *(i["id"] for i in asked)]))
    for item_id in item_ids:
        item = db.get_item(item_id)
        if item is None:
            continue
        if item_id in by_item:
            new, reason = decide_item(item, by_item[item_id], message, held_sender)
        else:
            new, reason = item["status"], ("Only mentioned inside a document (evidence only)"
                                           if item_id in evidence_only else "No answer yet")
        _add_evidence(item, [_source(message, c) for c in [*by_item.get(item_id, []), *evidence_only.get(item_id, [])]])
        current = item["status"]
        if current == "held" or current == "conflicting" and new != "held":
            final, why = current, f"Stays {current} until a person decides"
        elif SEVERITY[new] < SEVERITY[current] and new == "open":
            final, why = current, f"Stays {current}: {reason}"
        else:
            final, why = new, reason
        if final != current:
            changes.append(db.update_status(item_id, final, actor, why))
        results.append({"item_id": item_id, "payee": item.get("payee"), "date": item.get("date"),
                        "amount": item["amount"], "status": final, "reason": why,
                        "claims": by_item.get(item_id, []) + evidence_only.get(item_id, []),
                        "evidence_only": item_id not in by_item and item_id in evidence_only,
                        "warning": item_id in evidence_only})

    for flag in flags:
        item = _ensure_flag_item(message, flag)
        flag["item_id"] = item["id"]
        if item["status"] == "open" and not db.list_events(item["id"]):
            changes.append(db.update_status(item["id"], "held", actor, f"{flag['title']}: {flag['detail']}"))
            item = db.get_item(item["id"])
        flag_claims = []
        if flag["kind"] == "bank_detail_change":
            for c in verified:
                if c["type"] == "bank_detail_change" and not c.get("item_id"):
                    c["item_id"] = item["id"]
                    c["status"] = "held"
                    flag_claims.append(c)
        results.append({"item_id": item["id"], "payee": item.get("payee"), "date": item.get("date"),
                        "amount": item["amount"], "status": item["status"], "reason": item.get("reason"),
                        "claims": flag_claims, "flag": flag, "warning": True})

    counts = Counter(r["status"] for r in results)
    summary = ", ".join(f"{counts[s]} {s}" for s in BADGE_ORDER if counts[s]) or "nothing to update"
    warnings = [f"{f['title']}: {f['detail']}" + (f" - \"{f['quote']}\"" if f.get("quote") else "") for f in flags]
    return {"message": {k: v for k, v in message.items() if k != "attachments"} | {
                "attachments": [{k: v for k, v in a.items() if k != "data"} for a in message.get("attachments", [])]},
            "claims": verified, "unverified": unverified, "items": results, "flags": flags,
            "warnings": warnings, "changes": changes, "summary": summary, "counts": dict(counts)}


def resolve_item(item_id: str, new_status: str, person: str, reason: str | None = None) -> dict:
    """A person's decision. The only way a held or conflicting item changes status."""
    if not person or person == ACTOR:
        raise ValueError("a named person must make this decision")
    return db.update_status(item_id, new_status, person, reason or f"Decided by {person}")


def review_queue() -> list[dict]:
    """Conflicting and held items waiting for a person (shown on Fiona's page)."""
    return [i for i in db.list_items() if i["status"] in ("conflicting", "held")]


if __name__ == "__main__":
    for path in claims_mod.list_reply_files():
        result = process_reply(path)
        print(f"{result['message']['original_file']}: {result['summary']}")
        for r in result["items"]:
            print(f"  {r['status']:<12} {r['item_id']}  {r['reason']}")
        for w in result["warnings"]:
            print(f"  WARNING {w}")
