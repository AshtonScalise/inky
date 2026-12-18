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
    assert referenced("can you chime in on Ana's question") == ("Ana", "what does RN-214 mean?")


def test_last_question_without_a_name_is_the_latest_one():
    assert referenced("Inky, can you answer the last question?") == ("Sam", "Who knows the on-call rota?")


def test_ordinary_questions_are_searched_as_asked():
    assert referenced("what does RN-305 mean") is None


LIVE = '''alexg said out loud at 07:18:27 UTC: "can you answer my last question."

Transcript from the 2 minutes before the question (spoken, and typed lines marked (chat)):
[07:16:00] Sam Host (chat): does anyone know how often we recalibrate the dissolved oxygen probes?
[07:17:49] alexg: So I was out at the shops earlier.
[07:18:00] alexg: The bus was late, so I was just wondering what is the last commit you made to the repo? Where are we?
[07:18:09] alexg: Where should we go from here?
[07:18:14] alexg: Hey Anki, can you answer my last question?'''


def test_my_last_question_is_the_askers_whole_question_without_earlier_tries():
    pytest.importorskip("google.adk")
    from knowledge_agent.agent import referenced_question
    who, found = referenced_question("can you answer my last question.", LIVE)
    assert who == "alexg" and found.startswith("The bus was late") and found.endswith("Where are we? Where should we go from here?")
    assert "last commit" in found and "Anki" not in found


# ---------- tidying the local model's answers for the chat panel ----------

def tidy_answer(text):
    pytest.importorskip("google.adk")
    from knowledge_agent.agent import tidy_answer as tidy
    return tidy(text)


def test_source_lines_become_one_footer_of_real_sources():
    answer = ("Recalibrate every **14 days**.\n\n"
              "Source: *calibration-guide.md*, **Sensor calibration guide > When to recalibrate** table.")
    assert tidy_answer(answer) == ("Recalibrate every **14 days**.\n\n"
                                   "*Source: calibration-guide.md, Sensor calibration guide › When to recalibrate table*")


def test_made_up_sources_and_links_are_dropped():
    answer = ("Not in the docs.\n\nSource: Review of all search results for relevance to \"traffic\".\n"
              "See [release-process.md](https://example.com/release-process.md).")
    assert tidy_answer(answer) == "Not in the docs.\n\nSee release-process.md."


def test_several_sources():
    answer = "Re-provision the hub.\nSources: error-codes.md > RN codes; commit 3741bb4"
    assert tidy_answer(answer).endswith("*Source: error-codes.md › RN codes; commit 3741bb4*")


def test_source_paths_keep_underscores_and_brackets():
    answer = ("Checked in main.py. Source: bot_service/app/main.py > lines 241-260; "
              "security-policy.md > Security policy (summary)")
    assert tidy_answer(answer) == ("Checked in main.py.\n\n*Source: bot_service/app/main.py, lines 241-260; "
                                   "security-policy.md › Security policy (summary)*")


def test_answers_to_someone_elses_question_start_with_their_name():
    pytest.importorskip("google.adk")
    from knowledge_agent.agent import address
    assert address("Sam: no commit fixed that.", "John") == "John: no commit fixed that."
    assert address("Yes, in 076d8fb.", "John") == "John: Yes, in 076d8fb."
    assert address("RN-305 means a bad signature.", "") == "RN-305 means a bad signature."


# ---------- the local model lists the questions, pick_question chooses ----------

MONOLOGUE = '''alexg said out loud at 07:37:51 UTC: "could you answer the question I asked earlier?"

Transcript from the 2 minutes before the question:
[07:37:07] alexg: Can you confirm my voice is being picked up?
[07:37:28] alexg: I was wondering what's the code freeze time for the release train anyway. Then lunch.
[07:37:40] John Reyes: Sam, did you fix the formatting?
[07:37:47] alexg: Was mostly emails and a long call about budgets.'''


@pytest.fixture
def agent_module(monkeypatch):
    pytest.importorskip("google.adk")
    from knowledge_agent import agent
    monkeypatch.setattr(agent, "LOCAL", True)
    return agent


def model_listing(agent, monkeypatch, questions):
    prompts = []

    async def model(prompt):
        prompts.append(prompt)
        return json.dumps({"questions": [{"line": i, "question": q} for i, q in questions]})
    monkeypatch.setattr(agent, "_ask_local", model)
    return prompts


def find(agent, request, message=MONOLOGUE):
    import asyncio
    return asyncio.run(agent.find_earlier_question(request, message))


