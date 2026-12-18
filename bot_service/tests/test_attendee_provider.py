"""The Attendee request we build for each platform (Teams, Google Meet, Zoom)."""
import base64
import json

import httpx
import pytest

from app.providers.attendee import AttendeeProvider, platform_from_url


@pytest.mark.parametrize("url,platform", [
    ("https://teams.live.com/meet/1234567890123?p=x", "teams"),
    ("https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc/0", "teams"),
    ("https://meet.google.com/abc-defg-hij", "google_meet"),
    ("https://us05web.zoom.us/j/123456789?pwd=x", "zoom"),
    ("https://zoom.us/j/123", "zoom"),
    ("meet.google.com/abc-defg-hij", "google_meet"),
    ("https://example.com/meet", None),
    ("https://notzoom.us.evil.com/j/1", None),
])
def test_platform_from_url(url, platform):
    assert platform_from_url(url) == platform


def created_body(url: str, image: bytes | None = None) -> dict:
    seen = {}

    def handler(request: httpx.Request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(201, json={"id": "bot_1", "state": "joining"})

    client = httpx.Client(base_url="http://attendee/api/v1", transport=httpx.MockTransport(handler))
    AttendeeProvider("http://attendee", "k", client=client, bot_image_png=image).create_bot(url, "Inky", "http://hook")
    return seen["body"]


def test_caption_settings_per_platform():
    cc = lambda url: created_body(url)["transcription_settings"]["meeting_closed_captions"]  # noqa: E731
    assert cc("https://teams.live.com/meet/1") == {"teams_language": "en-us"}
    assert cc("https://meet.google.com/abc-defg-hij") == {"google_meet_language": "en-US",
                                                          "merge_consecutive_captions": True}
    assert cc("https://zoom.us/j/123") == {"zoom_language": "English"}
    assert "transcription_settings" not in created_body("https://example.com/x")


def test_bot_image_sent_when_configured():
    png = b"\x89PNG\r\n\x1a\nfake"
    body = created_body("https://teams.live.com/meet/1", image=png)
    assert body["bot_image"] == {"type": "image/png", "data": base64.b64encode(png).decode()}
    assert "bot_image" not in created_body("https://teams.live.com/meet/1")
