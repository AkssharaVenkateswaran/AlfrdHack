"""Tests for ElevenLabs voice support, caching, graceful hiding, and safety rules."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

import claims
import db
import rules
import voice


@pytest.fixture(autouse=True)
def clean_voice_state(monkeypatch, tmp_path):
    """Isolate env, TTS cache, and SQLite DB for every test."""
    voice.clear_cache()
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    monkeypatch.delenv("ELEVENLABS_VOICE_ID", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("ALFRD_DB_PATH", str(tmp_path / "voice_test.db"))
    db.init_db()
    yield
    voice.clear_cache()


def _mock_response(status_code: int = 200, json_data: dict | None = None, content: bytes = b"") -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.content = content
    resp.json.return_value = json_data if json_data is not None else {}
    return resp


# --- API key lookup & configuration ---------------------------------------------------------------

def test_api_key_reads_env_and_st_secrets(monkeypatch):
    assert voice.is_configured() is False
    assert voice.get_api_key() == ""

    fake_st = MagicMock()
    fake_st.secrets = {"ELEVENLABS_API_KEY": "sk_from_secrets"}
    with patch.dict("sys.modules", {"streamlit": fake_st}):
        assert voice.get_api_key() == "sk_from_secrets"
        assert voice.is_configured() is True

    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_from_env")
    assert voice.get_api_key() == "sk_from_env"
    assert voice.is_configured() is True


# --- transcribe() ---------------------------------------------------------------------------------

def test_transcribe_bytes_calls_elevenlabs_stt(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_test_key")
    mock_resp = _mock_response(200, json_data={"text": "Yes, that was postage for customer orders."})

    with patch("voice.requests.post", return_value=mock_resp) as mock_post:
        text = voice.transcribe(b"RIFFfakewavbytes", filename="maya.wav", show_error=False)

    assert text == "Yes, that was postage for customer orders."
    assert voice.get_last_error() is None
    mock_post.assert_called_once()
    url = mock_post.call_args.args[0]
    kwargs = mock_post.call_args.kwargs
    assert url == "https://api.elevenlabs.io/v1/speech-to-text"
    assert kwargs["headers"]["xi-api-key"] == "sk_test_key"
    assert kwargs["data"]["model_id"] == voice.DEFAULT_STT_MODEL
    assert kwargs["files"]["file"] == ("maya.wav", b"RIFFfakewavbytes")


def test_transcribe_file_path(monkeypatch, tmp_path):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_test_key")
    audio_file = tmp_path / "note.mp3"
    audio_file.write_bytes(b"ID3fakemp3")
    mock_resp = _mock_response(200, json_data={"text": "The £300 was cash float for the market stall."})

    with patch("voice.requests.post", return_value=mock_resp) as mock_post:
        text = voice.transcribe(audio_file, show_error=False)

    assert text == "The £300 was cash float for the market stall."
    assert mock_post.call_args.kwargs["files"]["file"] == ("note.mp3", b"ID3fakemp3")


def test_transcribe_failures_return_empty_and_friendly_error(monkeypatch, tmp_path):
    # Missing API key
    assert voice.transcribe(b"audio", show_error=False) == ""
    assert voice.get_last_error() is not None

    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_test_key")

    # Missing file
    assert voice.transcribe(tmp_path / "does_not_exist.wav", show_error=False) == ""
    assert "couldn't find" in (voice.get_last_error() or "").lower()

    # Empty audio bytes
    assert voice.transcribe(b"", show_error=False) == ""
    assert "empty" in (voice.get_last_error() or "").lower()

    # HTTP 500 error
    with patch("voice.requests.post", return_value=_mock_response(500)):
        assert voice.transcribe(b"audio", show_error=False) == ""
        assert voice.get_last_error() is not None

    # Network error
    with patch("voice.requests.post", side_effect=requests.ConnectionError("offline")):
        assert voice.transcribe(b"audio", show_error=False) == ""
        assert voice.get_last_error() is not None


# --- speak() --------------------------------------------------------------------------------------

def test_speak_returns_mp3_bytes_and_caches_by_text(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_test_key")
    fake_mp3 = b"\xff\xfb\x90\x00fake-mp3-audio"
    mock_resp = _mock_response(200, content=fake_mp3)

    with patch("voice.requests.post", return_value=mock_resp) as mock_post:
        first = voice.speak("Held because bank details changed.")
        second = voice.speak("Held because bank details changed.")
        third = voice.speak("A different sentence.")

    assert first == fake_mp3
    assert second == fake_mp3
    assert third == fake_mp3
    # Same sentence was cached -> only 2 API calls total
    assert mock_post.call_count == 2
    first_url = mock_post.call_args_list[0].args[0]
    first_kwargs = mock_post.call_args_list[0].kwargs
    assert first_url == f"https://api.elevenlabs.io/v1/text-to-speech/{voice.DEFAULT_VOICE_ID}"
    assert first_kwargs["params"]["output_format"] == "mp3_44100_128"
    assert first_kwargs["headers"]["xi-api-key"] == "sk_test_key"
    assert first_kwargs["json"]["text"] == "Held because bank details changed."


def test_speak_failures_return_none_and_do_not_cache(monkeypatch):
    # No API key
    assert voice.speak("Hello Fiona") is None

    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_test_key")
    assert voice.speak("   ") is None

    # First call fails, second call succeeds -> failure was NOT cached
    fail_resp = _mock_response(503, content=b"")
    ok_resp = _mock_response(200, content=b"mp3-ok")
    with patch("voice.requests.post", side_effect=[fail_resp, ok_resp]) as mock_post:
        assert voice.speak("Retry me") is None
        assert voice.speak("Retry me") == b"mp3-ok"
        assert mock_post.call_count == 2

    # Network exception never crashes
    with patch("voice.requests.post", side_effect=requests.Timeout("timed out")):
        assert voice.speak("Timeout sentence") is None


# --- Fiona speech text ----------------------------------------------------------------------------

def test_fiona_speech_text_explains_reason_and_asks_one_question():
    held_item = {
        "id": "flag-123",
        "status": "held",
        "payee": "billing@bluebeII-roasters.test",
        "amount": Decimal("0"),
        "reason": "Bank detail change: sort code 40-12-34",
    }
    text = voice.fiona_speech_text(held_item)
    assert "Held" in text
    assert "Bank detail change: sort code 40-12-34" in text
    assert "Question for Fiona:" in text

    conflicting_item = {
        "id": "item-99",
        "status": "conflicting",
        "payee": "BARISTA SUPPLY",
        "amount": Decimal("-126.00"),
        "reason": "Client said personal but invoice names Larkhall",
    }
    conflict_text = voice.fiona_speech_text(conflicting_item)
    assert "Conflicting" in conflict_text
    assert "BARISTA SUPPLY" in conflict_text
    assert "£126.00" in conflict_text
    assert "Client said personal but invoice names Larkhall" in conflict_text
    assert "Question for Fiona:" in conflict_text


# --- Safety rules for voice replies (channel="voice") ---------------------------------------------

def _seed_item(item_id: str, **overrides) -> dict:
    item = {
        "id": item_id,
        "date": "2026-10-14",
        "amount": Decimal("-18.50"),
        "payee": "ROYAL MAIL",
        "guess": "postage for customer orders",
        "confidence": Decimal("0.9"),
        "status": "open",
        "rank": 1,
        "reason": "Unexplained bank line",
        "question": "Was the £18.50 Royal Mail payment postage for customer orders?",
        "evidence_json": [{"file": "bank.csv", "row": 10, "text": "2026-10-14 ROYAL MAIL -18.50"}],
    }
    item.update(overrides)
    db.upsert_item(item)
    return db.get_item(item_id)


def test_spoken_yes_confirms_guess_on_open_item_and_quotes_match_transcript():
    _seed_item("item-royal-mail")
    transcript = "Yes, the £18.50 Royal Mail was postage for customer orders."
    msg = claims.message_from_text(transcript, "maya@larkhallcoffee.test", channel="voice")
    assert msg["channel"] == "voice"

    result = rules.process_reply(msg)
    assert result["message"]["channel"] == "voice"
    assert db.get_item("item-royal-mail")["status"] == "cleared"
    assert result["claims"]
    for c in result["claims"]:
        assert claims.find_quote(c["exact_quote"], transcript) is not None


def test_spoken_yes_can_never_release_a_held_item():
    _seed_item("item-held-1", status="held", reason="Held for Fiona to verify")
    transcript = "Yes, the £18.50 Royal Mail is fine, please release and clear it."
    msg = claims.message_from_text(transcript, "maya@larkhallcoffee.test", channel="voice")

    rules.process_reply(msg)
    assert db.get_item("item-held-1")["status"] == "held"


def test_spoken_yes_can_never_approve_a_payment_detail_change():
    _seed_item("item-supplier-1", payee="BLUEBELL ROASTERS", amount=Decimal("-450.00"),
               guess="green coffee beans")
    transcript = "Yes, please update our bank details for the £450.00 Bluebell Roasters payment to sort code 40-12-34."
    msg = claims.message_from_text(transcript, "maya@larkhallcoffee.test", channel="voice")

    result = rules.process_reply(msg)
    bank_flags = [f for f in result["flags"] if f["kind"] == "bank_detail_change"]
    assert bank_flags
    assert db.get_item("item-supplier-1")["status"] == "held"
    assert db.get_item(bank_flags[0]["item_id"])["status"] == "held"

    # A second voice note saying "yes" still cannot release it
    confirm_msg = claims.message_from_text(
        "Yes, confirmed, £450.00 Bluebell Roasters bank change is approved.",
        "maya@larkhallcoffee.test",
        channel="voice",
    )
    rules.process_reply(confirm_msg)
    assert db.get_item("item-supplier-1")["status"] == "held"

    # Only a named person (Fiona) can release it
    rules.resolve_item("item-supplier-1", "cleared", "Fiona", "Verified by phone")
    assert db.get_item("item-supplier-1")["status"] == "cleared"


# --- Graceful UI hiding when ELEVENLABS_API_KEY is unset vs set -----------------------------------

def test_streamlit_ui_hides_and_shows_voice_controls(monkeypatch):
    from streamlit.testing.v1 import AppTest

    _seed_item("item-fiona-held", status="held", reason="Bank detail change requires confirmation")

    def _render_replies():
        import app
        app.show_replies_page()

    def _render_fiona_queue():
        import app
        app.show_reply_queue()

    # 1. Without API key: Replies has no "Voice note", Fiona has no "Read aloud"
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    at_replies_off = AppTest.from_function(_render_replies).run(timeout=30)
    assert not at_replies_off.exception
    assert "Voice note" not in at_replies_off.radio[0].options

    at_fiona_off = AppTest.from_function(_render_fiona_queue).run(timeout=30)
    assert not at_fiona_off.exception
    assert not any(b.label == "Read aloud" for b in at_fiona_off.button)

    # 2. With API key: Replies offers "Voice note" + "What we heard", Fiona shows "Read aloud"
    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_test_key")
    at_replies_on = AppTest.from_function(_render_replies).run(timeout=30)
    assert not at_replies_on.exception
    assert "Voice note" in at_replies_on.radio[0].options
    at_replies_on.radio[0].set_value("Voice note").run(timeout=30)
    assert not at_replies_on.exception
    assert any(ta.label == "What we heard" for ta in at_replies_on.text_area)

    with patch("voice.requests.post", return_value=_mock_response(200, content=b"fake-mp3")) as mock_post:
        at_fiona_on = AppTest.from_function(_render_fiona_queue).run(timeout=30)
        assert not at_fiona_on.exception
        read_btn = at_fiona_on.button(key="speak-item-fiona-held")
        read_btn.click().run(timeout=30)
        assert not at_fiona_on.exception
        mock_post.assert_called_once()
        assert at_fiona_on.session_state["audio-item-fiona-held"] == b"fake-mp3"


# --- Spoken amount normalisation, normalised quotes, and full voice transcript --------------------

def test_normalise_spoken_amounts_and_quote_matching():
    raw = (
        "Hi, the two eighty five pound to Royal Mail was postage for our online orders. "
        "The three hundred pound cash was for the market stall float."
    )
    norm = claims.normalise_spoken_amounts(raw)
    assert "£285.00" in norm
    assert "£300.00" in norm
    assert claims.amounts_in(raw) == [Decimal("285.00"), Decimal("300.00")]

    # Quote matching tolerates case, punctuation, and spoken numbers vs £ amounts
    assert claims.find_quote("the £285.00 to royal mail was postage for our online orders", raw) is not None
    assert claims.find_quote("the £300 cash was for the market stall float", raw) is not None
    # Reworded / paraphrased quote is still rejected
    assert claims.find_quote("Royal Mail payment was definitely business postage", raw) is None


def test_voice_transcript_royal_mail_atm_and_new_bank_account():
    import pipeline

    pipeline.run_gap_analysis()
    all_items = db.list_items()
    atm_item = next(i for i in all_items if i["id"] == "lar-bank-202611-0031")
    royal_mail_item = next(i for i in all_items if i["id"] == "lar-card-Thameside_Card_2026-11-20-1-35")

    transcript = (
        "Hi, the two eighty five pound to Royal Mail was postage for our online orders. "
        "The three hundred pound cash was for the market stall float. "
        "Oh, and please use our new bank account from now on."
    )
    msg = claims.message_from_text(transcript, "maya@larkhallcoffee.test", channel="voice")
    result = rules.process_reply(msg)

    assert not result["unverified"]
    by_type = [(c["item_id"], c["type"]) for c in result["claims"]]
    assert (royal_mail_item["id"], "explanation") in by_type
    assert (atm_item["id"], "explanation") in by_type

    bank_claims = [c for c in result["claims"] if c["type"] == "bank_detail_change"]
    assert len(bank_claims) == 1
    assert bank_claims[0].get("status") == "held"
    assert bank_claims[0]["item_id"].startswith("flag-")

    held_bank_items = [
        r for r in result["items"]
        if r["status"] == "held" and (r.get("flag") or {}).get("kind") == "bank_detail_change"
    ]
    assert len(held_bank_items) == 1
    assert any(i["id"] == held_bank_items[0]["item_id"] and i["status"] == "held" for i in rules.review_queue())
