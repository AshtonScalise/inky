"""The code index and the agent's code tools, on a small throwaway git repository."""
import json
import subprocess

import pytest

from inky_agent import code_index, code_tools
from inky_agent.code_index import CodeIndex, IndexSet, build_index, tokens

FILES = {
    "app/wake/matcher.py": "def find_wake(text):\n    '''Find the wake word in a caption.'''\n    return 'inky' in text\n",
    "app/webhooks.py": "def verify_signature(body, secret):\n    return hmac_check(body, secret)\n",
    "docs/notes.md": "# Notes\nThe agent answers questions in chat.\n",
    "long.py": "".join(f"line_{i} = {i}\n" for i in range(1, 501)),
    ".env": "GOOGLE_API_KEY=should-never-be-indexed\n",
    "logo.png": "\x89PNG fake",
    "blob.bin": "abc\0def",
}


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "demo"
    for rel, text in FILES.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8", newline="\n")
    (root / "untracked.py").write_text("def secret_untracked(): pass\n")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", *FILES], check=True)  # untracked.py stays untracked
    return root


@pytest.fixture
def index(repo):
    return CodeIndex(build_index(repo, "demo"))


def test_tokens_split_identifiers():
    assert {"find_wake", "find", "wake", "wakeconfig", "config"} <= set(tokens("find_wake(WakeConfig)"))
    assert "the" not in tokens("the wake word")


def test_only_tracked_text_files_without_secrets_are_indexed(index):
    assert index.files == {"app/wake/matcher.py", "app/webhooks.py", "docs/notes.md", "long.py"}


def test_long_files_are_chunked_with_overlap(index):
    spans = [(c["start"], c["end"]) for c in index.chunks if c["path"] == "long.py"]
    assert spans[0] == (1, 40) and spans[1] == (31, 70) and spans[-1][1] == 500


@pytest.mark.parametrize("query, path", [
    ("where is the wake word found", "app/wake/matcher.py"),
    ("webhook signature check", "app/webhooks.py"),
    ("matcher", "app/wake/matcher.py"),  # the path counts too
])
def test_search_ranks_the_right_file_first(index, query, path):
    assert index.search(query)[0].path == path


def test_search_without_matches(index):
    assert index.search("kubernetes helm chart") == []


def test_read_returns_current_lines(index):
    text, start, end, total = index.read("app\\webhooks.py", 2, 2)
    assert (text, start, end, total) == ("    return hmac_check(body, secret)", 2, 2, 2)


def test_read_is_capped(index):
    _, start, end, total = index.read("long.py", 1, 1000)
    assert (start, end, total) == (1, 200, 500)


@pytest.mark.parametrize("path", [".env", "untracked.py", "../demo/app/webhooks.py", "C:/Windows/win.ini"])
def test_read_only_allows_indexed_files(index, path):
    with pytest.raises(KeyError):
        index.read(path)


@pytest.fixture
def tools_on(repo, tmp_path, monkeypatch):
    directory = tmp_path / "indexes"
    directory.mkdir()
    (directory / "demo.json").write_text(json.dumps(build_index(repo, "demo")), encoding="utf-8")
    monkeypatch.setattr(code_tools, "_indexes", IndexSet(directory))
    return directory


def test_search_code_tool(tools_on):
    result = code_tools.search_code("wake word")
    assert result["status"] == "ok"
    assert result["matches"][0]["path"] == "app/wake/matcher.py"
    assert result["matches"][0]["lines"] == "1-3" and "find_wake" in result["matches"][0]["code"]


def test_code_tools_explain_unknown_repos_and_files(tools_on):
    assert "Indexed: demo" in code_tools.search_code("wake", repo="other")["error"]
    assert "not in an indexed repository" in code_tools.read_code(".env")["error"]


def test_read_code_tool(tools_on):
    result = code_tools.read_code("app/wake/matcher.py", start_line=1, end_line=1)
    assert result["code"] == "def find_wake(text):" and result["total_lines"] == 3


def test_rebuilt_index_is_picked_up_without_restart(tools_on, repo):
    assert code_tools.search_code("refund policy")["matches"] == []
    (repo / "docs" / "refunds.md").write_text("Refund policy: 30 days.\n")
    subprocess.run(["git", "-C", str(repo), "add", "docs/refunds.md"], check=True)
    out = tools_on / "demo.json"
    out.write_text(json.dumps(build_index(repo, "demo")), encoding="utf-8")
    import os
    os.utime(out, (out.stat().st_atime, out.stat().st_mtime + 5))  # make sure the mtime changes
    assert code_tools.search_code("refund policy")["matches"][0]["path"] == "docs/refunds.md"


def test_cli_writes_index(repo, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(code_index, "INDEX_DIR", tmp_path / "out")
    monkeypatch.setattr("sys.argv", ["code_index", str(repo), "--name", "demo"])
    code_index.main()
    assert (tmp_path / "out" / "demo.json").exists()
    assert "indexed demo" in capsys.readouterr().out
