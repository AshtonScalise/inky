"""Code tools: search, read and browse the history of the repositories indexed with `inky-index <repo>`.

History comes from the local clone with plain git (no tokens, nothing leaves the machine), so it shows what
has been pulled into that clone."""
from __future__ import annotations

import re
import subprocess

from .code_index import INDEX_DIR, CodeIndex, IndexSet
from .knowledge_index import KnowledgeIndex

MAX_CHARS = 12_000
_indexes = IndexSet(INDEX_DIR, KnowledgeIndex)  # KnowledgeIndex: keyword + meaning search when embedded
# a commit id, HEAD~2, a tag or branch: starts alphanumeric, so it can never be read as a git option
_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/~^-]{0,99}$")


def _repos() -> str:
    return ", ".join(i.name for i in _indexes.indexes()) or "none"


def _pick(repo: str) -> CodeIndex | dict:
    """The named repository's index (or the first one if no name), else an error result."""
    index = _indexes.get(repo) if repo else next(iter(_indexes.indexes()), None)
    return index or {"status": "error", "error": f"No index for {repo or 'any repository'}. Indexed: {_repos()}."}


def _git(index: CodeIndex, *args: str) -> str:
    """Run a read-only git command in the repository; raises RuntimeError with git's message on failure."""
    result = subprocess.run(["git", "-C", str(index.root), *args], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=15)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"git {args[0]} failed")
    return result.stdout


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
    # keywords + meaning when the index has embeddings (inky-index with Ollama running), keywords otherwise
    hits = sorted((h for i in indexes for h in i.search_passages(query)[0]), key=lambda h: h.score, reverse=True)[:5]
    matches, used = [], 0
    for h in hits:
        code = h.text[:MAX_CHARS - used]
        used += len(code)
        matches.append({"repo": h.source, "path": h.path, "lines": f"{h.start}-{h.end}", "code": code})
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


def list_commits(repo: str = "", limit: int = 10, skip: int = 0, search: str = "", since: str = "",
                 until: str = "", author: str = "", path: str = "", oldest_first: bool = False) -> dict:
    """List commits of an indexed repository (newest first by default): id, who, when, the message and the files
    changed. With no filters it gives the most recent commits ("what changed recently"). The filters reach any
    commit in the history: "the commit that added X" (search), "last week" (since), "who last touched X" (path),
    "the first commit" (oldest_first). Then use show_commit for what one commit actually changed.

    Args:
        repo: the repository name (empty = the first indexed repository).
        limit: how many commits, 1-50.
        skip: skip this many (newest) commits first, to page further back.
        search: key words of the commit message, in any order (case-insensitive); commits with all of
            them, or else with some of them.
        since: only commits after this, e.g. "yesterday", "2 weeks ago", "2026-12-01".
        until: only commits before this, same forms as since.
        author: only commits by this author (part of the name is enough).
        path: only commits that touched this file or folder, e.g. "bot_service/app/wake".
        oldest_first: list from the first commit forwards.
    """
    index = _pick(repo)
    if isinstance(index, dict):
        return index
    words = [_stem(w) for w in search.split()]
    commits = _log(index, words, "--all-match", limit, skip, since, until, author, path, oldest_first)
    note = ""
    if isinstance(commits, list) and not commits and len(words) > 1:
        # nothing has every word: settle for commits with any of them ("formatting Teams" -> "Format answers")
        commits = _log(index, words, "", limit, skip, since, until, author, path, oldest_first)
        note = "No commit has all the search words; these have some of them."
    if isinstance(commits, dict):
        return commits
    if oldest_first:
        commits = commits[max(0, int(skip)):][:max(1, min(int(limit), 50))]
    if not commits:
        return {"status": "ok", "repo": index.name, "commits": [], "note": "No commits match; try fewer or other filters."}
    return {"status": "ok", "repo": index.name, "commits": commits} | ({"note": note} if note else {})


def _stem(word: str) -> str:
    """"formatting" -> "format", "fixed" -> "fix", "Teams" -> "Team": commit messages use other forms of a word."""
    w = word.strip(".,;:!?\"'()")
    for suffix in ("ting", "ing", "ied", "ed", "es", "s"):
        if w.lower().endswith(suffix) and len(w) - len(suffix) >= 3:
            return w[: -len(suffix)]
    return w


def _log(index, words, match, limit, skip, since, until, author, path, oldest_first) -> list | dict:
    args = ["log", "--format=%x1e%h%x1f%an%x1f%aI%x1f%s", "--name-only", "-i", "--fixed-strings"]
    if oldest_first:  # git applies -n before --reverse, so page manually
        args.append("--reverse")
    else:
        args += [f"-n{max(1, min(int(limit), 50))}", f"--skip={max(0, int(skip))}"]
    args += [f"--grep={w}" for w in words if w] + ([match] if match and words else [])
    for flag, value in (("--since", since), ("--until", until), ("--author", author)):
        if value:
            args.append(f"{flag}={value}")
    args.append("--")
    if path:
        args.append(path.replace("\\", "/"))
    try:
        out = _git(index, *args)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        return {"status": "error", "error": f"Could not read the history of {index.name}: {exc}"}
    commits = []
    for record in filter(str.strip, out.split("\x1e")):
        head, _, files = record.partition("\n")
        sha, who, date, subject = head.split("\x1f", 3)
        changed = [f for f in files.splitlines() if f.strip()]
        commits.append({"commit": sha, "author": who, "date": date, "message": subject,
                        "files": changed[:15] + ([f"... and {len(changed) - 15} more"] if len(changed) > 15 else [])})
    return commits


def show_commit(commit: str, repo: str = "") -> dict:
    """Show any commit of an indexed repository: its full message, the files changed and the diff (shortened
    when long). Use it to explain what a commit actually changed.

    Args:
        commit: a commit id from list_commits (e.g. "63c8fb0"), "HEAD" for the latest, "HEAD~1" for the one
            before it, or a tag or branch name.
        repo: the repository name (empty = the first indexed repository).
    """
    index = _pick(repo)
    if isinstance(index, dict):
        return index
    if not _REF.match(commit.strip()):
        return {"status": "error", "error": f"{commit!r} is not a commit id; get one from list_commits."}
    try:
        out = _git(index, "show", "--stat", "--patch", "--format=commit %h%nAuthor: %an%nDate: %aI%n%n%B",
                   commit.strip(), "--")
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        return {"status": "error", "error": f"Could not show {commit} in {index.name}: {exc}"}
    shortened = len(out) > MAX_CHARS
    return {"status": "ok", "repo": index.name, "commit": out[:MAX_CHARS],
            **({"note": "Diff shortened; use read_code for whole files."} if shortened else {})}