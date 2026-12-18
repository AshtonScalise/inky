"""End to end through the HTTP API, replaying the real Phase 1 webhooks."""
from app.main import reconcile_once
from app.providers.base import ProviderUtterance
from tests.conftest import FIXTURE_BOT_ID, TEAMS_URL, load_fixtures, post_webhook, start_meeting

BOT_CHAT = "Hi, I'm the test bot. This message was sent through the Attendee API."


def replay(client):
    return [post_webhook(client, f["body"]).json()["outcome"] for f in load_fixtures()]


def test_create_meeting_uses_settings(client, provider):
    start_meeting(client)
    url, name, webhook = provider.created
    assert url == TEAMS_URL and name == "Inky" and webhook.endswith("/webhooks/attendee")
    assert client.get(f"/meetings/{FIXTURE_BOT_ID}").json()["state"] == "joining"


def test_replay_builds_full_transcript(client):
    mid = start_meeting(client)
    outcomes = replay(client)
    assert outcomes.count("utterance_added") == 13
    body = client.get(f"/meetings/{mid}/transcript").json()
    assert body["count"] == 13
    texts = [u["text"] for u in body["utterances"]]
    assert texts[0] == "Hello."
    assert "Hey Quill, any action items?" in texts
    assert texts[-1] == "I was telling Juno about the budget yesterday."
    assert all(u["speaker"] == "Alex Guest" for u in body["utterances"])


def test_replay_twice_creates_no_duplicates(client):
    mid = start_meeting(client)
    replay(client)
    second = replay(client)
    assert set(second) == {"duplicate"}
    assert client.get(f"/meetings/{mid}/transcript").json()["count"] == 13


def test_state_follows_bot_and_ends(client):
    mid = start_meeting(client)
    replay(client)
    assert client.get(f"/meetings/{mid}").json()["state"] == "ended"


def test_transcript_filters_over_http(client):
    mid = start_meeting(client)
    replay(client)
    last2 = client.get(f"/meetings/{mid}/transcript", params={"last_n": 2}).json()["utterances"]
    assert [u["text"] for u in last2] == ["Can we do that next?", "I was telling Juno about the budget yesterday."]
    text = client.get(f"/meetings/{mid}/transcript", params={"last_n": 1, "format": "text"}).text
    assert text.endswith("Alex Guest: I was telling Juno about the budget yesterday.")
    assert client.get(f"/meetings/{mid}/transcript", params={"speaker": "nobody"}).json()["count"] == 0
    found = client.get(f"/meetings/{mid}/transcript", params={"contains": "JUNO", "format": "text"}).text
    assert found.splitlines()[-1].endswith("Alex Guest: I was telling Juno about the budget yesterday.")
    assert len(found.splitlines()) == 2


def test_bot_chat_recognised_by_what_it_sent_not_its_name(client, provider):
    mid = start_meeting(client)
    assert client.post(f"/meetings/{mid}/chat", json={"message": BOT_CHAT}).json() == {"sent": True}
    assert provider.sent == [BOT_CHAT]
    outcomes = replay(client)
    assert "chat_from_bot" in outcomes and "chat_added" in outcomes
    chat = client.get(f"/meetings/{mid}/chat").json()
    by_text = {c["text"]: c for c in chat}
    assert by_text[BOT_CHAT]["from_bot"] == 1
    assert by_text["@bot what did I just say?"]["from_bot"] == 0
    assert client.get(f"/meetings/{mid}").json()["bot_speaker_id"] == "8:guest:8a24fdd4-9f0a-4748-8185-82b78b7f4b39"
    humans = client.get(f"/meetings/{mid}/chat", params={"include_bot": False}).json()
    assert [c["text"] for c in humans] == ["@bot what did I just say?"]


def test_bad_signature_rejected(client):
    start_meeting(client)
    body = load_fixtures()[0]["body"]
    r = client.post("/webhooks/attendee", json=body, headers={"X-Webhook-Signature": "AAAA"})
    assert r.status_code == 401
    r = client.post("/webhooks/attendee", json=body)
    assert r.status_code == 401


def test_webhook_for_unknown_bot_is_ignored(client):
    outcomes = replay(client)  # no meeting created
    assert set(outcomes) == {"unknown_bot"}


def test_unknown_meeting_404(client):
    assert client.get("/meetings/nope/transcript").status_code == 404


def test_reconcile_backfills_missed_lines(client, provider, store):
    mid = start_meeting(client)
    replay(client)
    provider.transcript = [
        ProviderUtterance("Alex Guest", "8:guest:ca7da4a9-4a3c-49f8-a331-9c3daea4b940", False, 1797563097979, 939, "Hello."),
        ProviderUtterance("Sam", "8:guest:sam", False, 1797563299000, 1200, "A line whose webhook never arrived."),
    ]
    store.set_state(mid, "joined_recording")  # reconcile only polls active meetings
    assert reconcile_once(store, provider) == 1
    texts = [u["text"] for u in client.get(f"/meetings/{mid}/transcript").json()["utterances"]]
    assert texts[-1] == "A line whose webhook never arrived."
    assert len(texts) == 14


def test_leave(client, provider):
    mid = start_meeting(client)
    assert client.post(f"/meetings/{mid}/leave").json() == {"leaving": True}
    assert provider.left
