"""Callback demo app. Run: streamlit run app.py"""

from __future__ import annotations

import csv
import hashlib
import html
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote

import streamlit as st

import voice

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
        ("2026-10-03", "-84.00", "SAMPLE: ONLINE STORE", "unknown", "0.3"),
        ("2026-11-18", "-92.40", "SAMPLE: PRINT HUB", "printing", "0.6"),
    ])
]

st.set_page_config(page_title="Callback", page_icon=":material/call:", layout="wide")
st.markdown(f"<style>{(ROOT / 'styles.css').read_text(encoding='utf-8')}</style>", unsafe_allow_html=True)

LOCK_SVG = ('<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" '
            'stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="10.5" width="16" height="10.5" rx="2.5"/>'
            '<path d="M8 10.5V7.5a4 4 0 0 1 8 0v3"/></svg>')
LOGO_SVG = ('<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#04201B" stroke-width="2.6" '
            'stroke-linecap="round" stroke-linejoin="round"><path d="M17 7.5A6.5 6.5 0 1 0 17 16.5"/>'
            '<path d="M14 12h7M18 9l3 3-3 3"/></svg>')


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
    return f'<span class="pill pill-{lv}">{lv} confidence</span>'


def money(amount) -> str:
    return f"£{abs(Decimal(str(amount))):,.2f}"


def esc(value) -> str:
    return html.escape(str(value))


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


def where(ev: dict) -> str:
    if ev.get("page") is not None:
        return f"page {ev['page']}, line {ev.get('line', ev.get('row'))}"
    if ev.get("sheet"):
        return f"tab {ev['sheet']}, row {ev.get('row')}"
    if ev.get("line") is not None:
        return f"line {ev['line']}"
    return f"row {ev.get('row')}" if ev.get("row") else ""


def source_label(it: dict) -> str:
    return "Statement line" if it.get("source_page") is not None else "Bank row"


def bank_row_text(it: dict) -> str:
    place = where({"page": it.get("source_page"), "line": it.get("source_line"), "row": it.get("bank_row")})
    return f"{it['source_file']} {place}: {it['date']} | {it['payee']} | £{Decimal(it['amount']):,.2f}"


def save_decision(it: dict, decision: str) -> None:
    DECISIONS.parent.mkdir(parents=True, exist_ok=True)
    new = not DECISIONS.exists()
    with DECISIONS.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time", "item_id", "date", "amount", "payee", "decision"])
        w.writerow([datetime.now().isoformat(timespec="seconds"), it["id"], it["date"], it["amount"], it["payee"], decision])
    st.session_state[f"d-{it['id']}"] = decision


def status_badge(status: str) -> str:
    known = status if status in ("cleared", "open", "conflicting", "held") else "open"
    return f'<span class="pill pill-{known}">{esc(status)}</span>'


ITEM_NUMBERS: dict[str, int] = {}


def num_badge(item_id, small: bool = False) -> str:
    n = ITEM_NUMBERS.get(str(item_id))
    return f'<span class="num{" sm" if small else ""}">#{n}</span>' if n else ""


def number_draft(text: str, numbered: list[dict]) -> str:
    """Relabel the draft's numbered questions as #N, using each item's card number."""
    lines = []
    for line in text.splitlines():
        m = re.match(r"\s*(\d+)[.)]\s+(.*)", line)
        if m:
            n, body = int(m.group(1)), m.group(2)
            for k, it in enumerate(numbered, 1):
                if money(it["amount"]) in body and str(it["payee"]).casefold() in body.casefold():
                    n = k
                    break
            line = f"#{n} {body}"
        lines.append(line)
    return "\n".join(lines)


def page_header(kicker: str, title: str, sub: str = "") -> None:
    st.markdown(f'<div class="page-kicker">{kicker}</div>', unsafe_allow_html=True)
    st.title(title, anchor=False)
    if sub:
        st.markdown(f'<div class="page-sub">{sub}</div>', unsafe_allow_html=True)


def stat(label: str, value: str) -> str:
    return f'<div class="stat"><div class="label">{label}</div><div class="value">{value}</div></div>'


def item_label(it: dict) -> str:
    if str(it.get("id", it.get("item_id", ""))).startswith("flag-"):
        return it.get("question") or it.get("reason") or "Flag"
    return f"{it.get('date')} | {it.get('payee')} | £{abs(Decimal(str(it.get('amount')))):,.2f}"


