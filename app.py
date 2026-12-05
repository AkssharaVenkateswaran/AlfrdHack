"""Callback demo app. Run: streamlit run app.py"""

from __future__ import annotations

import csv
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote

import streamlit as st

ROOT = Path(__file__).parent
OUTBOX = ROOT / "data" / "outbox" / "chaser.txt"
DECISIONS = ROOT / "data" / "outbox" / "decisions.csv"

SAMPLE_ITEMS = [
    {"id": f"sample-{n}", "date": d, "amount": Decimal(a), "payee": p, "guess": g, "confidence": Decimal(c),
     "bank_row": n + 1, "source_file": "SAMPLE DATA (pipeline unavailable)", "reason": "Sample item",
     "question": f"What was the {p} payment for?", "evidence_json": []}
    for n, (d, a, p, g, c) in enumerate([
        ("2026-11-14", "-300.00", "SAMPLE: CASH WITHDRAWAL ATM", "unknown", "0.3"),
        ("2026-11-11", "-144.00", "SAMPLE: BANNER PRINT", "marketing materials", "0.6"),
        ("2026-10-07", "-126.00", "SAMPLE: BARISTA SUPPLY", "coffee stock", "0.9"),
        ("2026-10-03", "-84.00", "SAMPLE: ONLINE STORE", "a business card purchase", "0.3"),
        ("2026-11-18", "-92.40", "SAMPLE: PRINT HUB", "printing", "0.6"),
    ])
]

st.set_page_config(page_title="Callback", layout="wide")
st.markdown("""<style>
html, body, [class*="css"], p, li, label, .stMarkdown, .stTextArea textarea {font-size: 1.25rem !important;}
h1 {font-size: 2.4rem !important;}
.badge {padding: 4px 14px; border-radius: 12px; color: white; font-weight: 700;}
</style>""", unsafe_allow_html=True)


@st.cache_data(show_spinner="Running gap analysis...")
def load_items() -> tuple[list[dict], bool, str]:
    try:
        import pipeline
        items = pipeline.run_gap_analysis()
        if items:
            return items, True, ""
        return SAMPLE_ITEMS, False, "pipeline returned no items"
    except Exception as exc:  # noqa: BLE001
        return SAMPLE_ITEMS, False, f"{type(exc).__name__}: {exc}"


@st.cache_data(show_spinner="Drafting message...")
def load_draft(items: list[dict], real: bool) -> str:
    if real:
        try:
            import pipeline
            text = pipeline.draft_chaser(items)
            if text:
                return text
        except Exception:  # noqa: BLE001
            pass
    lines = ["Hi Maya, it's Keane & Keith. Could you help with a few quick queries?"]
    for i, it in enumerate(items, 1):
        lines.append(f"{i}. {it['date']}: £{abs(Decimal(it['amount'])):,.2f} ({it['payee']}). "
                     f"Our guess: {it['guess']}. Reply 'yes' or correct us.")
    return "\n".join(lines)


def level(conf) -> str:
    if isinstance(conf, str) and conf in ("high", "medium", "low"):
        return conf
    c = Decimal(str(conf))
    return "high" if c >= Decimal("0.8") else "medium" if c >= Decimal("0.5") else "low"


def badge(conf) -> str:
    lv = level(conf)
    color = {"high": "#1e8e3e", "medium": "#e8a100", "low": "#d93025"}[lv]
    return f'<span class="badge" style="background:{color}">{lv.upper()} confidence</span>'


