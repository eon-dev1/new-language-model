"""
Every tool is callable through both of its consumers, against the seeded fixture.

``call_tool`` (the in-app chat and translation loop) dispatches a registered tool
by name with keyword arguments, and the MCP server wraps each tool in a function
of its own. A tool function whose signature drifts from what either consumer
passes fails only when called, so nothing but a call through each consumer
catches it. The table below is the single list of tools and valid arguments; a
completeness test fails when a tool is added without a row.
"""

import pytest

from mcp_server import server
from mcp_server.tools import base
from shared import tool_registry
from shared.tool_registry import call_tool

# Minimal valid arguments per tool, valid against the ``mock_mcp_db`` seed.
TOOL_CALLS: dict[str, dict] = {
    "list_languages": {},
    "get_language_info": {"language_code": "english"},
    "list_bible_books": {"language_code": "english"},
    "get_chapter": {"language_code": "english", "book_code": "genesis", "chapter": 1},
    "get_bible_chunk": {"language_code": "english", "limit": 2},
    "save_bible_batches": {"language_code": "heb", "filename_prefix": "dispatch"},
    "get_parallel_verses": {
        "language_codes": ["english", "heb"],
        "book_code": "genesis",
        "chapter": 1,
    },
    "list_dictionary_entries": {"language_code": "heb"},
    "get_dictionary_entry": {"language_code": "heb", "word": "אלהים"},
    "upsert_dictionary_entries": {
        "language_code": "heb",
        "entries": [{"word": "חדש", "definition": "new", "part_of_speech": "adjective"}],
    },
    "list_grammar_categories": {"language_code": "heb"},
    "get_grammar_category": {"language_code": "heb", "category": "syntax"},
    "update_grammar_category": {
        "language_code": "heb",
        "category": "syntax",
        "content": {"notes": ["word order"]},
    },
    "get_word_index": {"language_code": "heb", "word": "אלהים"},
    "get_words_not_in_dictionary": {"language_code": "heb", "min_frequency": 1},
    "get_word_frequency_list": {"language_code": "heb", "top_n": 5},
    "get_phrase_context": {"language_code": "english", "text": "a b c d e"},
    "list_language_notes": {"language_code": "heb"},
    "search_language_notes": {"language_code": "heb", "search_term": "script"},
    "list_correction_log": {"language_code": "heb"},
    "search_correction_log": {"language_code": "heb", "search_term": "God"},
    "propose_verse_translation": {
        "translated_text": "text",
        "confidence": 0.5,
        "rationale": "because",
        "verse_number": 1,
    },
}

GRAMMAR_DOCUMENT = {
    "language_code": "heb",
    "language_name": "Hebrew",
    "grammar_system_name": "Hebrew grammar",
    "created_at": "2024-01-01T00:00:00+00:00",
    "categories": {
        "syntax": {"description": "d", "subcategories": [], "notes": [], "examples": []}
    },
}

REGISTRY_TOOLS = sorted(tool_registry._TOOL_FUNCTIONS)
MCP_TOOLS = sorted(server.mcp._tool_manager._tools)


def test_table_covers_every_registry_and_mcp_tool():
    assert set(TOOL_CALLS) == set(REGISTRY_TOOLS) | set(MCP_TOOLS)


@pytest.fixture
async def seeded(mock_mcp_db, grammar_store):
    """The shared seed plus a Hebrew grammar document, so ``get_grammar_category`` finds one."""
    await grammar_store.seed("heb", GRAMMAR_DOCUMENT)


@pytest.mark.parametrize("name", REGISTRY_TOOLS)
async def test_registry_dispatch(seeded, name):
    result = await call_tool(name, TOOL_CALLS[name])

    assert isinstance(result, dict)
    assert "error" not in result


@pytest.mark.parametrize("name", MCP_TOOLS)
async def test_mcp_wrapper(seeded, monkeypatch, tmp_path, name):
    monkeypatch.setattr(base, "TEMP_FILES_DIR", tmp_path)

    # Raises ToolError (wrapping the TypeError) when a wrapper and its tool disagree.
    await server.mcp.call_tool(name, TOOL_CALLS[name])