def show_reply_queue() -> None:
    import db
    import rules

    db.init_db()
    st.subheader("From client replies: conflicting and held", anchor=False)
    queue = rules.review_queue()
    if not queue:
        st.info("No conflicting or held items from client replies.")
    voice_enabled = voice.is_configured()
    for it in queue:
        with st.container(border=True, key=f"card-queue-{it['id']}"):
            st.markdown(f'<div class="card-head">{num_badge(it["id"])} {status_badge(it["status"])} '
                        f'<span>{esc(item_label(it))}</span></div>', unsafe_allow_html=True)
            if it.get("reason"):
                st.markdown(f"*{it['reason']}*")
            for ev in it.get("evidence") or []:
                who = "Client reply" if ev.get("source") == "client reply" else "Record"
                row = f" {where(ev)}" if where(ev) else ""
                st.markdown(f"**{who}:** `{ev.get('file')}`{row}: {ev.get('text') or ''}")
            if voice_enabled:
                b1, b2, b3, b4, _ = st.columns([1, 1, 1, 1.3, 2.7])
            else:
                b1, b2, b3, _ = st.columns([1, 1, 1, 4])
                b4 = None
            for col, status, label in ((b1, "cleared", "Clear"), (b2, "open", "Reopen"), (b3, "held", "Keep held")):
                if status != it["status"] and col.button(label, key=f"{status}-{it['id']}", width="stretch"):
                    rules.resolve_item(it["id"], status, "Fiona", f"Fiona chose {label.lower()} on her review page")
                    st.rerun()
            if b4 is not None and b4.button("Read aloud", key=f"speak-{it['id']}",
                                            icon=":material/volume_up:", width="stretch"):
                with st.spinner("Generating audio..."):
                    audio_bytes = voice.speak(voice.fiona_speech_text(it))
                if audio_bytes:
                    st.session_state[f"audio-{it['id']}"] = audio_bytes
                else:
                    st.warning("Sorry, we couldn't read this item aloud right now.")
            if voice_enabled and st.session_state.get(f"audio-{it['id']}"):
                st.audio(st.session_state[f"audio-{it['id']}"], format="audio/mpeg")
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

    page_header("Replies", "What the client told us",
                "Each claim is matched to an item and checked before any status changes.")
    voice_enabled = voice.is_configured()
    sources = ["Pick a file from data/this-week/larkhall", "Paste text"]
    if voice_enabled:
        sources.append("Voice note")
    source = st.radio("Reply", sources, horizontal=True)
    if source.startswith("Pick"):
        files = claims.list_reply_files()
        if not files:
            st.info("No reply files in data/this-week/larkhall.")
            return
        path = st.selectbox("Reply file", files, format_func=lambda p: str(p.relative_to(claims.REPLY_DIR)))
        message = claims.load_reply(path)
    elif source == "Voice note":
        u_col, r_col = st.columns(2)
        uploaded = u_col.file_uploader("Upload an audio file", type=["mp3", "m4a", "wav", "ogg"],
                                       key="voice_upload")
        recorded = r_col.audio_input("Record a voice note", key="voice_record")
        if uploaded is None:
            st.session_state.pop("voice_upload_hash", None)
        if recorded is None:
            st.session_state.pop("voice_record_hash", None)
        active = None
        for slot_key, widget_val, default_name in (
            ("voice_record_hash", recorded, "recording.wav"),
            ("voice_upload_hash", uploaded, "voice_note.m4a"),
        ):
            if widget_val is not None:
                data = widget_val.getvalue()
                digest = hashlib.sha1(data).hexdigest()
                if st.session_state.get(slot_key) != digest:
                    active = (slot_key, data, getattr(widget_val, "name", None) or default_name, digest)
                    break
        if active is not None:
            slot_key, audio_bytes, audio_name, digest = active
            with st.spinner("Transcribing voice note..."):
                heard = voice.transcribe(audio_bytes, filename=audio_name)
            if heard:
                st.session_state[slot_key] = digest
                st.session_state["voice_transcript"] = heard
                st.session_state.pop("reply_result", None)
        transcript = st.text_area("What we heard", key="voice_transcript", height=160)
        sender = st.text_input("From (email or name)", "maya@larkhallcoffee.test", key="voice_sender")
        if not transcript.strip():
            return
        message = claims.message_from_text(transcript, sender, channel="voice")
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
    st.subheader("Claims", anchor=False)
    by_item = {r["item_id"]: r for r in result["items"]}
    if not result["claims"] and not result["unverified"]:
        st.info("No verified claims in this reply.")
    for n, c in enumerate(result["claims"]):
        r = by_item.get(c.get("item_id"))
        with st.container(border=True, key=f"card-claim-{n}"):
            if r:
                label = status_badge(r["status"])
            elif c.get("type") == "bank_detail_change":
                label = status_badge("held")
            else:
                label = '<span class="pill pill-none">no item</span>'
            item = db.get_item(r["item_id"]) if r else None
            number = num_badge(r["item_id"]) if r else ""
            on = f" on {esc(item_label(item))}" if item else ""
            st.markdown(f'<div class="card-head">{number} {label} <span>{esc(c["type"].replace("_", " "))}{on}</span></div>',
                        unsafe_allow_html=True)
            st.markdown(f"> {c['exact_quote']}")
            if r:
                st.markdown(f"*{r['reason']}*")
                if r.get("evidence_only"):
                    st.warning("Found inside a document: evidence only, it did not change the status.")
    for n, c in enumerate(result["unverified"]):
        reason = c.get("unverified_reason") or "Quote not found in message"
        with st.container(border=True, key=f"card-unverified-{n}"):
            st.markdown(
                f'<div style="opacity:0.55">'
                f'<div class="card-head"><span class="pill pill-none">unverified</span> '
                f'<span>{esc(c["type"].replace("_", " "))}</span></div>'
                f'<blockquote>{esc(c["exact_quote"])}</blockquote>'
                f'<div class="card-note">Ignored: {esc(reason)}</div>'
                f'</div>',
                unsafe_allow_html=True,
            )
    st.subheader("Items", anchor=False)
    for n, r in enumerate(result["items"]):
        item = db.get_item(r["item_id"]) or r
        warn = " ⚠️" if r.get("warning") else ""
        with st.container(border=True, key=f"card-item-{n}"):
            st.markdown(f'<div class="card-head">{num_badge(r["item_id"], small=True)} {status_badge(r["status"])} '
                        f'<span>{esc(item_label(item))}{warn}</span></div>', unsafe_allow_html=True)
            st.markdown(f'<div class="card-note">{esc(r["reason"])}</div>', unsafe_allow_html=True)
    sent = [r for r in result["items"] if r["status"] in ("conflicting", "held")]
    if sent:
        st.info(f"{len(sent)} conflicting/held item(s) sent to Fiona's page.")
    st.caption(f"{len(result['changes'])} status change(s) logged this run.")


