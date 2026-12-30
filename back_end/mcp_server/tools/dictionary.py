"""
Dictionary tools for MCP server.

Tools:
- list_dictionary_entries: Paginated, searchable list of a language's entries
- get_dictionary_entry: Get specific word entry
- upsert_dictionary_entries: Insert/update entries

Storage: one ``dictionaries`` row per language and one ``entries`` row per
word, with every word in ``normalize_word`` form. The dictionary row and the
entry writes go through the same helpers as the REST route
(``routes/dictionary.py``).
"""

import json
import logging
import sqlite3
from typing import Any

from pydantic import ValidationError

from db_connector.sqlite_connection import run_db
from mcp_server.tools.base import (
    ToolError,
    error_response,
    success_response,
    validate_language,
)
from routes.dictionary import CreateEntryRequest, get_or_create_dictionary_id, upsert_entry
from shared.storage_conventions import fold_for_search, normalize_word, utc_now_iso

logger = logging.getLogger(__name__)


def _entry_dict(row: tuple) -> dict[str, Any]:
    """An entry row (word, definition, part_of_speech, examples, human_verified,
    created_at, updated_at) as the dict the tools return."""
    word, definition, part_of_speech, examples, human_verified, created_at, updated_at = row
    return {
        "word": word,
        "definition": definition,
        "part_of_speech": part_of_speech,
        "examples": json.loads(examples),
        "human_verified": bool(human_verified),
        "created_at": created_at,
        "updated_at": updated_at,
    }


def _entry_debug_summary(entry: dict[str, Any]) -> str:
    """
    Compact, log-safe description of an inbound entry.

    Logs the key names verbatim (that's what diagnoses schema mismatches, e.g. a model
    sending human_verified) but only the length of free-text values, so a large
    definition can't flood the log.
    """
    word = str(entry.get("word", "<no word>"))[:60]
    definition_len = len(str(entry.get("definition", "")))
    return f"word={word!r} keys={sorted(entry.keys())} definition_len={definition_len}"


async def list_dictionary_entries(
    language_code: str,
    offset: int = 0,
    limit: int = 100,
    search: str | None = None,
) -> dict[str, Any]:
    """
    Get paginated dictionary entries, in alphabetical order.

    Args:
        language_code: Language to get entries for
        offset: Number of entries to skip
        limit: Maximum entries to return
        search: Optional search term (case- and normalization-insensitive
            substring of word or definition)

    Returns:
        {
            "entries": [{word, definition, part_of_speech, ...}],
            "total": int,
            "offset": int,
            "limit": int
        }
    """
    # Validate language exists
    try:
        await validate_language(language_code)
    except ToolError as e:
        return error_response(e)
    language_code = language_code.lower()

    rows = await run_db(
        lambda conn: conn.execute(
            "SELECT e.word, e.definition, e.part_of_speech, e.examples, e.human_verified, "
            "e.created_at, e.updated_at FROM entries e "
            "JOIN dictionaries d ON d.id = e.dictionary_id "
            "WHERE d.language_code = ? ORDER BY e.word",
            (language_code,),
        ).fetchall()
    )
    entries = [_entry_dict(row) for row in rows]

    # Apply search filter if provided
    if search:
        folded_search = fold_for_search(search)
        entries = [
            e
            for e in entries
            if folded_search in fold_for_search(e["word"])
            or folded_search in fold_for_search(e["definition"])
        ]

    total = len(entries)

    # Apply pagination. Sliced in Python, so odd offsets/limits behave as
    # list slices do.
    entries = entries[offset : offset + limit]

    return success_response({"entries": entries, "total": total, "offset": offset, "limit": limit})


async def get_dictionary_entry(
    language_code: str,
    word: str,
) -> dict[str, Any]:
    """
    Get a specific dictionary entry by word.

    Args:
        language_code: Language to search
        word: Word to find. Matched in stored form, so case and surrounding
            spaces are ignored.

    Returns:
        Entry dict or error
    """
    # Validate language exists
    try:
        await validate_language(language_code)
    except ToolError as e:
        return error_response(e)
    language_code = language_code.lower()
    word_normalized = normalize_word(word)

    def read(conn: sqlite3.Connection) -> tuple[bool, tuple | None]:
        dictionary = conn.execute(
            "SELECT id FROM dictionaries WHERE language_code = ?", (language_code,)
        ).fetchone()
        if dictionary is None:
            return False, None
        row = conn.execute(
            "SELECT e.word, e.definition, e.part_of_speech, e.examples, e.human_verified, "
            "e.created_at, e.updated_at FROM entries e "
            "WHERE e.dictionary_id = ? AND e.word = ?",
            (dictionary[0], word_normalized),
        ).fetchone()
        return True, row

    has_dictionary, row = await run_db(read)

    if not has_dictionary:
        return error_response(
            ToolError(
                "not_found",
                f"No dictionary found for language '{language_code}'",
                {"language_code": language_code},
            )
        )

    if row is None:
        return error_response(
            ToolError(
                "not_found",
                f"Word '{word}' not found in dictionary",
                {"language_code": language_code, "word": word},
            )
        )

    return _entry_dict(row)


