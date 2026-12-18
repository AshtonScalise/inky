"""What Inky needs from a meeting backend. Attendee implements it today; a Playwright scraper or a
Microsoft Graph media bot could implement it later without touching the rest of the service."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class ProviderError(Exception):
    def __init__(self, status: int, detail):
        super().__init__(f"provider error {status}: {detail}")
        self.status = status
        self.detail = detail


@dataclass
class CreatedBot:
    bot_id: str
    state: str


@dataclass
class ProviderUtterance:
    speaker_name: str | None
    speaker_id: str
    speaker_is_host: bool | None
    timestamp_ms: int
    duration_ms: int | None
    text: str


class MeetingProvider(Protocol):
    name: str

    def create_bot(self, meeting_url: str, bot_name: str, webhook_url: str) -> CreatedBot: ...
    def get_transcript(self, bot_id: str) -> list[ProviderUtterance]: ...
    def send_chat(self, bot_id: str, message: str) -> None: ...
    def leave(self, bot_id: str) -> None: ...