def show_tom_page() -> None:
    page_header("This week's chase", "We ask with a guess, so clients answer in seconds",
                "The five bank lines our records can't explain, ranked by money at stake.")
    chase = items[:5]
    need_person = [it for it in items if level(it["confidence"]) == "low" or it["guess"] == "unknown"]
    s1, s2, s3 = st.columns(3)
    s1.markdown(stat("Items to chase", str(len(chase))), unsafe_allow_html=True)
    s2.markdown(stat("Money at stake", money(sum((abs(Decimal(str(it["amount"]))) for it in chase), Decimal(0)))),
                unsafe_allow_html=True)
    s3.markdown(stat("Need a person", str(len(need_person))), unsafe_allow_html=True)
    st.write("")
    for it in chase:
        with st.container(border=True, key=f"card-tom-{it['id']}"):
            c0, c1, c2, c3, c4 = st.columns([0.55, 1.2, 1.1, 2.4, 2.6], vertical_alignment="center")
            c0.markdown(num_badge(it["id"]), unsafe_allow_html=True)
            c1.markdown(f'<div class="field-label">Date</div><div class="field-value">{esc(it["date"])}</div>',
                        unsafe_allow_html=True)
            c2.markdown(f'<div class="field-label">Amount</div><div class="amount">{money(it["amount"])}</div>',
                        unsafe_allow_html=True)
            c3.markdown(f'<div class="field-label">Payee</div><div class="field-value">{esc(it["payee"])}</div>',
                        unsafe_allow_html=True)
            c4.markdown(f'<div class="field-label">Our guess</div><div class="field-value">{esc(it["guess"])}</div>'
                        f'<div style="margin-top:6px">{badge(it["confidence"])}</div>', unsafe_allow_html=True)
            with st.expander("Why we think this"):
                st.markdown(f"**{source_label(it)}:** {bank_row_text(it)}")
                st.markdown(f"**Source file:** `{it['source_file']}`")
                match = file_row(it["source_file"], it["bank_row"])
                if match:
                    st.markdown(f"**Matching row from file:** {match}")
                for ev in (it.get("evidence_json") or [])[1:]:
                    st.markdown(f"**Evidence:** `{ev.get('file')}` {where(ev)}: {ev.get('text', '')}")
                if it.get("reason"):
                    st.markdown(f"**Why open:** {it['reason']}")

    st.subheader("Message to the client", anchor=False)
    if "draft_text" not in st.session_state:
        st.session_state["draft_text"] = number_draft(load_draft(chase, real), chase)
    draft = st.text_area("Edit before sending", st.session_state["draft_text"], height=320)
    st.session_state["draft_text"] = draft
    if st.button("Approve and send", type="primary", icon=":material/send:"):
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
        c1, c2, _ = st.columns([1, 1, 2])
        c1.download_button("Download chaser.txt", sent_text, file_name="chaser.txt", width="stretch")
        c2.link_button("Open in email app", f"mailto:?subject={quote('Quick VAT queries')}&body={quote(sent_text)}",
                       width="stretch")


