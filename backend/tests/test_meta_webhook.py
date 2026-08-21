"""Smoke tests for the Meta webhook. No keys, no DB, no network.

These cover the pure parsing/validation logic: which events carry a customer
message, which are noise to ignore, and the X-Hub-Signature-256 handshake. The
delivery side (Graph API calls) is exercised only when a real token exists.
"""

import hashlib
import hmac

from app.meta import webhook as webhook_module


def test_parse_event_extracts_text_and_session():
    event = {
        "sender": {"id": "12345"},
        "recipient": {"id": "PAGE"},
        "message": {"mid": "m1", "text": "  how much for a 65 inch tv?  "},
    }
    assert webhook_module.parse_event(event) == ("12345", "how much for a 65 inch tv?")


def test_parse_event_uses_postback_payload():
    event = {"sender": {"id": "99"}, "postback": {"payload": "GET_STARTED"}}
    assert webhook_module.parse_event(event) == ("99", "GET_STARTED")


def test_parse_event_ignores_echoes():
    event = {"sender": {"id": "12345"}, "message": {"is_echo": True, "text": "hi"}}
    assert webhook_module.parse_event(event) is None


def test_parse_event_ignores_read_and_delivery():
    assert webhook_module.parse_event({"sender": {"id": "1"}, "read": {"mid": "m1"}}) is None
    assert webhook_module.parse_event({"sender": {"id": "1"}, "delivery": {"mids": ["m1"]}}) is None


def test_parse_event_ignores_senderless_and_textless():
    assert webhook_module.parse_event({"message": {"text": "hi"}}) is None
    assert webhook_module.parse_event({"sender": {"id": "1"}, "message": {"mid": "m1"}}) is None


def test_parse_event_ignores_blank_text():
    event = {"sender": {"id": "1"}, "message": {"text": "   "}}
    assert webhook_module.parse_event(event) is None


def test_signature_validation(monkeypatch):
    monkeypatch.setattr(webhook_module.settings, "meta_app_secret", "secret")
    body = b'{"object":"page"}'
    sig = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()

    assert webhook_module.validate_signature(body, sig)
    assert not webhook_module.validate_signature(body, "sha256=deadbeef")
    assert not webhook_module.validate_signature(body, None)


def test_signature_skipped_when_secret_unset(monkeypatch):
    monkeypatch.setattr(webhook_module.settings, "meta_app_secret", "")
    assert webhook_module.validate_signature(b"anything", None)


def test_payload_from_body_rejects_non_json():
    assert webhook_module.payload_from_body(b"not json") is None
    assert webhook_module.payload_from_body(b'{"object": "page"}') == {"object": "page"}
