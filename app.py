"""Streamlit app (placeholder). Run: streamlit run app.py"""

from __future__ import annotations

import streamlit as st
from dotenv import load_dotenv

import db
import pipeline

load_dotenv()
db.init_db()

st.set_page_config(page_title="AlfrdHack", layout="wide")
st.title("Keane & Keith: Larkhall Q3 (Sep to Nov 2026)")
st.caption("Placeholder page. Gap analysis is a baseline heuristic.")

if st.button("Run gap analysis"):
    db.bulk_upsert_items(pipeline.run_gap_analysis())

items = db.list_items()
if items:
    st.dataframe(
        [{k: (str(v) if k in ("amount", "confidence") else v) for k, v in i.items() if k != "evidence_json"} for i in items],
        width="stretch",
    )
    st.subheader("Draft chaser")
    st.code(pipeline.draft_chaser([i for i in items if i["status"] == "open"]), language=None)
else:
    st.info("No items yet. Click 'Run gap analysis'.")
