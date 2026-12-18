"""Failure paths: crashing agents, cancellation, shutdown, chat echo matching, webhook retries, API access."""
import threading
import time

import httpx
import pytest

from app.agent_client import AgentAnswer
from app.config import _read_env_file
from app.main import host_name
from app.providers.attendee import AttendeeProvider
from app.wake.detector import WakeRequest
from app.wake.service import SORRY_TEXT, WakeService
from app.webhooks import SentChatTracker, apply_webhook
from tests.conftest import (FIXTURE_BOT_ID, SAM, FakeProvider, fixture_body, local_client, make_app, post_webhook,
                            start_meeting)


class ScriptedAgent:
    """AgentBackend stand-in: answers, raises, or blocks until released."""

    def __init__(self, result=None, gate: threading.Event | None = None):
        self.result = result if result is not None else AgentAnswer("ok", [], 0.1)
        self.gate = gate
        self.asked: list[str] = []
        self.forgotten: list[str] = []

    def ask(self, meeting_id, text, state=None):
        self.asked.append(meeting_id)
        if self.gate:
            self.gate.wait(5)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result

    def forget(self, meeting_id):
        self.forgotten.append(meeting_id)

    def healthy(self):
        return True


def joined(store, mid="m1"):
    store.create_meeting(mid, "attendee", FIXTURE_BOT_ID, "https://teams.example/x", "Inky", "joined_recording")
    return mid


def request(mid="m1", speaker_id=SAM) -> WakeRequest:
    return WakeRequest(meeting_id=mid, speaker_id=speaker_id, speaker_name="Sam Lee", kind="trailing",
                       question="Is that right?", wake_timestamp_ms=1_000_000)


# ---------- wake service ----------

def test_unexpected_agent_exception_marks_failed_and_apologises(store):
    provider = FakeProvider()
    mid = joined(store)
    svc = WakeService(store, provider, SentChatTracker(), agent=ScriptedAgent(RuntimeError("boom")))
    svc.handle([request(mid)])
    svc.flush(5)
    (req,) = store.requests(mid)
    assert req["status"] == "failed" and "boom" in req["answer"]
    assert provider.sent[-1] == SORRY_TEXT


def test_request_cancelled_while_queued_is_never_sent_to_agent(store):
    mid = joined(store)
    gate = threading.Event()
    agent = ScriptedAgent(gate=gate)
    svc = WakeService(store, FakeProvider(), SentChatTracker(), agent=agent, agent_workers=1)
    svc.handle([request(mid, "8:guest:first")])     # occupies the only worker
    svc.handle([request(mid, SAM)])                 # queued behind it
    time.sleep(0.2)
    assert store.cancel_requests(mid, SAM) == 1
    gate.set()
    svc.flush(5)
    assert len(agent.asked) == 1
    assert {r["speaker_id"]: r["status"] for r in store.requests(mid)} == {"8:guest:first": "answered", SAM: "cancelled"}


def test_no_apology_after_cancel(store):
    provider = FakeProvider()
    mid = joined(store)
    gate = threading.Event()
    svc = WakeService(store, provider, SentChatTracker(), agent=ScriptedAgent(RuntimeError("late"), gate=gate))
    svc.handle([request(mid)])
    time.sleep(0.2)
    store.cancel_requests(mid, SAM)
    gate.set()
    svc.flush(5)
    assert SORRY_TEXT not in provider.sent


def test_shutdown_marks_unfinished_requests_failed(store):
    mid = joined(store)
    gate = threading.Event()
    svc = WakeService(store, FakeProvider(), SentChatTracker(), agent=ScriptedAgent(gate=gate))
    svc.handle([request(mid)])
    svc.shutdown(timeout=0.3)   # agent still blocked
    assert store.requests(mid)[0]["status"] == "failed"
    gate.set()


def test_startup_fails_requests_left_over_from_a_crash(store, provider):
    mid = joined(store)
    store.update_request(store.add_request(mid, "Sam", SAM, "trailing", "q?", 1, []), "running")
    with local_client(make_app(store, provider)):
        pass
    assert store.requests(mid)[0]["status"] == "failed"


def test_failed_send_is_not_remembered_as_ours(store):
    class Broken(FakeProvider):
        def send_chat(self, bot_id, message):
            raise RuntimeError("platform down")

    mid = joined(store)
    sent = SentChatTracker()
    svc = WakeService(store, Broken(), sent)
    svc._say(mid, "Yes?")
    svc.flush(5)
    assert not sent.claim(mid, "Yes?")   # a human typing "Yes?" later must not be mistaken for the bot


def test_tick_and_feed_from_many_threads(store):
    mid = joined(store)
    svc = WakeService(store, FakeProvider(), SentChatTracker())
    meeting = store.get_meeting(mid)
    errors = []

    def run(fn):
        try:
            fn()
        except Exception as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    def feeder(n):
        for i in range(200):
            svc.on_utterance(meeting, f"8:guest:{n}", f"P{n}", f"line {i} about nothing", 1_000_000 + i, time.time())

    def ticker():
        for _ in range(400):
            svc.tick()

    threads = [threading.Thread(target=run, args=(lambda n=n: feeder(n),)) for n in range(4)]
    threads.append(threading.Thread(target=run, args=(ticker,)))
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert not errors


