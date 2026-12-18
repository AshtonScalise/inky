"""The Inky knowledge MCP server: specialised documents (RAG), code and git history as read-only MCP tools.

Any MCP client can use it: an ADK agent through McpToolset (see agent/knowledge_agent), Claude, an IDE.

    agent/.venv/Scripts/inky-knowledge-mcp            # stdio (what ADK and most clients start themselves)

It serves whatever has been indexed: documents with inky-knowledge-index, repositories with inky-index.
Every tool only reads; nothing here can change a file, a repository or the index.
"""
from __future__ import annotations

import logging

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from . import code_tools
from .knowledge_index import knowledge_set

MAX_CHARS = 12_000
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

server = MCPServer(
    name="inky-knowledge",
    instructions="Search and read the indexed documents (search_knowledge, read_source), code (search_code, "
                 "read_code) and git history (list_commits, show_commit). Cite the source path and section.",
)
_knowledge = knowledge_set()


def _sources() -> str:
    return ", ".join(i.name for i in _knowledge.indexes()) or "none"


@server.tool(annotations=READ_ONLY)
def list_sources() -> dict:
    """List what can be searched: the indexed knowledge sources (documents) and code repositories."""
    return {"knowledge": [{"name": i.name, "documents": len(i.files), "sections": len(i.chunks)}
                          for i in _knowledge.indexes()],
            "repositories": [{"name": i.name, "files": len(i.files), "commit": i.commit}
                             for i in code_tools._indexes.indexes()]}


@server.tool(annotations=READ_ONLY)
def search_knowledge(query: str, source: str = "") -> dict:
    """Search the indexed documents (runbooks, policies, guides, internal docs) for passages that answer a
    question, e.g. "SEV2 response time", "what does error RN-214 mean", "when is the release freeze".
    Answer from the returned passages and cite their path and section. Use read_source for more of a document.

    Args:
        query: the question or the key words, in plain language.
        source: only search this knowledge source (empty = all of them).
    """
    indexes = [i for i in _knowledge.indexes() if not source or i.name == source]
    if not indexes:
        return {"status": "error", "error": f"No knowledge source {source or ''} indexed. Indexed: {_sources()}."}
    found, methods = [], set()
    for index in indexes:
        passages, method = index.search_passages(query)
        found += passages
        methods.add(method)
    found.sort(key=lambda p: p.score, reverse=True)
    results, used = [], 0
    for p in found[:5]:
        text = p.text[:MAX_CHARS - used]
        used += len(text)
        results.append({"source": p.source, "path": p.path, "section": p.heading, "lines": f"{p.start}-{p.end}",
                        "text": text})
    return {"status": "ok", "search": "keywords only (embedding model unavailable)" if methods == {"keywords"}
            else "keywords + meaning", "passages": results}


@server.tool(annotations=READ_ONLY)
def read_source(path: str, source: str = "", start_line: int = 1, end_line: int = 0) -> dict:
    """Read lines of an indexed document (at most 200 at a time), e.g. a whole runbook section.

    Args:
        path: the document path as search_knowledge returned it, e.g. "oncall-runbook.md".
        source: the knowledge source name (empty = whichever has the document).
        start_line: first line to read (1-based).
        end_line: last line to read (0 = 200 lines from start_line).
    """
    for index in [i for i in _knowledge.indexes() if not source or i.name == source]:
        try:
            text, start, end, total = index.read(path, start_line, end_line)
        except KeyError:
            continue
        except OSError as exc:
            return {"status": "error", "error": f"Could not read {path}: {exc}"}
        return {"status": "ok", "source": index.name, "path": path, "lines": f"{start}-{end}",
                "total_lines": total, "text": text[:MAX_CHARS]}
    return {"status": "error", "error": f"{path} is not in an indexed knowledge source. Indexed: {_sources()}."}


# the code and git tools, unchanged: same names, descriptions and limits as when an agent uses them directly
for _tool in (code_tools.search_code, code_tools.read_code, code_tools.list_commits, code_tools.show_commit):
    server.tool(annotations=READ_ONLY)(_tool)


def main() -> None:
    logging.getLogger("httpx").setLevel(logging.WARNING)  # no line per embedding request on the client's stderr
    server.run("stdio")


if __name__ == "__main__":
    main()
