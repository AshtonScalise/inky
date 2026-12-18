import copy

import pytest

from app.config import Settings
from app.webhooks import sign, verify
from tests.conftest import TEST_SECRET, load_fixtures


def test_sign_and_verify_roundtrip():
    body = {"b": 1, "a": {"text": "Grüße, Воt"}}
    assert verify(body, sign(body, TEST_SECRET), TEST_SECRET)


def test_tampered_body_fails():
    body = {"trigger": "transcript.update", "data": {"text": "hello"}}
    sig = sign(body, TEST_SECRET)
    tampered = copy.deepcopy(body)
    tampered["data"]["text"] = "goodbye"
    assert not verify(tampered, sig, TEST_SECRET)


def test_missing_signature_or_secret_fails():
    body = {"x": 1}
    assert not verify(body, None, TEST_SECRET)
    assert not verify(body, sign(body, TEST_SECRET), b"")


def test_real_attendee_signatures_verify():
    """The captured webhooks were signed by the local Attendee; check our scheme matches theirs exactly."""
    secret = Settings.load().webhook_secret
    if not secret:
        pytest.skip("ATTENDEE_WEBHOOK_SECRET not set in inky/.env")
    # anonymised fixtures lost their signature; the untouched ones still carry Attendee's real one
    signed = [f for f in load_fixtures() if "X-Webhook-Signature" in f["headers"]]
    assert len(signed) >= 5, "expected some untouched, Attendee-signed fixtures"
    for f in signed:
        assert verify(f["body"], f["headers"]["X-Webhook-Signature"], secret), f["body"].get("trigger")


def test_non_ascii_signature_header_is_rejected_not_crashing():
    assert not verify({"a": 1}, "sig\u00e9\u2603", TEST_SECRET)