def test_meeting_end_forgets_detector_and_agent_session(store):
    agent = ScriptedAgent()
    mid = joined(store)
    svc = WakeService(store, FakeProvider(), SentChatTracker(), agent=agent)
    svc.on_utterance(store.get_meeting(mid), SAM, "Sam", "hello", 1_000_000, time.time())
    assert mid in svc._detectors
    apply_webhook(store, fixture_body("bot.state_change", "end-1", new_state="ended"), SentChatTracker(), svc)
    assert mid not in svc._detectors and agent.forgotten == [mid]


# ---------- sent-chat tracker ----------

def test_sent_chat_entries_expire():
    clock = [0.0]
    t = SentChatTracker(ttl_s=60, clock=lambda: clock[0])
    t.remember("m", "Yes?")
    clock[0] = 61
    assert not t.claim("m", "Yes?")
    t.remember("m", "Yes?")
    clock[0] = 90
    assert t.claim("m", "Yes?") and not t.claim("m", "Yes?")


# ---------- webhooks ----------

def test_failed_processing_is_retried_not_dropped_as_duplicate(store):
    mid = joined(store)
    body = fixture_body("transcript.update", "retry-1")

    class Exploding:
        def on_utterance(self, *a, **k):
            raise RuntimeError("transient")

    with pytest.raises(RuntimeError):
        apply_webhook(store, body, SentChatTracker(), Exploding())
    assert not store.delivery_seen("retry-1")
    assert apply_webhook(store, body, SentChatTracker()).startswith("utterance_")   # processed on retry
    assert apply_webhook(store, body, SentChatTracker()) == "duplicate"
    assert [u.text for u in store.transcript(mid)] == [body["data"]["transcription"]["transcript"]]


def test_chat_webhook_without_id_uses_delivery_key(store):
    joined(store)
    body = fixture_body("chat_messages.update", "chat-noid", id=None, text="hello there")
    assert apply_webhook(store, body, SentChatTracker()) == "chat_added"


@pytest.mark.parametrize("trigger,data", [
    ("transcript.update", {"timestamp_ms": "not-a-number"}),
    ("transcript.update", {"transcription": "plain string"}),
    ("chat_messages.update", {"timestamp_ms": "soon"}),
    ("chat_messages.update", {"text": ["not", "text"]}),
])
def test_malformed_payloads_are_acknowledged_not_500(client, trigger, data):
    start_meeting(client)
    r = post_webhook(client, fixture_body(trigger, f"bad-{trigger}-{list(data)[0]}", **data))
    assert r.status_code == 200 and r.json()["outcome"] == "malformed"


def test_non_dict_data_is_malformed(client):
    start_meeting(client)
    body = fixture_body("transcript.update", "bad-list")
    body["data"] = ["x"]
    assert post_webhook(client, body).json()["outcome"] == "malformed"


def test_non_ascii_signature_header_gives_401(client):
    r = client.post("/webhooks/attendee", json=fixture_body("transcript.update"),
                    headers={"X-Webhook-Signature": "\u00e9t\u00e9".encode("latin-1")})
    assert r.status_code == 401


# ---------- API access ----------

def test_api_refuses_remote_callers_without_token(store, provider):
    with local_client(make_app(store, provider), client=("192.168.1.50", 40000)) as c:
        assert c.get("/meetings").status_code == 403
        assert c.get("/healthz").status_code == 200
        assert post_webhook(c, fixture_body("transcript.update")).status_code == 200   # signed webhooks still accepted
    with local_client(make_app(store, provider)) as c:
        assert c.get("/meetings").status_code == 200


def test_rebound_host_header_is_refused(store, provider):
    with local_client(make_app(store, provider), base_url="http://evil.example") as c:
        assert c.get("/meetings").status_code == 403


def test_api_token_required_when_configured(store, provider):
    with local_client(make_app(store, provider, api_token="s3cret-token")) as c:
        assert c.get("/meetings").status_code == 401        # even locally
        assert c.get("/meetings", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert c.get("/meetings", headers={"Authorization": "Bearer s3cret-token"}).status_code == 200
        assert c.get("/healthz").status_code == 200


def test_host_name_parsing():
    assert host_name("localhost:8090") == "localhost"
    assert host_name("[::1]:8090") == "::1"
    assert host_name("127.0.0.1") == "127.0.0.1"
    assert host_name("EVIL.example:80") == "evil.example"


def test_attendee_unreachable_is_502_and_forgotten(store):
    def down(request):
        raise httpx.ConnectError("refused", request=request)

    prov = AttendeeProvider("http://attendee", "k", client=httpx.Client(
        base_url="http://attendee/api/v1", transport=httpx.MockTransport(down)))
    joined(store, FIXTURE_BOT_ID)
    app = make_app(store, prov)
    with local_client(app) as c:
        assert c.post(f"/meetings/{FIXTURE_BOT_ID}/chat", json={"message": "Yes?"}).status_code == 502
        assert not app.state.wake.sent_chat.claim(FIXTURE_BOT_ID, "Yes?")


def test_env_file_quotes_and_bom(tmp_path):
    p = tmp_path / ".env"
    p.write_bytes("\ufeffINKY_API_TOKEN=\"abc\"\nINKY_BOT_NAME='Inky'\n".encode("utf-8"))
    assert _read_env_file(p) == {"INKY_API_TOKEN": "abc", "INKY_BOT_NAME": "Inky"}
