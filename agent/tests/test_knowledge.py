"""The document index (sections, hybrid search, fallback) and the knowledge MCP server's tools, with a fake
embedding model so the tests need no Ollama."""
import json

import httpx
import pytest

from inky_knowledge import knowledge_index, server
from inky_knowledge.code_index import IndexSet
from inky_knowledge.knowledge_index import KnowledgeIndex, build_index, sections

DOCS = {
    "runbook.md": "# Runbook\n\nIntro line.\n\n## Severity levels\n\nSEV2 must be acknowledged within 15 minutes.\n\n"
                  "## Escalation\n\nPage the secondary after the acknowledge time.\n",
    "errors.md": "# Error codes\n\nRN-214 means the reading buffer is over 80% full.\n",
    "notes.txt": "The aquarium closes at night.\n",
    "image.png": "not a document",
}
# a fake meaning space: each text maps to which of these topics it mentions
TOPICS = ["sev", "acknowledge", "page", "buffer", "rn-214", "night", "respond", "urgent"]
SYNONYMS = {"respond": "acknowledge", "urgent": "sev"}


def fake_embed(texts, model="fake", batch=32):
    out = []
    for t in texts:
        t = t.lower()
        v = [1.0 if (w in t or (w in SYNONYMS and SYNONYMS[w] in t) or
                     any(s in t for s, target in SYNONYMS.items() if target == w)) else 0.0 for w in TOPICS]
        n = sum(x * x for x in v) ** 0.5 or 1.0
        out.append([x / n for x in v])
    return out


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    for name, text in DOCS.items():
        (root / name).write_text(text, encoding="utf-8")
    (root / ".hidden").mkdir()
    (root / ".hidden" / "secret.md").write_text("# Secret\nshould not be indexed\n")
    return root


@pytest.fixture
def index(folder, monkeypatch):
    monkeypatch.setattr(knowledge_index, "embed", fake_embed)
    return KnowledgeIndex(build_index(folder, "demo", model="fake"))


def test_sections_follow_headings():
    chunks = sections("runbook.md", DOCS["runbook.md"])
    assert [c["heading"] for c in chunks] == [
        "runbook.md > Runbook", "runbook.md > Runbook > Severity levels", "runbook.md > Runbook > Escalation"]
    assert chunks[1]["start"] == 5 and "15 minutes" in chunks[1]["text"]


def test_only_documents_are_indexed_and_embedded(index):
    assert index.files == {"runbook.md", "errors.md", "notes.txt"}  # not the image, not hidden folders
    assert all(len(v) == len(TOPICS) for v in index.vectors)


def test_exact_codes_found_by_keywords(index):
    passages, method = index.search_passages("what does RN-214 mean")
    assert method == "hybrid" and passages[0].path == "errors.md"


def test_reworded_questions_found_by_meaning(index):
    # no shared keywords with "SEV2 must be acknowledged": only the (fake) embeddings connect them
    passages, _ = index.search_passages("how fast to respond when urgent")
    assert passages[0].heading == "runbook.md > Runbook > Severity levels"


def test_falls_back_to_keywords_when_ollama_is_down(index, monkeypatch):
    def down(*a, **k):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(knowledge_index, "embed", down)
    passages, method = index.search_passages("RN-214")
    assert method == "keywords" and passages[0].path == "errors.md"


@pytest.fixture
def served(index, tmp_path, monkeypatch):
    directory = tmp_path / "indexes"
    directory.mkdir()
    data = {"name": index.name, "root": str(index.root), "kind": "knowledge", "embed_model": "fake",
            "chunks": index.chunks}
    (directory / "demo.json").write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(server, "_knowledge", IndexSet(directory, KnowledgeIndex))


def test_search_knowledge_tool_cites_path_and_section(served):
    result = server.search_knowledge("SEV2 acknowledge")
    top = result["passages"][0]
    assert result["status"] == "ok" and result["search"] == "keywords + meaning"
    assert (top["path"], top["section"]) == ("runbook.md", "runbook.md > Runbook > Severity levels")


def test_read_source_tool(served):
    result = server.read_source("errors.md", start_line=3, end_line=3)
    assert result["text"] == "RN-214 means the reading buffer is over 80% full." and result["total_lines"] == 3


@pytest.mark.parametrize("path", ["image.png", ".hidden/secret.md", "../docs/errors.md"])
def test_read_source_only_reads_indexed_documents(served, path):
    assert server.read_source(path)["status"] == "error"


def test_unknown_source(served):
    assert "Indexed: demo" in server.search_knowledge("x", source="other")["error"]


def test_server_exposes_only_read_only_tools():
    import asyncio
    tools = asyncio.run(server.server.list_tools())
    assert {t.name for t in tools} == {"list_sources", "search_knowledge", "read_source", "search_code",
                                       "read_code", "list_commits", "show_commit"}
    assert all(t.annotations and t.annotations.read_only_hint for t in tools)


# ---------- the knowledge agent's "chime in on X's question" lookup ----------

PROMPT = '''Sam said out loud at 10:05:00 UTC: "can you chime in on Ana's question"

Transcript from the 2 minutes before the question (spoken, and typed lines marked (chat)):
[10:03:10] Ana (chat): what does RN-214 mean?
[10:03:40] Sam: Good question, no idea. Who knows the on-call rota?
[10:04:10] Lee: We should check the docs.'''


def referenced(question):
    pytest.importorskip("google.adk")
    from knowledge_agent.agent import referenced_question
    return referenced_question(question, PROMPT)


def test_chime_in_finds_the_named_persons_question():
    assert referenced("can you chime in on Ana's question") == "what does RN-214 mean?"


def test_last_question_without_a_name_is_the_latest_one():
    assert referenced("Inky, can you answer the last question?") == "Who knows the on-call rota?"


def test_ordinary_questions_are_searched_as_asked():
    assert referenced("what does RN-305 mean") is None