def show_fiona_page() -> None:
    page_header("Review", "Fiona: needs a person")
    st.markdown(f'<div class="secure-line">{LOCK_SVG}<span>Every answer is checked against Larkhall\'s records</span></div>',
                unsafe_allow_html=True)
    review = [it for it in items if level(it["confidence"]) == "low" or it["guess"] == "unknown"]
    if not review:
        st.info("Nothing needs a person right now.")
    for it in review:
        with st.container(border=True, key=f"card-fiona-{it['id']}"):
            st.markdown(f'<div class="card-head">{num_badge(it["id"])} <span class="amount">{money(it["amount"])}</span>'
                        f'<span>{esc(it["payee"])}</span>{badge(it["confidence"])}</div>', unsafe_allow_html=True)
            st.markdown(f"**{source_label(it)}:** {bank_row_text(it)}")
            found = it["guess"] if it["guess"] != "unknown" else "No matching document found"
            st.markdown(f"**What we found:** {found}")
            if it.get("reason"):
                st.markdown(f"*{it['reason']}*")
            st.markdown(f"**Question for Fiona:** Is it OK to ask the client: \"{it.get('question') or 'what was this for?'}\"")
            b1, b2, _ = st.columns([1, 1, 5])
            if b1.button("Approve", key=f"ok-{it['id']}", icon=":material/check:", width="stretch"):
                save_decision(it, "approved")
            if b2.button("Reject", key=f"no-{it['id']}", icon=":material/close:", width="stretch"):
                save_decision(it, "rejected")
            decision = st.session_state.get(f"d-{it['id']}")
            if decision == "approved":
                st.success("Approved: this question will go to the client. Saved to data/outbox/decisions.csv")
            elif decision == "rejected":
                st.error("Rejected: this item will not be chased. Saved to data/outbox/decisions.csv")
    show_reply_queue()


items, real, error = load_items()
ITEM_NUMBERS.update({str(it["id"]): n for n, it in enumerate(items, 1)})

PAGES = {
    "tom": st.Page(show_tom_page, title="Tom: this week's chase", icon=":material/outgoing_mail:",
                   default=True),
    "replies": st.Page(show_replies_page, title="Replies", icon=":material/forum:", url_path="replies"),
    "fiona": st.Page(show_fiona_page, title="Fiona: needs a person", icon=":material/person_search:",
                     url_path="fiona"),
}
current = st.navigation(list(PAGES.values()), position="hidden")

with st.sidebar:
    st.markdown(f'<div class="brand"><div class="brand-mark">{LOGO_SVG}</div>'
                '<div><div class="brand-name">Callback</div><div class="brand-sub">Keane &amp; Keith · Larkhall</div>'
                '</div></div><div class="nav-label">Workspace</div>', unsafe_allow_html=True)
    for name, page in PAGES.items():
        active = page.url_path == current.url_path
        with st.container(key="nav-active" if active else f"nav-{name}"):
            st.page_link(page, width="stretch")
    with st.container(key="sidebar-actions"):
        a1, a2 = st.columns(2)
        if a1.button("Load demo", icon=":material/play_arrow:", width="stretch"):
            load_items.clear()
            load_draft.clear()
            st.session_state.pop("draft_text", None)
            st.rerun()
        if a2.button("Reset", icon=":material/restart_alt:", width="stretch"):
            load_items.clear()
            load_draft.clear()
            st.session_state.clear()
            st.rerun()
        st.markdown('<div class="sidebar-foot">Open quarter: Sep to Nov 2026</div>', unsafe_allow_html=True)

if not real:
    st.warning(f"Pipeline unavailable ({error}): showing 5 SAMPLE items.")
current.run()