async def upsert_dictionary_entries(
    language_code: str,
    entries: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    Insert or update dictionary entries.

    Words are stored in ``normalize_word`` form, so ``Tok`` and ``tok`` are one
    entry. An update keeps the stored value of any field the entry does not
    carry, and keeps the entry's ``created_at``. A word repeated within one
    batch counts as one created and then one updated. Creates the language's
    dictionary if it has none.

    Args:
        language_code: Target language
        entries: List of entry dicts with word, definition, part_of_speech

    Returns:
        {"created": int, "updated": int, "total": int}
    """
    logger.info(
        f"upsert_dictionary_entries CALLED language={language_code!r} "
        f"entry_count={len(entries) if entries else 0}"
    )
    for i, entry in enumerate(entries or []):
        logger.info(f"  inbound entry[{i}]: {_entry_debug_summary(entry)}")

    # Validate language exists
    try:
        await validate_language(language_code)
    except ToolError as e:
        logger.warning(
            f"upsert REJECTED at language validation: language={language_code!r} code={e.code}"
        )
        return error_response(e)
    language_code = language_code.lower()

    # Handle empty entries
    if not entries:
        logger.info("upsert short-circuit: empty entries list, nothing written")
        return success_response({"created": 0, "updated": 0, "total": 0})

    # Validate each entry has required fields
    for entry in entries:
        if "word" not in entry:
            return error_response(
                ToolError(
                    "validation_error",
                    "Entry missing required field 'word'",
                    {"entry": entry},
                )
            )
        if "definition" not in entry:
            return error_response(
                ToolError(
                    "validation_error",
                    "Entry missing required field 'definition'",
                    {"entry": entry},
                )
            )

    # Validate and sanitize each entry via the shared Pydantic model
    validated_entries = []
    for entry in entries:
        try:
            validated = CreateEntryRequest.model_validate(entry)
            # original_word is a REST-only disambiguation signal, never persisted here.
            # exclude_unset: a field the entry did not carry is absent here, so the
            # merge below keeps the stored value for it.
            dumped = validated.model_dump(exclude_unset=True, exclude={"original_word"})
            # Always stored as verified (upsert_entry sets human_verified = 1), matching
            # routes/dictionary.py's REST endpoint. This covers the in-app chat path:
            # tool_registry.py registers this tool readonly=False, so routes/chat.py's
            # call_tool() always shows the approval card before invoking it. It does NOT
            # cover mcp_server/server.py's FastMCP entrypoint (used when this repo's
            # .mcp.json wires nlm-database into Claude Code/Desktop directly) — that path
            # never touches tool_registry.py, so review there depends entirely on the
            # calling MCP client's own tool-approval settings, not on anything enforced
            # in this codebase. Revisit if that path needs its own explicit gate.
            validated_entries.append(dumped)
        except ValidationError as e:
            # The single most common real-world failure: a model sends an extra key
            # (CreateEntryRequest is extra="forbid"), so log exactly which fields
            # Pydantic objected to rather than only that "validation failed".
            rejected_fields = [".".join(str(p) for p in err.get("loc", ())) for err in e.errors()]
            logger.warning(
                f"upsert REJECTED at pydantic validation: {_entry_debug_summary(entry)} "
                f"rejected_fields={rejected_fields} error_types="
                f"{[err.get('type') for err in e.errors()]}"
            )
            return error_response(
                ToolError(
                    "validation_error",
                    str(e),
                    {"entry": entry},
                )
            )
    entries = validated_entries
    logger.info(f"upsert validation passed for {len(entries)} entries")

    now = utc_now_iso()

    def write(conn: sqlite3.Connection) -> tuple[list[tuple[str, str]], int]:
        dictionary_id = get_or_create_dictionary_id(conn, language_code, now)
        actions: list[tuple[str, str]] = []
        for entry in entries:
            word = normalize_word(entry["word"])
            # Checked per entry inside the loop, so a word repeated in this batch
            # sees what its first occurrence just wrote.
            existing = conn.execute(
                "SELECT definition, part_of_speech, examples FROM entries "
                "WHERE dictionary_id = ? AND word = ?",
                (dictionary_id, word),
            ).fetchone()
            if existing is not None:
                stored = {
                    "definition": existing[0],
                    "part_of_speech": existing[1],
                    "examples": json.loads(existing[2]),
                }
                merged = {**stored, **entry}
                actions.append((word, "updated"))
            else:
                merged = {"part_of_speech": None, "examples": [], **entry}
                actions.append((word, "created"))
            upsert_entry(
                conn,
                dictionary_id,
                word,
                merged["definition"],
                merged["part_of_speech"],
                merged["examples"],
                now,
            )
        total = conn.execute(
            "SELECT COUNT(*) FROM entries WHERE dictionary_id = ?", (dictionary_id,)
        ).fetchone()[0]
        return actions, total

    actions, total = await run_db(write, write=True)

    for word, action in actions:
        logger.info(f"upsert {action} word={word!r}")
    created = sum(1 for _, action in actions if action == "created")
    updated = len(actions) - created

    logger.info(
        f"upsert DONE language={language_code!r} created={created} updated={updated} total={total}"
    )
    return success_response({"created": created, "updated": updated, "total": total})
