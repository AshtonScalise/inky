"""Turn the agent's Markdown into what each meeting chat can show.

Teams chat accepts a small HTML subset (<p> <br> <b> <i> <a>); Google Meet and Zoom chat take plain text. Without
this, "**bold**", "`code`" and "- bullets" arrive in the meeting as raw symbols.
"""
from __future__ import annotations

import html
import re

_FENCE = re.compile(r"^\s*```")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_BULLET = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_NUMBERED = re.compile(r"^(\s*)(\d+)[.)]\s+(.*)$")
_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_ITALIC = re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])")  # *x*, not _x_: identifiers have underscores
_CODE = re.compile(r"`([^`]+)`")
_BREAK_TAG = re.compile(r"<\s*(?:br|/?p|/?div|/?li)\b[^>]*>", re.I)  # tags that separate words
_TAG = re.compile(r"<[^>]+>")                                          # the rest (b, i, a, span) don't


def _blocks(md: str) -> list[list[tuple[str, bool]]]:
    """Paragraphs (split on blank lines) of (line, is_code) with headings and list markers already rewritten."""
    blocks, current, in_code = [], [], False
    for raw in md.strip().splitlines():
        if _FENCE.match(raw):
            in_code = not in_code
            continue
        if in_code:
            current.append((raw.rstrip(), True))
            continue
        if not raw.strip():
            if current:
                blocks.append(current)
                current = []
            continue
        line = raw.rstrip()
        if m := _HEADING.match(line):
            line = f"**{m.group(1)}**"
        elif m := _BULLET.match(line):
            line = f"{m.group(1)}• {m.group(2)}"
        elif m := _NUMBERED.match(line):
            line = f"{m.group(1)}{m.group(2)}. {m.group(3)}"
        current.append((line, False))
    if current:
        blocks.append(current)
    return blocks


def _inline_html(line: str) -> str:
    links: list[str] = []

    def keep_link(m: re.Match) -> str:  # links first, so their URLs aren't touched by the other rules
        links.append(f'<a href="{html.escape(m.group(2))}">{html.escape(m.group(1), quote=False)}</a>')
        return f"\0{len(links) - 1}\0"

    text = html.escape(_LINK.sub(keep_link, line), quote=False)
    text = _CODE.sub(r"\1", text)
    text = _BOLD.sub(lambda m: f"<b>{m.group(1) or m.group(2)}</b>", text)
    text = _ITALIC.sub(r"<i>\1</i>", text)
    return re.sub(r"\0(\d+)\0", lambda m: links[int(m.group(1))], text)


def to_teams_html(md: str) -> str:
    """Markdown -> the HTML subset Teams chat renders; everything else is escaped, so it shows as text."""
    paragraphs = []
    for block in _blocks(md):
        lines = [html.escape(line, quote=False).replace("  ", "&nbsp; ") if code else _inline_html(line)
                 for line, code in block]
        paragraphs.append("<br>".join(lines))
    # Teams draws <p> blocks with no gap between them, so paragraphs are separated by an empty line instead
    return "<p>" + "<br><br>".join(paragraphs) + "</p>" if paragraphs else ""


def to_plain(md: str) -> str:
    """Markdown -> plain text for chats without formatting: markers dropped, links as 'text (url)'."""
    out = []
    for block in _blocks(md):
        lines = []
        for line, code in block:
            if not code:
                line = _LINK.sub(r"\1 (\2)", line)
                line = _CODE.sub(r"\1", line)
                line = _BOLD.sub(lambda m: m.group(1) or m.group(2), line)
                line = _ITALIC.sub(r"\1", line)
            lines.append(line)
        out.append("\n".join(lines))
    return "\n\n".join(out)


def for_platform(platform: str | None, md: str) -> str:
    """The agent's answer, formatted for the meeting's chat."""
    return to_teams_html(md) if platform == "teams" else to_plain(md)


def comparable(text: str) -> str:
    """Text with tags, entities and whitespace differences removed, to match a sent message with its echo
    (a platform may echo HTML back as rendered text, or the other way round)."""
    return " ".join(html.unescape(_TAG.sub("", _BREAK_TAG.sub(" ", text))).split())