def test_meeting_remarks_and_invented_questions_are_skipped(agent_module, monkeypatch):
    model_listing(agent_module, monkeypatch, [
        (0, "Can you confirm my voice is being picked up?"), (1, "What is the code freeze time?"),
        (2, "Did Sam fix the formatting?"), (3, "What was the call about?")])   # line 3 is a statement
    assert find(agent_module, "could you answer the question I asked earlier?") == (
        "alexg", "What is the code freeze time?")   # "I": the asker's; not John's, not the mic check


def test_named_persons_latest_question(agent_module, monkeypatch):
    model_listing(agent_module, monkeypatch, [(1, "What is the code freeze time?"), (2, "Did Sam fix the formatting?")])
    assert find(agent_module, "can you chime in on John's question") == ("John Reyes", "Did Sam fix the formatting?")


def test_a_hint_picks_among_several(agent_module):
    lines = [("alexg", "I wondered what does error RN-305 mean?"), ("alexg", "why is traffic bad on Fridays?"),
             ("alexg", "who leaves a shopping cart in the car park?")]
    listed = [{"line": 0, "question": "What does error RN-305 mean?"}, {"line": 1, "question": "Why is traffic bad?"},
              {"line": 2, "question": "Who leaves a shopping cart in the car park?"}]
    assert agent_module.pick_question("can you answer my question about the error", lines, listed, {"alexg"}) == (
        "alexg", "What does error RN-305 mean?")
    assert agent_module.pick_question("can you answer my last question", lines, listed, {"alexg"}) == (
        "alexg", "Why is traffic bad? Who leaves a shopping cart in the car park?")  # at most two lines


def test_a_question_over_several_captions_is_joined(agent_module):
    lines = [("alexg", "what is the last commit? Where are we?"), ("alexg", "Where should we go from here?")]
    listed = [{"line": 0, "question": "What is the last commit?"}, {"line": 0, "question": "Where are we?"},
              {"line": 1, "question": "Where should we go from here?"}]
    assert agent_module.pick_question("my last question", lines, listed, {"alexg"}) == (
        "alexg", "What is the last commit? Where are we? Where should we go from here?")


def test_falls_back_to_question_marks_when_the_model_is_unavailable(agent_module, monkeypatch):
    import httpx

    async def down(prompt):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(agent_module, "_ask_local", down)
    assert find(agent_module, "can you chime in on John's question") == ("John Reyes", "Sam, did you fix the formatting?")


def test_ordinary_questions_skip_the_lookup(agent_module, monkeypatch):
    async def model(prompt):
        raise AssertionError("should not be called")
    monkeypatch.setattr(agent_module, "_ask_local", model)
    assert find(agent_module, "what does RN-305 mean?") is None


def test_invented_commit_ids_are_dropped_from_sources(monkeypatch):
    pytest.importorskip("google.adk")
    from knowledge_agent import agent
    monkeypatch.setattr(agent, "_commit_exists", lambda sha: sha == "076d8fb")
    assert agent.tidy_answer("Fixed.\nSource: commit 63c8fb0; commit 076d8fb") == "Fixed.\n\n*Source: commit 076d8fb*"


def test_lowercase_name_from_the_model_is_not_doubled():
    pytest.importorskip("google.adk")
    from knowledge_agent.agent import address
    assert address("alexg: Every 14 days.", "alexg") == "alexg: Every 14 days."


LIVE_ROUND_2 = '''alexg said out loud at 08:46:40 UTC: "can you answer my question about the error?"

Transcript from the 2 minutes before the question:
[08:46:22] alexg: Busy day. I was checking the hubs and I wondered what air are in dash 305 means then terrible. Then traffic was terrible.
[08:46:34] alexg: Why does that happen on Fridays?
[08:46:36] alexg: And who leaves a shopping cart in the middle of the parking lot, right?'''


def test_a_misheard_hint_is_left_to_the_model(agent_module, monkeypatch):
    calls = []

    async def model(prompt):
        calls.append(prompt)
        if len(calls) == 1:
            return json.dumps({"questions": [{"line": 0, "question": "What does air are in dash 305 mean?"},
                                             {"line": 1, "question": "Why does that happen on Fridays?"},
                                             {"line": 2, "question": "Who leaves a shopping cart in the lot?"}]})
        return '{"index": 0}'
    monkeypatch.setattr(agent_module, "_ask_local", model)
    assert find(agent_module, "can you answer my question about the error?", LIVE_ROUND_2) == (
        "alexg", "What does air are in dash 305 mean?")
    assert "0. What does air are in dash 305 mean?" in calls[1]
