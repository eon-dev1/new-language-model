"""
Grammar tools for MCP server.

Tools:
- list_grammar_categories: List all 5 categories with content status
- get_grammar_category: Get specific category content
- update_grammar_category: Update the supplied fields of one category

Note: Grammar uses nested categories{} pattern.
One doc per language with 5 categories:
phonology, morphology, syntax, semantics, discourse

Documents live in the ``grammar_systems`` SQLite table as one JSON document per
language. An update reads the document, changes it in Python and writes it back
inside the one ``run_db`` call that read it, so concurrent updates to different
categories cannot lose each other's changes.
"""

import json
import sqlite3
import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from db_connector.sqlite_connection import run_db
from mcp_server.tools.base import (
    ToolError,
    error_response,
    success_response,
    validate_language,
)
from shared.storage_conventions import utc_now_iso


class GrammarUpdateInput(BaseModel):
    """LLM-facing validation model for grammar category updates."""

    model_config = ConfigDict(extra="forbid")

    description: str | None = Field(None, max_length=10000)
    notes: list[str] | None = Field(None, max_length=50)
    examples: list[str] | None = Field(None, max_length=50)
    subcategories: list[dict] | None = Field(None, max_length=30)


# Valid grammar category names, in the order they are listed.
VALID_CATEGORIES = ("phonology", "morphology", "syntax", "semantics", "discourse")


def _validate_category_name(category: str) -> None:
    """
    Validate grammar category name.

    Args:
        category: Category name to validate

    Raises:
        ToolError: If category name is invalid
    """
    if category not in VALID_CATEGORIES:
        raise ToolError(
            "invalid_category",
            f"Invalid category '{category}'. Must be one of: {', '.join(sorted(VALID_CATEGORIES))}",
            {"category": category, "valid_categories": list(VALID_CATEGORIES)},
        )


def _has_content(category_data: dict) -> bool:
    """Check if a category has any content (notes, examples, or description)."""
    if category_data.get("description"):
        return True
    if category_data.get("notes"):
        return True
    return bool(category_data.get("examples"))


def _read_grammar_row(conn: sqlite3.Connection, language_code: str) -> tuple[str, dict] | None:
    """Return ``(row id, document)`` for the language, or None when it has no grammar."""
    row = conn.execute(
        "SELECT id, data FROM grammar_systems WHERE language_code = ?", (language_code,)
    ).fetchone()
    return None if row is None else (row[0], json.loads(row[1]))


async def _get_grammar_doc(language_code: str) -> dict | None:
    """
    Get the grammar system document for a language.

    Args:
        language_code: Language code (lowercased here, as codes are stored)

    Returns:
        Grammar system document or None
    """

    def read(conn: sqlite3.Connection) -> dict | None:
        found = _read_grammar_row(conn, language_code.lower())
        return None if found is None else found[1]

    return await run_db(read)


async def list_grammar_categories(language_code: str) -> dict[str, Any]:
    """
    List all grammar categories with content status.

    Args:
        language_code: Language to get categories for

    Returns:
        {
            "categories": [{name, has_content, description?}],
            "count": int
        }
    """
    # Validate language exists
    try:
        await validate_language(language_code)
    except ToolError as e:
        return error_response(e)

    # Get grammar document
    doc = await _get_grammar_doc(language_code)

    if doc is None:
        return success_response({"categories": [], "count": 0})

    categories_data = doc.get("categories", {})
    categories = []

    for name in VALID_CATEGORIES:
        cat_data = categories_data.get(name, {})
        categories.append(
            {
                "name": name,
                "has_content": _has_content(cat_data),
                "description": cat_data.get("description", ""),
            }
        )

    return success_response({"categories": categories, "count": len(categories)})


async def get_grammar_category(
    language_code: str,
    category: str,
) -> dict[str, Any]:
    """
    Get specific grammar category content.

    Args:
        language_code: Language to get category for
        category: Category name (phonology, morphology, syntax, semantics, discourse)

    Returns:
        Category content with name, description, subcategories, notes, examples
    """
    # Validate language exists
    try:
        await validate_language(language_code)
    except ToolError as e:
        return error_response(e)

    # Validate category name
    try:
        _validate_category_name(category)
    except ToolError as e:
        return error_response(e)

    # Get grammar document
    doc = await _get_grammar_doc(language_code)

    if doc is None:
        return error_response(
            ToolError(
                "not_found",
                f"No grammar system found for language '{language_code}'",
                {"language_code": language_code},
            )
        )

    categories_data = doc.get("categories", {})
    cat_data = categories_data.get(category, {})

    return {
        "name": category,
        "description": cat_data.get("description", ""),
        "subcategories": cat_data.get("subcategories", []),
        "notes": cat_data.get("notes", []),
        "examples": cat_data.get("examples", []),
        "human_verified": cat_data.get("human_verified", False),
    }


async def update_grammar_category(
    language_code: str,
    category: str,
    content: dict[str, Any],
) -> dict[str, Any]:
    """
    Update grammar category content.

    Args:
        language_code: Target language
        category: Category name to update
        content: Fields to update (description, subcategories, notes, examples)

    Returns:
        {"success": bool, "updated_at": str}
    """
    # Validate language exists
    try:
        await validate_language(language_code)
    except ToolError as e:
        return error_response(e)

    # Validate category name
    try:
        _validate_category_name(category)
    except ToolError as e:
        return error_response(e)

    # Validate and sanitize content via Pydantic model
    try:
        validated = GrammarUpdateInput.model_validate(content)
        content = validated.model_dump(exclude_unset=True)
    except ValidationError as e:
        return error_response(
            ToolError(
                "validation_error",
                str(e),
                {"content": content},
            )
        )

    stored_code = language_code.lower()
    now = utc_now_iso()

    def write(conn: sqlite3.Connection) -> None:
        found = _read_grammar_row(conn, stored_code)

        if found is None:
            # Create a new grammar system with all 5 categories, populating the
            # one being updated.
            empty_category = {
                "description": "",
                "subcategories": [],
                "notes": [],
                "examples": [],
            }
            categories = {}
            for cat_name in VALID_CATEGORIES:
                if cat_name == category:
                    categories[cat_name] = {**empty_category, **content, "updated_at": now}
                else:
                    categories[cat_name] = {**empty_category}
            new_doc = {
                "language_code": stored_code,
                "categories": categories,
                "created_at": now,
            }
            conn.execute(
                "INSERT INTO grammar_systems (id, data) VALUES (?, ?)",
                (str(uuid.uuid4()), json.dumps(new_doc, ensure_ascii=False)),
            )
            return

        row_id, doc = found
        # Only the supplied fields change (content has passed GrammarUpdateInput,
        # which forbids any other key). A category the document lacks is created.
        target = doc.setdefault("categories", {}).setdefault(category, {})
        target.update(content)
        target["updated_at"] = now
        conn.execute(
            "UPDATE grammar_systems SET data = ? WHERE id = ?",
            (json.dumps(doc, ensure_ascii=False), row_id),
        )

    await run_db(write, write=True)

    return success_response({"success": True, "updated_at": now})
