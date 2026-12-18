"""What counts as a wake word. Cases are based on real Teams captions from Phase 1, with the name swapped to Inky."""
import pytest

from app.wake.matcher import WakeConfig, find_wake, is_chat_trigger

CFG = WakeConfig()

TRIGGERS = [
    # (caption line, kind, question)
    ("Hey Inky, what's on the agenda today?", "leading", "what's on the agenda today?"),
    ("Hey, Inky. What's on the agenda today?", "leading", "What's on the agenda today?"),        # captions split it
    ("Hey, Inky, summarize the last few minutes.", "leading", "summarize the last few minutes."),
    ("Hey inky write that down.", "leading", "write that down."),                                 # lowercase, no comma
    ("In Inky, who's talking right now?", "leading", "who's talking right now?"),                # "Hey" misheard as "In"
    ("Okay Inky, any action items?", "leading", "any action items?"),
    ("So, hey Inky, what did Sam say?", "leading", "what did Sam say?"),                          # filler first
    ("Inky, what did I just say?", "leading", "what did I just say?"),                            # bare name + comma
    ("Inky what's the plan?", "leading", "what's the plan?"),                                     # bare name, question
    ("Hey Inkie, summarize this.", "leading", "summarize this."),                                 # alias spelling
    ("Hey Inkey, summarize this.", "leading", "summarize this."),
    ("Hey Inkyy, summarize this.", "leading", "summarize this."),                                 # fuzzy after a prefix
    ("Hey Inky.", "leading", ""),                                                                 # bare wake, question follows
    ("Right. Hey Inky, next steps?", "leading", "next steps?"),                                   # wake in 2nd sentence
    ("We should ship this Friday. Can we do that, Inky?", "trailing", "Can we do that?"),         # name at the end
    ("Is that right, Inky?", "trailing", "Is that right?"),
    # ---- exactly as Teams captioned them in the Phase 3 live test
    ("Hey, Yankee, what's on your agenda today?", "leading", "what's on your agenda today?"),
    ("Can we do that inky?", "trailing", "Can we do that?"),
    ("Hey, Inky, wait about 3 seconds.", "leading", "wait about 3 seconds."),
    ("Oh, hey, Yankee.", "leading", ""),
    ("Hey, Yankee.", "leading", ""),
    ("Hey, Inki, what's on the agenda today?", "leading", "what's on the agenda today?"),
    ("Hey Anki, can you answer my last question?", "leading", "can you answer my last question?"),
    ("Hankey what's on the agenda today?", "leading", "what's on the agenda today?"),   # merged "Hey Inky"
    ("Hinky, summarize.", "leading", "summarize."),
    ("Henke.", "leading", ""),                                                           # live test 3
    ("Hanky.", "leading", ""),
    ("Hey, Yankee. Who's in this meeting?", "leading", "Who's in this meeting?"),
    ("Hey Ingy, what's next?", "leading", "what's next?"),
    ("Ingy, what's next?", "leading", "what's next?"),
    ("Can we do that, Ingy?", "trailing", "Can we do that?"),
]

NON_TRIGGERS = [
    "I was telling Inky about the budget yesterday.",   # passing mention (real caption pattern)
    "Can we do that next?",                             # "Nyx" lost at the end
    "Hey Will, can you share your screen?",             # sound-alike name
    "Hey, will this ship on Friday?",
    "Inky black is my favourite colour.",               # bare name, no pause, not a question
    "So Inky said it was fine.",                        # filler + mention
    "And Inky said it was fine.",
    "Did you tell Inky?",                               # ends with the name but no comma
    "Inky's notes were great.",                         # possessive
    "Hey ink, that's a typo.",                          # ordinary word close to the name
    "Hey Pinky, over here.",
    "Put it in key order.",                             # "in key"
    "Hey everyone, Inky will take notes.",              # prefix not followed by the name
    "I was telling Inkie about the budget yesterday.",  # live-test caption
    "Yankee.",                                          # mishearing alone, no "hey": too risky
    "The Yankees won last night.",
    "Did the Yankee game finish?",
    "I study with Anki every night.",                    # the flashcard app, no "hey"
    "Should we ask Inky?",
    "Can you send it to Inky?",
    "PG.",
    "Pass me a hanky.",                                 # merged form mid-sentence
    "That sounds hinky to me.",
    "",
]


@pytest.mark.parametrize("line,kind,question", TRIGGERS)
def test_triggers(line, kind, question):
    m = find_wake(line, CFG)
    assert m is not None, line
    assert m.kind == kind
    assert m.question == question
    assert not m.is_cancel


@pytest.mark.parametrize("line", NON_TRIGGERS)
def test_non_triggers(line):
    assert find_wake(line, CFG) is None, line


@pytest.mark.parametrize("line", ["Hey Inky, cancel.", "Inky, never mind.", "Hey Inky, forget it."])
def test_cancel(line):
    m = find_wake(line, CFG)
    assert m is not None and m.is_cancel


@pytest.mark.parametrize("text,question", [
    ("@inky what did Sam say?", "what did Sam say?"),
    ("@Inky: summarise", "summarise"),
    ("inky: next steps?", "next steps?"),
    ("Inky, action items", "action items"),
    ("@inky", ""),
])
def test_chat_triggers(text, question):
    assert is_chat_trigger(text, CFG) == question


@pytest.mark.parametrize("text", ["inky is great", "I asked inky earlier", "@bot what did I just say?", "@ink hi"])
def test_chat_non_triggers(text):
    assert is_chat_trigger(text, CFG) is None


def test_custom_name():
    cfg = WakeConfig(name="quill", aliases={"quill", "quil"})
    assert find_wake("Hey Quil, any action items?", cfg).question == "any action items?"
    assert find_wake("Hey Inky, any action items?", cfg) is None
