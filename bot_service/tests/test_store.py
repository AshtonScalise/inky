from app.store import Store, format_transcript

M = "m1"


def seed(store: Store):
    store.create_meeting(M, "attendee", "bot1", "https://teams.live.com/meet/1", "Inky", "joined_recording")
    lines = [
        ("Sam", "u:sam", 1_000_000, "We should ship on Friday."),
        ("Ana", "u:ana", 1_060_000, "Friday works for me."),
        ("Sam", "u:sam", 1_120_000, "Hey Inky, write that down."),
        ("Inky", "u:bot", 1_125_000, "Noted."),
        ("Ana", "u:ana", 1_300_000, "Next topic: the budget."),
    ]
    for name, sid, ts, text in lines:
        store.upsert_utterance(M, name, sid, False, ts, 1000, text, "webhook")


def test_order_and_all(store):
    seed(store)
    texts = [u.text for u in store.transcript(M, include_bot=True)]
    assert texts == ["We should ship on Friday.", "Friday works for me.", "Hey Inky, write that down.", "Noted.",
                     "Next topic: the budget."]


def test_upsert_is_idempotent_and_updates_text(store):
    seed(store)
    assert store.upsert_utterance(M, "Sam", "u:sam", False, 1_000_000, 1000, "We should ship on Friday.", "webhook") is False
    assert store.upsert_utterance(M, "Sam", "u:sam", False, 1_000_000, 1200, "We should ship on Friday!", "reconcile") is False
    assert len(store.transcript(M, include_bot=True)) == 5
    assert store.transcript(M, last_n=5, include_bot=True)[0].text == "We should ship on Friday!"


def test_last_n(store):
    seed(store)
    assert [u.text for u in store.transcript(M, last_n=2, include_bot=True)] == ["Noted.", "Next topic: the budget."]


def test_last_minutes_counts_back_from_now(store):
    seed(store)
    lines = store.transcript(M, last_minutes=3, now_ms=1_300_000, include_bot=True)
    assert [u.timestamp_ms for u in lines] == [1_120_000, 1_125_000, 1_300_000]


def test_since_until(store):
    seed(store)
    lines = store.transcript(M, since_ms=1_060_000, until_ms=1_120_000)
    assert [u.text for u in lines] == ["Friday works for me.", "Hey Inky, write that down."]


def test_speaker_filter_case_insensitive(store):
    seed(store)
    assert [u.text for u in store.transcript(M, speaker="sAm")] == ["We should ship on Friday.", "Hey Inky, write that down."]


def test_bot_lines_hidden_once_bot_is_known(store):
    seed(store)
    assert len(store.transcript(M)) == 5  # bot id unknown yet: nothing hidden
    store.set_bot_speaker_id(M, "u:bot")
    assert "Noted." not in [u.text for u in store.transcript(M)]
    assert "Noted." in [u.text for u in store.transcript(M, include_bot=True)]


def test_last_n_combined_with_speaker(store):
    seed(store)
    assert [u.text for u in store.transcript(M, speaker="ana", last_n=1)] == ["Next topic: the budget."]


def test_format_transcript(store):
    seed(store)
    text = format_transcript(store.transcript(M, last_n=1))
    assert text == "[00:21:40] Ana: Next topic: the budget."


def test_meetings_are_isolated(store):
    seed(store)
    store.create_meeting("m2", "attendee", "bot2", "u", "Inky", "joining")
    store.upsert_utterance("m2", "Zed", "u:z", None, 5, None, "other meeting", "webhook")
    assert all(u.meeting_id == M for u in store.transcript(M, include_bot=True))
    assert [u.text for u in store.transcript("m2")] == ["other meeting"]


def test_ended_meeting_not_active(store):
    seed(store)
    assert [m["id"] for m in store.active_meetings()] == [M]
    store.set_state(M, "ended")
    assert store.active_meetings() == []
    assert store.get_meeting(M)["ended_at"] is not None
