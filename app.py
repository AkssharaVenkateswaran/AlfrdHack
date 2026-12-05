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


items, real, error = load_items()
if not real:
    st.warning(f"Pipeline unavailable ({error}): showing 5 SAMPLE items.")

page = st.sidebar.radio("Page", ["Tom: this week's chase", "Fiona: needs a person"])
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

else:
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
