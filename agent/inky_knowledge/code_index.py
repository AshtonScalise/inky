"""A small, local code search index for the agent's code tools (no extra dependencies, nothing leaves the machine).

Build one index per repository; only files git tracks are indexed, so ignored files such as .env never are:

    agent/.venv/Scripts/inky-index C:/path/to/repo [--name inky]

Indexes are JSON files in INKY_CODE_INDEX_DIR (default agent/.index), picked up by a running agent without a
restart; re-run the command to refresh one. Search is BM25 keyword ranking over overlapping chunks of lines;
identifiers are split ("find_wake", "WakeDetector" also match "wake"). Reads always show the file as it is now.

This is a deliberately simple sample: swap CodeIndex for embeddings or a hosted search (e.g. Vertex AI Search)
when keyword search stops being enough; the two tools in code_tools.py stay the same.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

INDEX_DIR = Path(os.getenv("INKY_CODE_INDEX_DIR", Path(__file__).resolve().parents[1] / ".index"))
CHUNK_LINES, CHUNK_STEP = 40, 30
MAX_FILE_BYTES = 256_000
MAX_READ_LINES = 200
CODE_SUFFIXES = {".py", ".ps1", ".sh", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".kt", ".cs", ".rb",
                 ".php", ".c", ".h", ".cpp", ".hpp", ".swift", ".scala", ".sql", ".toml", ".yaml", ".yml"}
_TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*$|_test\.[a-z]+$|\.(test|spec)\.[a-z]+$")
SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg", ".pdf", ".zip", ".gz", ".db", ".lock", ".min.js"}
SKIP_NAMES = re.compile(r"(^|/)(\.env(\..*)?|.*\.(pem|key|p12|pfx))$", re.I)  # in case one was ever committed
STOPWORDS = {"the", "a", "an", "and", "or", "of", "to", "in", "is", "it", "for", "on", "with", "as", "be", "this",
             "that", "by", "at", "from", "if", "not", "are", "was", "self", "none", "return", "import", "def",
             # question words: "where do we ..." would otherwise match every comment that says "we"
             "where", "what", "how", "why", "when", "which", "who", "do", "does", "did", "we", "our", "us", "you",
             "your", "can", "could", "should", "would", "there", "here", "about"}


def tokens(text: str) -> list[str]:
    """Words and identifier parts, lowercased: 'find_wake(WakeConfig)' -> find_wake find wake wakeconfig wake config."""
    out = []
    for word in re.findall(r"[A-Za-z_][A-Za-z0-9_]*|\d+", text):
        parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", word)
        out.append(word.lower())
        if len(parts) > 1:
            out.extend(p.lower() for p in parts)
    return [t.strip("_") for t in out if len(t.strip("_")) > 1 and t not in STOPWORDS]


def _tracked_files(repo: Path) -> list[str]:
    result = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"], capture_output=True, check=True)
    return [p for p in result.stdout.decode("utf-8").split("\0") if p]


def _indexable(repo: Path, rel: str) -> str | None:
    """The file's text if it should be indexed, else None."""
    p = repo / rel
    if SKIP_NAMES.search(rel) or any(rel.lower().endswith(s) for s in SKIP_SUFFIXES):
        return None
    if not p.is_file() or p.stat().st_size > MAX_FILE_BYTES:
        return None
    data = p.read_bytes()
    if b"\0" in data[:4096]:
        return None  # binary
    return data.decode("utf-8", errors="replace")


