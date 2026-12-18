"""Attendee (https://github.com/attendee-labs/attendee) REST client."""
from __future__ import annotations

import base64
from urllib.parse import urlparse

import httpx

from .base import CreatedBot, ProviderError, ProviderUtterance

WEBHOOK_TRIGGERS = [
    "bot.state_change",
    "transcript.update",
    "chat_messages.update",
    "participant_events.join_leave",
]


def platform_from_url(url: str) -> str | None:
    """'teams' | 'google_meet' | 'zoom' | None, from a meeting join link."""
    host = urlparse(url if "://" in url else f"https://{url}").hostname or ""
    if host.endswith(("teams.microsoft.com", "teams.live.com")):
        return "teams"
    if host == "meet.google.com":
        return "google_meet"
    if host == "zoom.us" or host.endswith(".zoom.us") or host.endswith("zoomgov.com"):
        return "zoom"
    return None


# Free transcript from each platform's own closed captions (English for now; Phase 9 can make this a setting).
CAPTION_SETTINGS = {
    "teams": {"teams_language": "en-us"},
    # Meet captions can stop mid-sentence; merging keeps "Hey Inky, ..." and its question on one line
    "google_meet": {"google_meet_language": "en-US", "merge_consecutive_captions": True},
    "zoom": {"zoom_language": "English"},
}


# When the bot leaves on its own (Attendee's defaults, made explicit): alone in the meeting for a minute, or left
# waiting in the lobby for 10 minutes. Attendee's silence rule (leave after 10 quiet minutes) also stays on.
AUTO_LEAVE = {"only_participant_in_meeting_timeout_seconds": 60, "waiting_room_timeout_seconds": 600}


def parse_utterance(data: dict) -> ProviderUtterance:
    """Turn Attendee's transcript item (webhook `data` or API list item) into a ProviderUtterance."""
    return ProviderUtterance(
        speaker_name=data.get("speaker_name"),
        speaker_id=data.get("speaker_uuid") or data.get("speaker_name") or "unknown",
        speaker_is_host=data.get("speaker_is_host"),
        timestamp_ms=int(data["timestamp_ms"]),
        duration_ms=data.get("duration_ms"),
        text=((data.get("transcription") or {}).get("transcript") or "").strip(),
    )


class AttendeeProvider:
    name = "attendee"

    def __init__(self, base_url: str, api_key: str, client: httpx.Client | None = None, bot_image_png: bytes | None = None):
        # shown as the bot's camera feed (guests can't have a real profile picture in Teams)
        self._bot_image_b64 = base64.b64encode(bot_image_png).decode() if bot_image_png else None
        self._client = client or httpx.Client(
            base_url=base_url.rstrip("/") + "/api/v1",
            headers={"Authorization": f"Token {api_key}", "Content-Type": "application/json"},
            timeout=30,
        )

    def _call(self, method: str, path: str, json: dict | None = None):
        try:
            resp = self._client.request(method, path, json=json)
        except httpx.HTTPError as exc:  # Attendee down / timed out: report it like any other provider failure
            raise ProviderError(0, f"Attendee unreachable: {type(exc).__name__}: {exc}") from exc
        if resp.status_code >= 400:
            try:
                detail = resp.json()
            except ValueError:
                detail = resp.text[:500]
            raise ProviderError(resp.status_code, detail)
        return resp.json() if resp.content else None

    def create_bot(self, meeting_url: str, bot_name: str, webhook_url: str) -> CreatedBot:
        body = {
            "meeting_url": meeting_url,
            "bot_name": bot_name,
            "recording_settings": {"format": "none"},
            "webhooks": [{"url": webhook_url, "triggers": WEBHOOK_TRIGGERS}],
            "automatic_leave_settings": AUTO_LEAVE,
        }
        platform = platform_from_url(meeting_url)
        if platform in CAPTION_SETTINGS:
            body["transcription_settings"] = {"meeting_closed_captions": dict(CAPTION_SETTINGS[platform])}
        if self._bot_image_b64:
            body["bot_image"] = {"type": "image/png", "data": self._bot_image_b64}
        data = self._call("POST", "/bots", body)
        return CreatedBot(bot_id=data["id"], state=data.get("state", "joining"))

    def get_transcript(self, bot_id: str) -> list[ProviderUtterance]:
        items = self._call("GET", f"/bots/{bot_id}/transcript") or []
        return [parse_utterance(i) for i in items if i.get("timestamp_ms") is not None]

    def send_chat(self, bot_id: str, message: str) -> None:
        self._call("POST", f"/bots/{bot_id}/send_chat_message", {"to": "everyone", "message": message})

    def leave(self, bot_id: str) -> None:
        self._call("POST", f"/bots/{bot_id}/leave")