def file_row(path: str, row) -> str | None:
    p = ROOT / str(path)
    try:
        if p.suffix.lower() != ".csv" or not p.exists():
            return None
        with p.open(newline="", encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
        r = int(row)
        if 1 <= r <= len(rows):
            return ", ".join(f"{h}: {v}" for h, v in zip(rows[0], rows[r - 1]) if v)
    except Exception:  # noqa: BLE001
        return None
    return None


def bank_row_text(it: dict) -> str:
    return f"{it['source_file']} row {it['bank_row']}: {it['date']} | {it['payee']} | £{Decimal(it['amount']):,.2f}"


def save_decision(it: dict, decision: str) -> None:
    DECISIONS.parent.mkdir(parents=True, exist_ok=True)
    new = not DECISIONS.exists()
    with DECISIONS.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time", "item_id", "date", "amount", "payee", "decision"])
        w.writerow([datetime.now().isoformat(timespec="seconds"), it["id"], it["date"], it["amount"], it["payee"], decision])
    st.session_state[f"d-{it['id']}"] = decision


STATUS_COLORS = {"cleared": "#1e8e3e", "open": "#80868b", "conflicting": "#e8a100", "held": "#d93025"}


def status_badge(status: str) -> str:
    return f'<span class="badge" style="background:{STATUS_COLORS.get(status, "#80868b")}">{status.upper()}</span>'


def item_label(it: dict) -> str:
    if str(it.get("id", it.get("item_id", ""))).startswith("flag-"):
        return it.get("question") or it.get("reason") or "Flag"
    return f"{it.get('date')} | {it.get('payee')} | £{abs(Decimal(str(it.get('amount')))):,.2f}"


def show_reply_queue() -> None:
    import db
    import rules

    db.init_db()
    st.subheader("From client replies: conflicting and held")
    queue = rules.review_queue()
    if not queue:
        st.info("No conflicting or held items from client replies.")
    for it in queue:
        with st.container(border=True):
            st.markdown(f"{status_badge(it['status'])} **{item_label(it)}**", unsafe_allow_html=True)
            if it.get("reason"):
                st.markdown(f"*{it['reason']}*")
            for ev in it.get("evidence") or []:
                who = "Client reply" if ev.get("source") == "client reply" else "Record"
                row = f" row {ev['row']}" if ev.get("row") else ""
                st.markdown(f"**{who}:** `{ev.get('file')}`{row}: {ev.get('text') or ''}")
            b1, b2, b3, _ = st.columns([1, 1, 1, 4])
            for col, status, label in ((b1, "cleared", "Clear"), (b2, "open", "Reopen"), (b3, "held", "Keep held")):
                if status != it["status"] and col.button(label, key=f"{status}-{it['id']}"):
                    rules.resolve_item(it["id"], status, "Fiona", f"Fiona chose {label.lower()} on her review page")
                    st.rerun()
            events = db.list_events(it["id"])
            if events:
                with st.expander("History"):
                    for ev in events:
                        st.markdown(f"{ev['time']}: {ev['old_status']} → {ev['new_status']} by {ev['actor']}"
                                    f" ({ev.get('reason') or 'no reason'})")


def show_replies_page() -> None:
    import claims
    import db
    import rules

    st.title("Replies: what the client told us")
    source = st.radio("Reply", ["Pick a file from data/this-week/larkhall", "Paste text"], horizontal=True)
    if source.startswith("Pick"):
        files = claims.list_reply_files()
        if not files:
            st.info("No reply files in data/this-week/larkhall.")
            return
        path = st.selectbox("Reply file", files, format_func=lambda p: str(p.relative_to(claims.REPLY_DIR)))
        message = claims.load_reply(path)
    else:
        text = st.text_area("Paste the reply (plain text, WhatsApp lines or a full email with headers)", height=200)
        sender = st.text_input("From (email or name)", "maya@larkhallcoffee.test")
        if not text.strip():
            return
        message = claims.message_from_text(text, sender)
    with st.expander("Original message"):
        skipped = message.get("skipped_history")
        st.caption(f"From {message.get('sender') or 'unknown'} via {message['channel']}"
                   + (f"; {skipped} earlier chat lines skipped as duplicates" if skipped else ""))
        st.text(message["raw_text"] or "(no new text)")
    if st.button("Process reply", type="primary"):
        st.session_state["reply_result"] = rules.process_reply(message)
    result = st.session_state.get("reply_result")
    if not result or result["message"]["id"] != message["id"]:
        return
    st.markdown(f"### {result['summary']}")
    for flag in result["flags"]:
        quote = f' "{flag["quote"]}"' if flag.get("quote") else ""
        st.error(f"**{flag['title']}**: {flag['detail']}.{quote}")
    if any(c.get("extractor") == "fallback" for c in result["claims"] + result["unverified"]):
        st.caption("AI unavailable (no OPENAI_API_KEY): claims were split by the plain-code fallback.")
    st.subheader("Claims")
    by_item = {r["item_id"]: r for r in result["items"]}
    if not result["claims"]:
        st.info("No verified claims in this reply.")
    for c in result["claims"]:
        r = by_item.get(c.get("item_id"))
        with st.container(border=True):
            label = status_badge(r["status"]) if r else '<span class="badge" style="background:#5f6368">NO ITEM</span>'
            item = db.get_item(r["item_id"]) if r else None
            st.markdown(f"{label} **{c['type'].replace('_', ' ')}**" + (f" on {item_label(item)}" if item else ""),
                        unsafe_allow_html=True)
            st.markdown(f"> {c['exact_quote']}")
            if r:
                st.markdown(f"*{r['reason']}*")
                if r.get("evidence_only"):
                    st.warning("Found inside a document: evidence only, it did not change the status.")
    st.subheader("Items")
    for r in result["items"]:
        item = db.get_item(r["item_id"]) or r
        warn = " ⚠️" if r.get("warning") else ""
        st.markdown(f"{status_badge(r['status'])} {item_label(item)}{warn}: {r['reason']}", unsafe_allow_html=True)
    if result["unverified"]:
        with st.expander(f"{len(result['unverified'])} unverified claim(s) ignored: quote not found word for word"):
            for c in result["unverified"]:
                st.markdown(f"- {c['type']}: \"{c['exact_quote']}\"")
    sent = [r for r in result["items"] if r["status"] in ("conflicting", "held")]
    if sent:
        st.info(f"{len(sent)} conflicting/held item(s) sent to Fiona's page.")
    st.caption(f"{len(result['changes'])} status change(s) logged this run.")


items, real, error = load_items()
if not real:
    st.warning(f"Pipeline unavailable ({error}): showing 5 SAMPLE items.")

page = st.sidebar.radio("Page", ["Tom: this week's chase", "Fiona: needs a person", "Replies"])
if st.sidebar.button("Refresh data"):
    load_items.clear()
    load_draft.clear()
    st.session_state.pop("draft_text", None)
    st.rerun()

if page == "Tom: this week's chase":
    st.title("Callback: we ask with a guess, so clients answer in seconds")
    for it in items[:5]:
        with st.container(border=True):
            c1, c2, c3, c4 = st.columns([1.2, 1, 2.5, 2.5])
            c1.markdown(f"**Date**<br>{it['date']}", unsafe_allow_html=True)
            c2.markdown(f"**Amount**<br>£{abs(Decimal(it['amount'])):,.2f}", unsafe_allow_html=True)
            c3.markdown(f"**Payee**<br>{it['payee']}", unsafe_allow_html=True)
            c4.markdown(f"**Our guess**<br>{it['guess']}<br>{badge(it['confidence'])}", unsafe_allow_html=True)
            with st.expander("Why we think this"):
                st.markdown(f"**Bank row:** {bank_row_text(it)}")
                st.markdown(f"**Source file:** `{it['source_file']}`")
                match = file_row(it["source_file"], it["bank_row"])
                if match:
                    st.markdown(f"**Matching row from file:** {match}")
                for ev in (it.get("evidence_json") or [])[1:]:
                    st.markdown(f"**Evidence:** `{ev.get('file')}` row {ev.get('row')}: {ev.get('text', '')}")
                if it.get("reason"):
                    st.markdown(f"**Why open:** {it['reason']}")

    st.subheader("Message to the client")
    if "draft_text" not in st.session_state:
        st.session_state["draft_text"] = load_draft(items[:5], real)
    draft = st.text_area("Edit before sending", st.session_state["draft_text"], height=320)
    st.session_state["draft_text"] = draft
    if st.button("Approve and send", type="primary"):
        if not draft.strip():
            st.error("The message is empty. Write something before sending.")
        else:
            OUTBOX.parent.mkdir(parents=True, exist_ok=True)
            OUTBOX.write_text(draft, encoding="utf-8")
            st.session_state["sent"] = (datetime.now().strftime("%H:%M:%S"), draft)
    if "sent" in st.session_state:
        sent_at, sent_text = st.session_state["sent"]
        st.success(f"Approved and sent at {sent_at}. Saved to {OUTBOX.relative_to(ROOT)}")
        with st.expander("Sent message", expanded=True):
            st.text(sent_text)
        c1, c2 = st.columns(2)
        c1.download_button("Download chaser.txt", sent_text, file_name="chaser.txt")
        c2.link_button("Open in email app", f"mailto:?subject={quote('Quick VAT queries')}&body={quote(sent_text)}")

elif page == "Fiona: needs a person":
    st.title("Fiona: needs a person")
    review = [it for it in items if level(it["confidence"]) == "low" or it["guess"] == "unknown"]
    if not review:
        st.info("Nothing needs a person right now.")
    for it in review:
        with st.container(border=True):
            st.markdown(f"**Bank row:** {bank_row_text(it)}")
            found = it["guess"] if it["guess"] != "unknown" else "No matching document found"
            st.markdown(f"**What we found:** {found} {badge(it['confidence'])}", unsafe_allow_html=True)
            if it.get("reason"):
                st.markdown(f"*{it['reason']}*")
            st.markdown(f"**Question for Fiona:** Is it OK to ask the client: \"{it.get('question') or 'what was this for?'}\"")
            b1, b2, _ = st.columns([1, 1, 6])
            if b1.button("Approve", key=f"ok-{it['id']}"):
                save_decision(it, "approved")
            if b2.button("Reject", key=f"no-{it['id']}"):
                save_decision(it, "rejected")
            decision = st.session_state.get(f"d-{it['id']}")
            if decision == "approved":
                st.success("Approved: this question will go to the client. Saved to data/outbox/decisions.csv")
            elif decision == "rejected":
                st.error("Rejected: this item will not be chased. Saved to data/outbox/decisions.csv")
    show_reply_queue()

else:
    show_replies_page()
