import base64
import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.chat_format import comparable
from app.config import Settings
from app.main import create_app
from app.providers.base import CreatedBot, ProviderUtterance
from app.store import Store
from app.webhooks import sign

FIXTURES = Path(__file__).parent / "fixtures" / "webhooks"
FIXTURE_BOT_ID = "bot_VrG7BkPMTd0UeX1p"
TEST_SECRET = b"inky-test-secret-0123456789abcdef"
TEAMS_URL = "https://teams.live.com/meet/1234567890123?p=x"
LOCAL = ("127.0.0.1", 50000)    # the API only serves this machine unless INKY_API_TOKEN is set...
LOCAL_URL = "http://localhost"  # ...and only when addressed as localhost (DNS-rebinding guard)
SAM = "8:guest:sam"


def load_fixtures() -> list[dict]:
    """Real Attendee webhooks captured in Phase 1, in arrival order: [{'headers', 'body', ...}]."""
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(FIXTURES.glob("*.json"))]


def fixture_body(trigger: str, key: str | None = None, **data) -> dict:
    """A copy of the first captured webhook with this trigger, with a new idempotency key and data overrides."""
    body = copy.deepcopy(next(f["body"] for f in load_fixtures() if f["body"]["trigger"] == trigger))
    if key:
        body["idempotency_key"] = key
    body["data"].update(data)
    return body


class FakeProvider:
    name = "attendee"

    def __init__(self, bot_id: str = FIXTURE_BOT_ID):
        self.bot_id = bot_id
        self.sent: list[str] = []
        self.sent_raw: list[str] = []
        self.transcript: list[ProviderUtterance] = []
        self.left = False

    def create_bot(self, meeting_url, bot_name, webhook_url):
        self.created = (meeting_url, bot_name, webhook_url)
        return CreatedBot(bot_id=self.bot_id, state="joining")

    def get_transcript(self, bot_id):
        return list(self.transcript)

    def send_chat(self, bot_id, message):
        # `sent` is what people read (tags and line breaks flattened), `sent_raw` exactly what the platform got
        self.sent_raw.append(message)
        self.sent.append(comparable(message))

    def leave(self, bot_id):
        self.left = True


@pytest.fixture
def provider():
    return FakeProvider()


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


def make_app(store, provider, agent=None, **settings):
    settings.setdefault("join_message", "")  # most tests count chat messages; the join notice has its own tests
    settings = Settings(webhook_secret_b64=base64.b64encode(TEST_SECRET).decode(), adk_url="", **settings)
    return create_app(settings=settings, store=store, provider=provider, run_reconciler=False, agent=agent)


def local_client(app, **kw) -> TestClient:
    return TestClient(app, **{"client": LOCAL, "base_url": LOCAL_URL, **kw})


@pytest.fixture
def client(store, provider):
    with local_client(make_app(store, provider)) as c:
        yield c


def flushed(client):
    """Wait for chat sends and agent runs queued by the wake service."""
    client.app.state.wake.flush(5)
    return client


def post_webhook(client, body: dict, secret: bytes = TEST_SECRET):
    return client.post("/webhooks/attendee", json=body, headers={"X-Webhook-Signature": sign(body, secret)})


def start_meeting(client) -> str:
    """Send the (fake) bot into a meeting; the meeting is active ("joining") from then on."""
    r = client.post("/meetings", json={"meeting_url": TEAMS_URL})
    assert r.status_code == 201, r.text
    assert r.json()["meeting_id"] == FIXTURE_BOT_ID
    return FIXTURE_BOT_ID


def caption(client, n: int, text: str, ts_ms: int, speaker_id: str = SAM, name: str = "Sam") -> str:
    body = fixture_body("transcript.update", f"test-{n}", speaker_name=name, speaker_uuid=speaker_id,
                        timestamp_ms=ts_ms, transcription={"transcript": text})
    r = post_webhook(client, body)
    assert r.status_code == 200, r.text
    return r.json()["outcome"]
