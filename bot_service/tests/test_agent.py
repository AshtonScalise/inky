"""The ADK bridge, against a fake ADK api_server (httpx MockTransport) that speaks the real wire format."""
import json
import time

import httpx
import pytest

from app.agent_client import AdkClient, AgentError, final_text, session_id_for
from tests.conftest import caption, fixture_body, flushed, local_client, make_app, post_webhook, start_meeting

APP = "inky_agent"


def run_events(answer: str, tool: str | None = "get_transcript") -> list[dict]:
    """What ADK's /run returns for one turn: [tool call, tool result,] final model text."""
    events = []
    if tool:
        events.append({"author": "inky", "content": {"role": "model", "parts": [
            {"functionCall": {"id": "c1", "name": tool, "args": {"last_minutes": 5}}}]}})
        events.append({"author": "inky", "content": {"role": "user", "parts": [
            {"functionResponse": {"id": "c1", "name": tool, "response": {"status": "ok"}}}]}})
    events.append({"author": "inky", "content": {"role": "model", "parts": [{"text": answer}]}})
    return events


class FakeAdk:
    def __init__(self, answer="Ana said Friday works.", status=200, delay=0.0):
        self.sessions: dict[str, dict] = {}
        self.runs: list[dict] = []
        self.answer, self.status, self.delay = answer, status, delay

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == f"/apps/{APP}/users/inky/sessions" and request.method == "POST":
            body = json.loads(request.content)
            sid = body["sessionId"]
            if sid in self.sessions:
                return httpx.Response(409, json={"detail": f"Session already exists: {sid}"})
            self.sessions[sid] = body.get("state") or {}
            return httpx.Response(200, json={"id": sid, "state": self.sessions[sid]})
        if path == "/run":
            body = json.loads(request.content)
            if body["sessionId"] not in self.sessions:
                return httpx.Response(404, json={"detail": "Session not found"})
            self.runs.append(body)
            if self.delay:
                time.sleep(self.delay)
            if self.status != 200:
                return httpx.Response(self.status, json={"detail": "model error"})
            return httpx.Response(200, json=run_events(self.answer))
        if path == "/list-apps":
            return httpx.Response(200, json=[APP])
        return httpx.Response(404)


def client_for(fake: FakeAdk, timeout_s=60.0) -> AdkClient:
    return AdkClient("http://adk", APP, transport=httpx.MockTransport(fake), timeout_s=timeout_s)


# ---------- final_text ----------

def test_final_text_takes_text_after_last_tool_call():
    text, tools = final_text(run_events("The answer."))
    assert text == "The answer." and tools == ["get_transcript"]


def test_final_text_ignores_thoughts_and_partials_and_preamble():
    events = [
        {"content": {"role": "model", "parts": [{"text": "Let me check."}, {"functionCall": {"name": "x"}}]}},
        {"content": {"role": "user", "parts": [{"functionResponse": {"name": "x", "response": {}}}]}},
        {"partial": True, "content": {"role": "model", "parts": [{"text": "Partial"}]}},
        {"content": {"role": "model", "parts": [{"text": "thinking...", "thought": True}, {"text": "Final."}]}},
    ]
    assert final_text(events) == ("Final.", ["x"])


def test_final_text_without_tools():
    assert final_text(run_events("Hi.", tool=None)) == ("Hi.", [])


# ---------- AdkClient ----------

S1 = session_id_for("m1")


def test_session_ids_are_hashed_and_safe():
    sid = session_id_for("19:meeting_abc@thread.v2;messageid=0")
    assert sid.startswith("meeting-") and len(sid) == 40 and all(c.isalnum() or c == "-" for c in sid)
    assert session_id_for("m1") == S1 != session_id_for("m1", generation=1)


def test_ask_creates_session_once_with_meeting_state():
    fake = FakeAdk()
    c = client_for(fake)
    assert c.ask("m1", "q1", state={"meeting_id": "m1"}).text == "Ana said Friday works."
    c.ask("m1", "q2", state={"meeting_id": "m1"})
    assert fake.sessions == {S1: {"meeting_id": "m1"}}
    run = fake.runs[0]
    assert run["appName"] == APP and run["userId"] == "inky" and run["sessionId"] == S1
    assert run["newMessage"] == {"role": "user", "parts": [{"text": "q1"}]}
    assert run["stateDelta"] == {"meeting_id": "m1"}


def test_existing_session_409_is_fine():
    fake = FakeAdk()
    fake.sessions[S1] = {"meeting_id": "m1"}  # e.g. our service restarted, ADK did not
    assert client_for(fake).ask("m1", "q", state={"meeting_id": "m1"}).text


def test_adk_restart_recreates_session():
    fake = FakeAdk()
    c = client_for(fake)
    c.ask("m1", "q", state={"meeting_id": "m1"})
    fake.sessions.clear()  # ADK restarted with in-memory sessions
    assert c.ask("m1", "q again", state={"meeting_id": "m1"}).text
    assert S1 in fake.sessions