def build_index(repo: Path, name: str | None = None, embed: bool = False) -> dict:
    """Index a repository's tracked files. With embed=True each chunk also gets an embedding vector from the local
    Ollama server, so search_code can match by meaning as well as keywords (skipped if Ollama is unavailable)."""
    repo = repo.resolve()
    chunks = []
    for rel in _tracked_files(repo):
        text = _indexable(repo, rel)
        if text is None:
            continue
        lines = text.splitlines()
        for start in range(0, max(len(lines), 1), CHUNK_STEP):
            body = "\n".join(lines[start:start + CHUNK_LINES])
            if body.strip():
                chunks.append({"path": rel, "start": start + 1, "end": min(start + CHUNK_LINES, len(lines)),
                               "text": body})
            if start + CHUNK_LINES >= len(lines):
                break
    commit = subprocess.run(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"], capture_output=True, text=True)
    data = {"name": name or repo.name, "root": str(repo), "commit": commit.stdout.strip(),
            "built_at": time.strftime("%Y-%m-%d %H:%M:%S"), "chunks": chunks}
    if embed and chunks:
        from .knowledge_index import DOC_PREFIX, EMBED_MODEL, embed as embed_texts  # needs Ollama
        try:
            vectors = embed_texts([f"{DOC_PREFIX}{c['path']}\n{c['text']}" for c in chunks])
        except Exception as exc:  # Ollama not running or model missing: keyword search still works
            print(f"no embeddings ({type(exc).__name__}: {exc}); keyword search only")
        else:
            for c, v in zip(chunks, vectors):
                c["vector"] = v
            data["embed_model"] = EMBED_MODEL
    return data


@dataclass
class Hit:
    repo: str
    path: str
    start: int
    end: int
    score: float
    text: str


class CodeIndex:
    """One repository's index, ready to search (BM25, k1=1.5, b=0.75)."""

    def __init__(self, data: dict):
        self.name, self.root, self.commit = data["name"], Path(data["root"]).resolve(), data.get("commit", "")
        self.chunks = data["chunks"]
        self.files = {c["path"] for c in self.chunks}
        # the path counts as part of each chunk, so "matcher" finds wake/matcher.py
        self._tf = [Counter(tokens(c["path"] + "\n" + c["text"])) for c in self.chunks]
        self._len = [sum(tf.values()) for tf in self._tf]
        self._avg = sum(self._len) / max(len(self._len), 1)
        df = Counter(t for tf in self._tf for t in tf)
        n = len(self.chunks)
        self._idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}

    @classmethod
    def load(cls, path: Path) -> "CodeIndex":
        return cls(json.loads(path.read_text(encoding="utf-8")))

    def search(self, query: str, top_k: int = 5) -> list[Hit]:
        q = set(tokens(query))
        scored = []
        for i, tf in enumerate(self._tf):
            s = 0.0
            for t in q & tf.keys():
                f = tf[t]
                s += self._idf[t] * f * 2.5 / (f + 1.5 * (0.25 + 0.75 * self._len[i] / self._avg))
            if s > 0:
                # prefer source over docs and tests: plans, notes and tests describe a feature in the same words
                # and otherwise win "where is X done" questions over the code that does X
                path = self.chunks[i]["path"]
                if Path(path).suffix.lower() in CODE_SUFFIXES and not _TEST_PATH.search(path):
                    s *= 1.5
                scored.append((s, i))
        hits, seen = [], set()
        for s, i in sorted(scored, reverse=True):
            c = self.chunks[i]
            if (c["path"], c["start"] // CHUNK_LINES) in seen:
                continue  # overlapping windows of the same spot
            seen.add((c["path"], c["start"] // CHUNK_LINES))
            hits.append(Hit(self.name, c["path"], c["start"], c["end"], round(s, 2), c["text"]))
            if len(hits) == top_k:
                break
        return hits

    def read(self, path: str, start: int = 1, end: int = 0) -> tuple[str, int, int, int]:
        """Lines start..end (1-based, inclusive) of an indexed file, as it is on disk now.
        Returns (text, start, end, total_lines). Only indexed files can be read."""
        path = path.replace("\\", "/").removeprefix("./")
        if path not in self.files:
            raise KeyError(f"{path} is not in the {self.name} index")
        full = (self.root / path).resolve()
        if self.root not in full.parents:
            raise KeyError(f"{path} is outside the repository")
        lines = full.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, start)
        end = min(len(lines), end if end >= start else start + MAX_READ_LINES - 1, start + MAX_READ_LINES - 1)
        return "\n".join(lines[start - 1:end]), start, end, len(lines)


class IndexSet:
    """Every index in a directory, reloaded when a file changes (so a rebuild needs no agent restart)."""

    def __init__(self, directory: Path = INDEX_DIR, index_class: type[CodeIndex] = CodeIndex):
        self.directory = directory
        self.index_class = index_class
        self._loaded: dict[Path, tuple[float, CodeIndex]] = {}

    def indexes(self) -> list[CodeIndex]:
        files = sorted(self.directory.glob("*.json")) if self.directory.is_dir() else []
        for f in files:
            mtime = f.stat().st_mtime
            if f not in self._loaded or self._loaded[f][0] != mtime:
                self._loaded[f] = (mtime, self.index_class.load(f))
        return [self._loaded[f][1] for f in files]

    def get(self, repo: str) -> CodeIndex | None:
        return next((i for i in self.indexes() if i.name == repo), None)


def main() -> None:
    parser = argparse.ArgumentParser(description="Index a git repository for the agent's code tools.")
    parser.add_argument("repo", type=Path)
    parser.add_argument("--name", help="name the agent will use for this repo (default: folder name)")
    parser.add_argument("--no-embed", action="store_true", help="keywords only: skip embeddings (no Ollama needed)")
    args = parser.parse_args()
    data = build_index(args.repo, args.name, embed=not args.no_embed)
    INDEX_DIR.mkdir(parents=True, exist_ok=True)
    out = INDEX_DIR / f"{data['name']}.json"
    out.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    files = len({c['path'] for c in data['chunks']})
    search = "keywords + meaning" if data.get("embed_model") else "keywords"
    print(f"indexed {data['name']} @ {data['commit']}: {files} files, {len(data['chunks'])} chunks ({search}) -> {out}")


if __name__ == "__main__":
    main()
