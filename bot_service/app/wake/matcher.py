"""Find the wake name in one caption line.

Rules learned from real Teams captions (see bot_service/PHASE1_FINDINGS.md):
- "Hey" is sometimes misheard ("In Moxie"), so a few look-alike prefixes are accepted.
- The name may come at the start ("Hey Inky, ...", "Inky, ...") or at the end of a sentence ("..., Inky?").
- A mid-sentence mention ("I was telling Inky about...") must not trigger.
- Captions may put the question in the same sentence, a later sentence, or the next line.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Literal

PREFIXES = {"hey", "hi", "hay", "hei", "heh", "ok", "okay", "yo", "a", "eh", "in", "hello", "oi"}
FILLERS = {"so", "um", "uh", "well", "and", "oh", "right", "alright", "ok", "okay"}
# a name after these words is being talked about, not addressed: "Did you tell Inky?"
MENTION_WORDS = {"tell", "told", "ask", "asked", "to", "with", "about", "for", "from", "at", "by", "call", "called",
                 "and", "or", "use", "using", "like", "of", "is", "was", "than", "the", "a", "an", "trust", "need"}
CANCEL_PHRASES = {"cancel", "never mind", "nevermind", "stop", "forget it", "cancel that"}

LEAD_WORDS = FILLERS | PREFIXES
PAUSE = {",", ".", "!", "?"}

_WORD = re.compile(r"[A-Za-z0-9']+")
_SENTENCE_SPLIT = re.compile(r"(?<=[.?!])\s+")


@dataclass
class WakeConfig:
    name: str = "inky"
    aliases: set[str] = field(default_factory=lambda: {"inky", "inkie", "inkey", "inki", "inkee", "incy",
                                                       "ingy", "ingie", "ingey", "inghy"})
    # words that look like the name but are ordinary words or likely false hits
    not_names: set[str] = field(default_factory=lambda: {"ink", "inks", "inked", "linky", "kinky", "pinky", "dinky",
                                                         "slinky", "inking", "inkjet"})
    # caption mishearings that are real words: only count right after "hey"/"ok"/...
    # ("Hey, Yankee" was how Teams heard "Hey Inky" 4 times out of 6 in the live test; later also "Hey Anki")
    prefix_aliases: set[str] = field(default_factory=lambda: {"yankee", "yanky", "yinky", "inkies", "anki", "ankie",
                                                              "enki"})
    # "Hey Inky" captioned as one word ("Hankey what's on the agenda today?"): counts only as the first word
    merged_wakes: set[str] = field(default_factory=lambda: {"hankey", "hanky", "hinky", "heinky", "heyinky", "hinkey",
                                                            "henke", "henkey", "henky"})
    fuzzy_threshold: float = 0.85

    def is_name(self, token: str, allow_fuzzy: bool) -> bool:
        t = token.lower().strip("'")
        if t.endswith("'s"):
            return False  # possessive: "Inky's notes" is a mention
        if t in self.aliases or (allow_fuzzy and t in self.prefix_aliases):
            return True
        if not allow_fuzzy or t in self.not_names or not (3 <= len(t) <= len(self.name) + 2):
            return False
        return SequenceMatcher(None, t, self.name).ratio() >= self.fuzzy_threshold


@dataclass
class Match:
    kind: Literal["leading", "trailing"]
    question: str          # text that forms the question (may be empty for a bare "Hey Inky.")
    is_cancel: bool = False


def _tokens(sentence: str) -> list[tuple[str, int, int]]:
    return [(m.group(0), m.start(), m.end()) for m in _WORD.finditer(sentence)]


def _clean(text: str) -> str:
    return re.sub(r"^[\s,.;:!?-]+", "", text).strip()


def _is_cancel(question: str) -> bool:
    q = re.sub(r"[^a-z ]", "", question.lower()).strip()
    return q in CANCEL_PHRASES


def find_wake(text: str, cfg: WakeConfig) -> Match | None:
    """Return the first wake match in a caption line, or None."""
    sentences = [s for s in _SENTENCE_SPLIT.split(text.strip()) if s]
    for i, sentence in enumerate(sentences):
        toks = _tokens(sentence)
        if not toks:
            continue
        is_question = sentence.rstrip().endswith("?")

        # ---- leading: [fillers/prefixes] NAME ...
        j = 0
        while (j < len(toks) - 1 and toks[j][0].lower() in LEAD_WORDS
               and (toks[j + 1][0].lower() in LEAD_WORDS or cfg.is_name(toks[j + 1][0], allow_fuzzy=True))):
            j += 1
        has_prefix = any(toks[k][0].lower() in PREFIXES for k in range(j))
        word, start, end = toks[j]
        pause = sentence[end:end + 1] in PAUSE
        merged = word.lower() in cfg.merged_wakes and (j + 1 < len(toks) or pause)
        # Without a real prefix ("Inky, ..." / "So Inky, ..."), need a pause after the name or a question,
        # so that "Inky black is nice." or "So Inky said it was fine." do not trigger.
        named = cfg.is_name(word, allow_fuzzy=has_prefix) and (has_prefix or pause or is_question)
        if merged or named:
            question = _clean(sentence[end:] + " " + " ".join(sentences[i + 1:]))
            return Match("leading", question, _is_cancel(question))

        # ---- trailing: "..., NAME" or "... NAME?" (name is the last word; captions often drop the comma)
        word, start, end = toks[-1]
        if len(toks) >= 3 and cfg.is_name(word, allow_fuzzy=False):
            before = sentence[:start].rstrip()
            if before.endswith(",") or (is_question and toks[-2][0].lower() not in MENTION_WORDS):
                question = before.rstrip(",").strip()
                if is_question and not question.endswith("?"):
                    question += "?"
                return Match("trailing", question, _is_cancel(question))
    return None


def is_chat_trigger(text: str, cfg: WakeConfig) -> str | None:
    """'@inky what did Sam say?' or 'inky: summarise' in chat. Returns the question or None."""
    m = re.match(r"^\s*(@?)(\w+)\s*([:,]?)\s*(.*)$", text, re.S)
    if not m:
        return None
    at, word, sep, rest = m.groups()
    if (at or sep) and cfg.is_name(word, allow_fuzzy=False):
        return rest.strip()
    return None