def test_errors_become_agent_error():
    with pytest.raises(AgentError):
        client_for(FakeAdk(status=500)).ask("m1", "q")
    with pytest.raises(AgentError):
        client_for(FakeAdk(answer="")).ask("m1", "q")
    with pytest.raises(AgentError):
        AdkClient("http://127.0.0.1:9", APP, timeout_s=1).ask("m1", "q")   # nothing listening


def test_error_event_is_an_error_even_with_text_before_it():
    events = [{"content": {"role": "model", "parts": [{"text": "Partial answer"}]}},
              {"errorCode": "MALFORMED_FUNCTION_CALL", "errorMessage": "bad call"}]
    with pytest.raises(AgentError, match="MALFORMED_FUNCTION_CALL"):
        final_text(events)


def test_bad_json_becomes_agent_error():
    c = AdkClient("http://adk", APP, transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={}) if "sessions" in r.url.path else httpx.Response(200, text="<html>")))
    with pytest.raises(AgentError, match="unexpected agent response"):
        c.ask("m1", "q")


def test_timeout_moves_meeting_to_fresh_session():
    calls = {"n": 0}
    fake = FakeAdk()

    def handler(request):
        if request.url.path == "/run":
            calls["n"] += 1
            if calls["n"] == 1:
                raise httpx.ReadTimeout("slow", request=request)
        return fake(request)

    c = AdkClient("http://adk", APP, transport=httpx.MockTransport(handler))
    with pytest.raises(AgentError, match="too long"):
        c.ask("m1", "q1")
    c.ask("m1", "q2")  # must not reuse the session that may still be running q1
    assert fake.runs[-1]["sessionId"] == session_id_for("m1", generation=1)


def test_forget_drops_meeting_bookkeeping():
    fake = FakeAdk()
    c = client_for(fake)
    c.ask("m1", "q")
    c.forget("m1")
    assert not c._sessions and "m1" not in c._generation


# ---------- through the service ----------

@pytest.fixture
def agent_app(store, provider):
    fake = FakeAdk()
    with local_client(make_app(store, provider, agent=client_for(fake))) as c:
        yield c, fake


def test_spoken_question_answered_in_chat(agent_app, provider):
    client, fake = agent_app
    mid = start_meeting(client)
    caption(client, 1, "Friday works for me.", 1_000_000, "8:guest:ana", "Ana")
    caption(client, 2, "What did Ana say, Inky?", 1_005_000)
    flushed(client)
    # instant ack quoting what was heard, then the answer
    assert provider.sent == ["\U0001F440 On it, Sam: \u201cWhat did Ana say?\u201d", "Ana said Friday works."]
    (req,) = client.get(f"/meetings/{mid}/requests").json()
    assert req["status"] == "answered" and req["answer"] == "Ana said Friday works."
    prompt = fake.runs[0]["newMessage"]["parts"][0]["text"]
    assert 'Sam said out loud at 00:16:45 UTC: "What did Ana say?"' in prompt
    assert "[00:16:40] Ana: Friday works for me." in prompt
    assert fake.runs[0]["stateDelta"] == {"meeting_id": mid}


def test_earlier_chat_question_is_in_context(agent_app, provider):
    """Someone types a question without the wake word; later Inky is asked to chime in on it."""
    client, fake = agent_app
    mid = start_meeting(client)
    chat = fixture_body("chat_messages.update", "chat-q", id="chat-q", text="who owns the release train?",
                        sender_name="Ana", sender_uuid="8:guest:ana", timestamp_ms=1_001_000)
    assert post_webhook(client, chat).json()["outcome"] == "chat_added"
    bots = fixture_body("chat_messages.update", "chat-b", id="chat-b", text="an older bot message",
                        sender_uuid="8:guest:inky", timestamp_ms=1_002_000)
    client.app.state.store.set_bot_speaker_id(mid, "8:guest:inky")
    post_webhook(client, bots)
    caption(client, 1, "Sounds good.", 1_000_000)
    caption(client, 2, "Can you chime in on Ana's question, Inky?", 1_005_000)
    flushed(client)
    prompt = fake.runs[0]["newMessage"]["parts"][0]["text"]
    assert "[00:16:40] Sam: Sounds good.\n[00:16:41] Ana (chat): who owns the release train?" in prompt
    assert "older bot message" not in prompt


def test_agent_failure_apologises_and_records(agent_app, provider):
    client, fake = agent_app
    fake.status = 500
    mid = start_meeting(client)
    caption(client, 1, "Is that right, Inky?", 2_000_000)
    flushed(client)
    assert provider.sent == ["\U0001F440 On it, Sam: \u201cIs that right?\u201d", "Sorry, I couldn't get an answer just now."]
    (req,) = client.get(f"/meetings/{mid}/requests").json()
    assert req["status"] == "failed"


def test_ask_endpoint(agent_app):
    client, fake = agent_app
    mid = start_meeting(client)
    r = client.post(f"/meetings/{mid}/ask", json={"question": "Summarise the last 5 minutes"})
    assert r.status_code == 200
    assert r.json()["answer"] == "Ana said Friday works." and r.json()["tool_calls"] == ["get_transcript"]


def test_ask_endpoint_without_agent(client):
    mid = start_meeting(client)
    assert client.post(f"/meetings/{mid}/ask", json={"question": "hi"}).status_code == 503
