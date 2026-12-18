"""Agent Markdown -> meeting chat (HTML subset for Teams, plain text elsewhere), the join notice, auto-leave."""
import pytest

from app.chat_format import comparable, for_platform, to_plain, to_teams_html
from app.store import Store
from tests.conftest import (FIXTURE_BOT_ID, FakeProvider, fixture_body, flushed, local_client, make_app, post_webhook,
                            start_meeting)
from tests.test_attendee_provider import created_body

ANSWER = """The latest commits:
- **976d07e** by Ashton: *Add commit history tools*
- `63c8fb0`: code search, see [the README](https://github.com/x/inky#readme)

Ask me more."""


def test_teams_gets_the_html_subset():
    assert to_teams_html(ANSWER) == (
        "<p>The latest commits:<br>"
        "• <b>976d07e</b> by Ashton: <i>Add commit history tools</i><br>"
        '• 63c8fb0: code search, see <a href="https://github.com/x/inky#readme">the README</a><br><br>'
        "Ask me more.</p>")


def test_plain_text_for_other_chats():
    assert to_plain(ANSWER) == (
        "The latest commits:\n"
        "• 976d07e by Ashton: Add commit history tools\n"
        "• 63c8fb0: code search, see the README (https://github.com/x/inky#readme)\n\n"
        "Ask me more.")


@pytest.mark.parametrize("md, html", [
    ("a <script>x</script> & b", "<p>a &lt;script&gt;x&lt;/script&gt; &amp; b</p>"),      # never raw HTML
    ("[click](javascript:alert(1))", "<p>[click](javascript:alert(1))</p>"),              # only http(s) links
    ("snake_case_name and __init__", "<p>snake_case_name and <b>init</b></p>"),             # _x_ is not italic
    ("2 * 3 * 4", "<p>2 * 3 * 4</p>"),
    ("## Summary\n1) first\n2. second", "<p><b>Summary</b><br>1. first<br>2. second</p>"),
    ("```python\nif x:\n    return <y>\n```", "<p>if x:<br>&nbsp; &nbsp; return &lt;y&gt;</p>"),  # code kept as text
    ("👀 On it, Sam: “What?”", "<p>👀 On it, Sam: “What?”</p>"),
])
def test_teams_html_edge_cases(md, html):
    assert to_teams_html(md) == html


def test_platform_choice():
    assert for_platform("teams", "**x**") == "<p><b>x</b></p>"
    assert for_platform("google_meet", "**x**") == for_platform("zoom", "**x**") == for_platform(None, "**x**") == "x"


def test_comparable_matches_an_echo_either_way():
    sent = to_teams_html(ANSWER)
    rendered = "The latest commits: • 976d07e by Ashton: Add commit history tools • 63c8fb0: code search, " \
               "see the README Ask me more."
    assert comparable(sent) == comparable(rendered) == rendered


# ---------- in the running service ----------

@pytest.fixture
def setup(tmp_path):
    provider = FakeProvider()
    app = make_app(Store(str(tmp_path / "t.db")), provider, join_message="Hi, I'm **Inky**.")
    return local_client(app), provider


def state(client, n, new_state):
    return post_webhook(client, fixture_body("bot.state_change", f"state-{n}", new_state=new_state)).json()


def test_join_notice_posted_once_when_the_bot_gets_in(setup):
    client, provider = setup
    start_meeting(client)
    state(client, 1, "joining")
    state(client, 2, "joined_not_recording")
    state(client, 3, "joined_recording")   # still in: no second notice
    flushed(client)
    assert provider.sent_raw == ["<p>Hi, I'm <b>Inky</b>.</p>"]


def test_join_notice_can_be_turned_off(tmp_path):
    provider = FakeProvider()
    client = local_client(make_app(Store(str(tmp_path / "t.db")), provider, join_message=""))
    start_meeting(client)
    state(client, 1, "joined_recording")
    assert flushed(client) and provider.sent == []


def test_meet_gets_plain_text(setup):
    client, provider = setup
    assert client.post("/meetings", json={"meeting_url": "https://meet.google.com/abc-defg-hij"}).status_code == 201
    state(client, 1, "joined_recording")
    flushed(client)
    assert provider.sent_raw == ["Hi, I'm Inky."]


def test_bot_recognises_its_html_message_when_echoed_as_text(setup):
    client, provider = setup
    start_meeting(client)
    state(client, 1, "joined_recording")
    flushed(client)
    echo = fixture_body("chat_messages.update", "echo-1", text="Hi, I'm Inky.", sender_uuid="8:guest:bot")
    assert post_webhook(client, echo).json()["outcome"] == "chat_from_bot"
    assert client.app.state.store.get_meeting(FIXTURE_BOT_ID)["bot_speaker_id"] == "8:guest:bot"


def test_auto_leave_settings_sent():
    assert created_body("https://teams.live.com/meet/1")["automatic_leave_settings"] == {
        "only_participant_in_meeting_timeout_seconds": 60, "waiting_room_timeout_seconds": 600}


def test_ack_quotes_the_question_in_italics_in_teams():
    from app.wake.service import ack_text
    ack = ack_text("Sam Host", "what does *RN-305* mean?")
    assert to_teams_html(ack) == "<p>\U0001F440 On it, Sam: <i>\u201cwhat does RN-305 mean?\u201d</i></p>"
    assert to_plain(ack) == "\U0001F440 On it, Sam: \u201cwhat does RN-305 mean?\u201d"
