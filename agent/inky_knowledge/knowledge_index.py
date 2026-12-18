"""A local document index for RAG: keyword (BM25) and meaning (embeddings) search over a folder of documents.

    agent/.venv/Scripts/inky-knowledge-index samples/knowledge --name marrowfield

Markdown is split at its headings, so each chunk is one section and remembers where it sits ("file > heading").
Embeddings come from a local Ollama model (INKY_EMBED_MODEL, default nomic-embed-text), so documents never leave
the machine. Search combines both rankings (reciprocal rank fusion): keywords catch exact names and codes such as
"RN-214", embeddings catch questions worded differently from the text. If Ollama is down, search falls back to
keywords only.

Indexes are JSON files in INKY_KNOWLEDGE_INDEX_DIR (default agent/.index/knowledge), reloaded when they change.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from .code_index import CodeIndex, IndexSet

INDEX_DIR = Path(os.getenv("INKY_KNOWLEDGE_INDEX_DIR", Path(__file__).resolve().parents[1] / ".index" / "knowledge"))
# 127.0.0.1, not localhost: on Windows "localhost" tries IPv6 first and costs ~2 s per request before falling back
OLLAMA_URL = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
if "://" not in OLLAMA_URL:
    OLLAMA_URL = f"http://{OLLAMA_URL}"
EMBED_MODEL = os.getenv("INKY_EMBED_MODEL", "nomic-embed-text")
SUFFIXES = {".md", ".markdown", ".txt", ".rst"}
MAX_SECTION_LINES, STEP = 40, 30
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
# nomic-embed-text is trained with these task prefixes; other models simply see a few extra words
DOC_PREFIX, QUERY_PREFIX = "search_document: ", "search_query: "


def embed(texts: list[str], model: str = EMBED_MODEL, batch: int = 32) -> list[list[float]]:
    """Unit-length embedding vectors from the local Ollama server."""
    out = []
    with httpx.Client(timeout=120) as client:
        for i in range(0, len(texts), batch):
            resp = client.post(f"{OLLAMA_URL}/api/embed", json={"model": model, "input": texts[i:i + batch]})
            resp.raise_for_status()
            for v in resp.json()["embeddings"]:
                norm = math.sqrt(sum(x * x for x in v)) or 1.0
                out.append([round(x / norm, 5) for x in v])
    return out


def sections(rel: str, text: str) -> list[dict]:
    """Chunks of one document: one per Markdown section (long sections split with overlap), each with its heading
    trail, e.g. 'oncall-runbook.md > On-call runbook > Severity levels'."""
    lines = text.splitlines()
    starts, trail = [], []
    for i, line in enumerate(lines):
        if m := _HEADING.match(line):
            level = len(m.group(1))
            trail = trail[:level - 1] + [m.group(2)]
            starts.append((i, " > ".join([rel, *trail])))
    if not starts or starts[0][0] != 0:
        starts.insert(0, (0, rel))
    chunks = []
    for n, (begin, heading) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else len(lines)
        for s in range(begin, max(end, begin + 1), STEP):
            body = "\n".join(lines[s:min(s + MAX_SECTION_LINES, end)])
            if body.strip() and not _HEADING.fullmatch(body.strip()):
                chunks.append({"path": rel, "heading": heading, "start": s + 1,
                               "end": min(s + MAX_SECTION_LINES, end), "text": body})
            if s + MAX_SECTION_LINES >= end:
                break
    return chunks


def build_index(folder: Path, name: str | None = None, model: str = EMBED_MODEL) -> dict:
    folder = folder.resolve()
    chunks = []
    for p in sorted(folder.rglob("*")):
        if p.is_file() and p.suffix.lower() in SUFFIXES and not any(part.startswith(".") for part in p.parts):
            chunks += sections(p.relative_to(folder).as_posix(), p.read_text(encoding="utf-8", errors="replace"))
    vectors = embed([DOC_PREFIX + c["heading"] + "\n" + c["text"] for c in chunks], model) if chunks else []
    for c, v in zip(chunks, vectors):
        c["vector"] = v
    return {"name": name or folder.name, "root": str(folder), "kind": "knowledge", "embed_model": model,
            "built_at": time.strftime("%Y-%m-%d %H:%M:%S"), "chunks": chunks}


@dataclass
class Passage:
    source: str
    path: str
    heading: str
    start: int
    end: int
    score: float
    text: str


class KnowledgeIndex(CodeIndex):
    """A CodeIndex (BM25 keyword search, safe reads) plus embedding vectors for meaning search."""

    def __init__(self, data: dict):
        super().__init__(data)
        self.embed_model = data.get("embed_model", EMBED_MODEL)
        self.vectors = [c.get("vector") for c in self.chunks]

    def search_passages(self, query: str, top_k: int = 5, query_vector: list[float] | None = None
                        ) -> tuple[list[Passage], str]:
        """Best passages and the method used: 'hybrid', or 'keywords' if embeddings were unavailable."""
        keyword_rank = [(h.path, h.start) for h in self.search(query, top_k=20)]
        meaning_rank, method = [], "keywords"
        if any(self.vectors):  # an index built without embeddings is searched by keywords alone
            try:
                qv = query_vector or embed([QUERY_PREFIX + query], self.embed_model)[0]
                scored = [(sum(a * b for a, b in zip(qv, v)), i) for i, v in enumerate(self.vectors) if v]
                meaning_rank = [(self.chunks[i]["path"], self.chunks[i]["start"])
                                for _, i in sorted(scored, reverse=True)[:20]]
                method = "hybrid"
            except (httpx.HTTPError, KeyError, ValueError):
                pass
        fused: dict[tuple[str, int], float] = {}
        for ranking in (keyword_rank, meaning_rank):
            for r, key in enumerate(ranking):
                fused[key] = fused.get(key, 0.0) + 1.0 / (60 + r)
        by_key = {(c["path"], c["start"]): c for c in self.chunks}
        passages = []
        for key, score in sorted(fused.items(), key=lambda kv: kv[1], reverse=True)[:top_k]:
            c = by_key[key]
            passages.append(Passage(self.name, c["path"], c.get("heading", c["path"]), c["start"], c["end"],
                                    round(score * 1000, 2), c["text"]))
        return passages, method


def knowledge_set(directory: Path = INDEX_DIR) -> IndexSet:
    """Every knowledge index in a directory, reloaded when a file changes."""
    return IndexSet(directory, KnowledgeIndex)


def main() -> None:
    parser = argparse.ArgumentParser(description="Index a folder of documents for the knowledge tools.")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--name", help="name the agent will use for this knowledge source (default: folder name)")
    parser.add_argument("--model", default=EMBED_MODEL, help=f"Ollama embedding model (default {EMBED_MODEL})")
    args = parser.parse_args()
    t0 = time.monotonic()
    data = build_index(args.folder, args.name, args.model)
    INDEX_DIR.mkdir(parents=True, exist_ok=True)
    out = INDEX_DIR / f"{data['name']}.json"
    out.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    files = len({c["path"] for c in data["chunks"]})
    print(f"indexed {data['name']}: {files} documents, {len(data['chunks'])} sections, embedded with {args.model} "
          f"in {time.monotonic() - t0:.1f}s -> {out}")


if __name__ == "__main__":
    main()
