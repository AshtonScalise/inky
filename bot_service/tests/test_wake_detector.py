"""Timing and per-speaker behaviour of the wake state machine. Time is simulated (seconds)."""
from app.wake.detector import Armed, Cancel, DetectorConfig, Prompt, WakeDetector, WakeRequest

SAM, ANA = ("u:sam", "Sam"), ("u:ana", "Ana")


def det():
    return WakeDetector("m1", DetectorConfig())


def say(d, who, text, t):
    return d.feed(who[0], who[1], text, int(t * 1000), now=t)


def requests(events):
    return [e for e in events if isinstance(e, WakeRequest)]


def test_question_in_same_line_waits_to_settle():
    d = det()
    assert say(d, SAM, "Hey Inky, what's on the agenda?", 10.0) == []
    assert d.tick(11.0) == []                       # still inside the settle window
    (req,) = requests(d.tick(11.6))
    assert req.question == "what's on the agenda?" and req.kind == "leading" and req.speaker_name == "Sam"


def test_continuation_from_same_speaker_joins_question():
    d = det()
    say(d, SAM, "Hey Inky, summarize the last ten minutes", 10.0)
    say(d, SAM, "and list the action items.", 11.0)  # arrives within the settle window
    (req,) = requests(d.tick(12.6))
    assert req.question == "summarize the last ten minutes and list the action items."


def test_bare_wake_then_question_on_next_line():
    # Real Phase 1 pattern: "...Amuse." then "What did I just say?" on its own line
    d = det()
    say(d, SAM, "Hey, Inky.", 10.0)
    assert d.tick(15.0) == []                       # armed, waiting
    say(d, SAM, "What did I just say?", 15.5)
    (req,) = requests(d.tick(17.1))
    assert req.question == "What did I just say?" and req.kind == "followup"
    assert req.wake_timestamp_ms == 10_000


def test_bare_wake_says_listening_at_once_then_gives_up_once():
    d = det()
    (armed,) = say(d, SAM, "Hey Inky.", 10.0)
    assert isinstance(armed, Armed)                    # instant "listening" feedback
    assert say(d, SAM, "Hey Inky.", 11.0) == []        # repeated wake: no second "listening"
    events = d.tick(19.1)
    assert len(events) == 1 and isinstance(events[0], Prompt) and "didn't catch" in events[0].text
    assert d.tick(30.0) == []


def test_other_speakers_do_not_join_the_question():
    d = det()
    say(d, SAM, "Hey Inky.", 10.0)
    say(d, ANA, "Sorry, go ahead.", 11.0)           # interjection from someone else
    say(d, SAM, "Who owns the API migration?", 12.0)
    (req,) = requests(d.tick(13.6))
    assert req.question == "Who owns the API migration?"


def test_trailing_name_dispatches_immediately():
    d = det()
    (req,) = requests(say(d, SAM, "We should ship this Friday. Can we do that, Inky?", 10.0))
    assert req.kind == "trailing" and req.question == "Can we do that?"


def test_two_speakers_wake_at_once():
    d = det()
    say(d, SAM, "Hey Inky, what did Ana say?", 10.0)
    say(d, ANA, "Hey Inky, what's next?", 10.2)
    reqs = requests(d.tick(12.0))
    assert sorted(r.speaker_name for r in reqs) == ["Ana", "Sam"]


def test_cooldown_blocks_rapid_retrigger():
    d = det()
    say(d, SAM, "Is that right, Inky?", 10.0)
    assert requests(say(d, SAM, "Is it really right, Inky?", 12.0)) == []      # within 5 s cooldown
    assert requests(say(d, SAM, "And the budget, Inky?", 16.0))                 # after cooldown


def test_same_question_repeated_is_ignored():
    d = det()
    assert requests(say(d, SAM, "Is that right, Inky?", 10.0))
    assert requests(say(d, ANA, "Is that right, Inky?", 11.0)) == []            # echo from another person
    assert requests(say(d, ANA, "Is that right, Inky?", 45.0))                  # after the 30 s window


def test_cancel_drops_pending_question():
    d = det()
    say(d, SAM, "Hey Inky.", 10.0)
    events = say(d, SAM, "Inky, never mind.", 11.0)
    assert any(isinstance(e, Cancel) for e in events)
    assert d.tick(30.0) == []


def test_new_wake_restarts_the_question():
    d = det()
    say(d, SAM, "Hey Inky, what was", 10.0)
    say(d, SAM, "Hey Inky, what did we decide about pricing?", 11.0)
    (req,) = requests(d.tick(12.6))
    assert req.question == "what did we decide about pricing?"


def test_long_question_is_capped():
    d = det()
    say(d, SAM, "Hey Inky, tell me", 0.0)
    got = []
    t = 1.0
    while t <= 30.0:                                 # keeps talking every second, never pausing 1.5 s
        got += [(t, r) for r in requests(say(d, SAM, "and more", t))]
        t += 1.0
    assert len(got) == 1                             # dispatched once, at the 20 s cap, not held forever
    when, req = got[0]
    assert 20.0 <= when <= 21.0
    assert req.question.startswith("tell me and more")


def test_mentions_do_nothing():
    d = det()
    say(d, SAM, "I was telling Inky about the budget yesterday.", 10.0)
    say(d, ANA, "Hey Will, can you share?", 11.0)
    assert d.tick(30.0) == []


def test_chat_trigger():
    d = det()
    (req,) = d.feed_chat("u:sam", "Sam", "@inky what did Ana say?", 5000, now=5.0)
    assert req.kind == "chat" and req.question == "what did Ana say?"
    (p,) = d.feed_chat("u:sam", "Sam", "@inky", 6000, now=6.0)
    assert isinstance(p, Prompt)
    assert d.feed_chat("u:sam", "Sam", "lunch?", 7000, now=7.0) == []
