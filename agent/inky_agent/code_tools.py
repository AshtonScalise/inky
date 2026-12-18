"""Code tools: search and read the repositories indexed with `python -m inky_agent.code_index <repo>`."""
from __future__ import annotations

from .code_index import IndexSet

MAX_CHARS = 12_000
_indexes = IndexSet()


def _repos() -> str:
    return ", ".join(i.name for i in _indexes.indexes()) or "none"


def search_code(query: str, repo: str = "") -> dict:
    """Search the indexed code repositories for files and lines about a topic, e.g. "wake word detection",
    "webhook signature", "WakeDetector". Use it for questions like "where is X handled" or "how does Y work".
    Then use read_code to see more of a promising file.

    Args:
        query: words, identifiers or a short description of what to find.
        repo: only search this repository (empty = all indexed repositories).

    Returns:
        {"status": "ok", "matches": [{"repo", "path", "lines": "start-end", "code"}]} or an error.
    """
    indexes = [i for i in _indexes.indexes() if not repo or i.name == repo]
    if not indexes:
        return {"status": "error", "error": f"No index for {repo or 'any repository'}. Indexed: {_repos()}."}
    hits = sorted((h for i in indexes for h in i.search(query)), key=lambda h: h.score, reverse=True)[:5]
    matches, used = [], 0
    for h in hits:
        code = h.text[:MAX_CHARS - used]
        used += len(code)
        matches.append({"repo": h.repo, "path": h.path, "lines": f"{h.start}-{h.end}", "code": code})
    return {"status": "ok", "matches": matches} if matches else {"status": "ok", "matches": [],
                                                                  "note": "No matches; try other words."}


def read_code(path: str, repo: str = "", start_line: int = 1, end_line: int = 0) -> dict:
    """Read lines of a file from an indexed repository (at most 200 lines at a time).

    Args:
        path: the file path as search_code returned it, e.g. "bot_service/app/wake/matcher.py".
        repo: the repository name from search_code (empty = the only or first one that has the file).
        start_line: first line to read (1-based).
        end_line: last line to read (0 = 200 lines from start_line).
    """
    for index in [i for i in _indexes.indexes() if not repo or i.name == repo]:
        try:
            text, start, end, total = index.read(path, start_line, end_line)
        except KeyError:
            continue
        except OSError as exc:
            return {"status": "error", "error": f"Could not read {path}: {exc}"}
        return {"status": "ok", "repo": index.name, "path": path, "lines": f"{start}-{end}", "total_lines": total,
                "code": text[:MAX_CHARS]}
    return {"status": "error", "error": f"{path} is not in an indexed repository. Indexed: {_repos()}."}
