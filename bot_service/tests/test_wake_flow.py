"""Wake word through the real webhook path: caption webhooks in, stored requests and chat replies out."""
import time

from app.wake.detector import DetectorConfig
from tests.conftest import caption, fixture_body, flushed, load_fixtures, post_webhook, start_meeting


def test_trailing_question_creates_request_with_context(client, provider):
    mid = start_meeting(client)
    caption(client, 1, "We should ship the beta on Friday.", 1_000_000, "8:guest:ana", "Ana")
    caption(client, 2, "Marketing needs two days notice.", 1_005_000, "8:guest:ana", "Ana")
    caption(client, 3, "Can we do that, Inky?", 1_010_000)
    (req,) = client.get(f"/meetings/{mid}/requests").json()
    assert req["question"] == "Can we do that?" and req["kind"] == "trailing" and req["speaker_name"] == "Sam"
    assert [c["text"] for c in req["context"]] == ["We should ship the beta on Friday.", "Marketing needs two days notice."]
    assert req["status"] == "heard"  # no agent configured in this test
    flushed(client)
    assert provider.sent == ["Heard Sam: \u201cCan we do that?\u201d"]


def test_leading_question_fires_on_tick(client):
    mid = start_meeting(client)
    caption(client, 1, "Hey Inky, what did Ana say about pricing?", 2_000_000)
    assert client.get(f"/meetings/{mid}/requests").json() == []        # still settling
    client.app.state.wake.tick(time.time() + DetectorConfig().settle_s + 0.1)
    (req,) = client.get(f"/meetings/{mid}/requests").json()
    assert req["question"] == "what did Ana say about pricing?"


def test_mention_creates_nothing(client, provider):
    mid = start_meeting(client)
    caption(client, 1, "I was telling Inky about the budget yesterday.", 3_000_000)
    client.app.state.wake.tick(time.time() + 60)
    assert client.get(f"/meetings/{mid}/requests").json() == []
    flushed(client)
    assert provider.sent == []


def test_bot_own_speech_never_triggers(client):
    mid = start_meeting(client)
    client.app.state.store.set_bot_speaker_id(mid, "8:guest:inky")
    caption(client, 1, "Is that right, Inky?", 4_000_000, "8:guest:inky", "Inky")
    assert client.get(f"/meetings/{mid}/requests").json() == []


def test_chat_trigger_and_bot_ack_not_retriggered(client, provider):
    mid = start_meeting(client)
    chat = fixture_body("chat_messages.update", "chat-1", id="chat-1", text="@inky what did Ana say?")
    assert post_webhook(client, chat).json()["outcome"] == "chat_added"
    (req,) = client.get(f"/meetings/{mid}/requests").json()
    assert req["kind"] == "chat" and req["question"] == "what did Ana say?"
    # Our ack comes back as a chat webhook: it must be recognised as the bot's and not re-trigger
    flushed(client)
    ack = fixture_body("chat_messages.update", "chat-2", id="chat-2", sender_uuid="8:guest:inky",
                       text=provider.sent[-1])
    assert post_webhook(client, ack).json()["outcome"] == "chat_from_bot"
    assert len(client.get(f"/meetings/{mid}/requests").json()) == 1


def test_replayed_fixtures_trigger_nothing(client):
    """The Phase 1 captures used other names (Quill, Juno, ...): none should wake Inky."""
    mid = start_meeting(client)
    for f in load_fixtures():
        post_webhook(client, f["body"])
    client.app.state.wake.tick(time.time() + 60)
    assert client.get(f"/meetings/{mid}/requests").json() == []
