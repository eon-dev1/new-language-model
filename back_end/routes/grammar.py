# grammar.py
"""
Grammar endpoints for language grammar system views.

Provides endpoints to:
- Fetch grammar categories for a language
- Create/update grammar category content
- Update human_verified status for categories, subcategories, notes, examples

A language's grammar is one JSON document in the ``grammar_systems`` table.
"""

import json
import logging
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Body, HTTPException, Path
from pydantic import BaseModel, Field

from db_connector.sqlite_connection import run_db
from shared.storage_conventions import utc_now_iso

from .dependencies import api_error

router = APIRouter()
logger = logging.getLogger(__name__)


# --- Pydantic Models ---


class GrammarCategory(BaseModel):
    """Flat grammar category."""

    name: str
    description: str = ""
    subcategories: list[Any] = []  # str or {name, content, examples, human_verified}
    notes: list[Any] = []  # str (legacy) or {text, human_verified} (new format)
    examples: list[Any] = []  # str or {source_text, english, analysis, human_verified}
    ai_confidence: float | None = None
    human_verified: bool = False
    updated_at: datetime | None = None


class CategoriesResponse(BaseModel):
    """Response containing grammar categories."""

    language_code: str
    categories: list[GrammarCategory]
    count: int


class SubcategoryData(BaseModel):
    """Structured subcategory with content and examples."""

    name: str
    content: str = ""
    examples: list[str] = []
    human_verified: bool = False


class NoteData(BaseModel):
    """Structured note with verification status."""

    text: str
    human_verified: bool = False


class ExampleData(BaseModel):
    """Structured example with source, translation, and analysis."""

    source_text: str = ""  # Language-agnostic (replaces legacy 'bughotu')
    english: str = ""
    analysis: str = ""
    human_verified: bool = False


class UpdateCategoryRequest(BaseModel):
    """Request to update grammar category content.

    Write path accepts rich format only. Read path handles both
    legacy flat strings and rich objects via GrammarCategory.
    """

    notes: list[NoteData] = Field(default=[])  # Rich format with verification
    subcategories: list[SubcategoryData] = Field(default=[])  # Rich only
    examples: list[ExampleData] = Field(default=[])  # Rich only


class UpdateCategoryResponse(BaseModel):
    """Response confirming category update."""

    success: bool
    category_name: str
    language_code: str
    action: str  # "updated"


class VerifyRequest(BaseModel):
    """Request to update verification status of any grammar item."""

    human_verified: bool


class VerifyResponseBase(BaseModel):
    """Shared fields for all grammar verify responses."""

    success: bool
    category_name: str
    language_code: str
    human_verified: bool


class VerifyCategoryResponse(VerifyResponseBase):
    pass


class VerifySubcategoryResponse(VerifyResponseBase):
    subcategory_index: int
    subcategory_name: str


class VerifyNoteResponse(VerifyResponseBase):
    note_index: int


class VerifyExampleResponse(VerifyResponseBase):
    example_index: int


# Valid grammar categories
VALID_CATEGORIES = ["phonology", "morphology", "syntax", "semantics", "discourse"]

# --- Storage helpers ---
#
# A language's grammar is one JSON document in `grammar_systems`. Every write
# reads the document, changes it in Python and writes it back inside the one
# `run_db(..., write=True)` call that read it. `BEGIN IMMEDIATE` holds the write
# lock from that read to the commit, so two concurrent verifies of different
# categories cannot lose each other's update. Do not split a read and its write
# into separate `run_db` calls: that reintroduces the lost update, and nothing at
# the call site would show it.


def _stored_language_code(language: str) -> str:
    """The form language codes are stored in: lowercase, spaces and hyphens as underscores."""
    return language.lower().replace(" ", "_").replace("-", "_")


def _require_valid_category(category_name: str) -> None:
    """
    Reject a category name outside the five before anything is read or written.

    Required even though no path string is built from the name: without it,
    ``POST /categories/foo`` would write a junk key into ``categories``. Every
    route that takes a ``category_name`` calls this first.
    """
    if category_name not in VALID_CATEGORIES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid category: {category_name}. Must be one of: {VALID_CATEGORIES}",
        )


def _read_document(conn: sqlite3.Connection, language_code: str) -> tuple[str, dict] | None:
    """Return ``(row id, document)`` for the language, or None when it has no grammar."""
    row = conn.execute(
        "SELECT id, data FROM grammar_systems WHERE language_code = ?", (language_code,)
    ).fetchone()
    return None if row is None else (row[0], json.loads(row[1]))


def _write_document(conn: sqlite3.Connection, row_id: str, document: dict) -> None:
    conn.execute(
        "UPDATE grammar_systems SET data = ? WHERE id = ?",
        (json.dumps(document, ensure_ascii=False), row_id),
    )


def _new_document(language_code: str) -> dict:
    """An empty grammar document: five empty categories, none verified."""
    display_name = language_code.replace("_", " ").title()
    return {
        "language_code": language_code,
        "language_name": display_name,
        "grammar_system_name": f"{display_name} Grammar System",
        "created_at": utc_now_iso(),
        "categories": {
            category: {
                "description": "",
                "subcategories": [],
                "notes": [],
                "examples": [],
                "human_verified": False,
            }
            for category in VALID_CATEGORIES
        },
        "metadata": {
            "version": "1.0",
            "status": "active",
            "description": f"Grammar system for {language_code}",
        },
    }


# A plain string in a notes, subcategories or examples array is legal (the MCP tool
# writes notes and examples that way). Verifying one replaces it with the rich
# object the viewer shows for it, carrying the flag; these are those shapes.
_UPGRADE_PLAIN_STRING = {
    "notes": lambda text, verified: {"text": text, "human_verified": verified},
    "subcategories": lambda name, verified: {
        "name": name,
        "content": "",
        "examples": [],
        "human_verified": verified,
    },
    "examples": lambda text, verified: {
        "source_text": text,
        "english": "",
        "analysis": "",
        "human_verified": verified,
    },
}

_ITEM_LABELS = {"notes": "Note", "subcategories": "Subcategory", "examples": "Example"}


@dataclass(frozen=True)
class _VerifyOutcome:
    """What a verify attempt found; the route turns it into a response or an HTTP error."""

    status: Literal["ok", "no_document", "no_category", "out_of_range"]
    item_count: int = 0
    item_name: str = ""


def _set_verified(
    conn: sqlite3.Connection,
    language_code: str,
    category_name: str,
    field: Literal["notes", "subcategories", "examples"] | None,
    index: int,
    verified: bool,
) -> _VerifyOutcome:
    """
    Set ``human_verified`` on a category (``field`` None) or on one item of it, and
    refresh the category's ``updated_at``. Runs inside the caller's write transaction.

    Nothing is written unless the document, the category (a missing or empty one
    counts as absent) and the index all exist.
    """
    found = _read_document(conn, language_code)
    if found is None:
        return _VerifyOutcome("no_document")
    row_id, document = found

    category = document.get("categories", {}).get(category_name)
    if not category:
        return _VerifyOutcome("no_category")

    item_name = ""
    if field is None:
        category["human_verified"] = verified
    else:
        items = category.get(field, [])
        if index >= len(items):
            return _VerifyOutcome("out_of_range", item_count=len(items))
        item = items[index]
        if isinstance(item, str):
            item_name = item
            items[index] = _UPGRADE_PLAIN_STRING[field](item, verified)
        elif isinstance(item, dict):
            item_name = item.get("name", f"Subcategory {index}") if field == "subcategories" else ""
            item["human_verified"] = verified
        else:
            raise TypeError(f"{field}[{index}] is a {type(item).__name__}, not a string or object")
    category["updated_at"] = utc_now_iso()

    _write_document(conn, row_id, document)
    return _VerifyOutcome("ok", item_name=item_name)


def _raise_unless_ok(
    outcome: _VerifyOutcome,
    language: str,
    category_name: str,
    field: Literal["notes", "subcategories", "examples"] | None,
    index: int,
) -> None:
    """Turn a failed verify outcome into the HTTP error the client sees."""
    if outcome.status == "no_document":
        raise HTTPException(status_code=404, detail=f"Grammar system not found for {language}")
    if outcome.status == "no_category":
        raise HTTPException(
            status_code=404, detail=f"Category '{category_name}' not found in grammar"
        )
    if outcome.status == "out_of_range":
        label = _ITEM_LABELS[field] if field else "Item"
        raise HTTPException(
            status_code=400,
            detail=f"{label} index {index} out of range (0-{outcome.item_count - 1})",
        )


# --- Endpoints ---


@router.get("/grammar/{language}/categories", response_model=CategoriesResponse)
async def get_grammar_categories(
    language: str = Path(..., description="Language code (e.g., 'kope', 'french')"),
) -> CategoriesResponse:
    """
    Fetch all grammar categories for a language.

    Args:
        language: Target language code

    Returns:
        CategoriesResponse with categories

    Raises:
        HTTPException: 500 on database error
    """
    try:
        language_code = _stored_language_code(language)

        def read(conn: sqlite3.Connection) -> dict | None:
            found = _read_document(conn, language_code)
            return None if found is None else found[1]

        doc = await run_db(read)

        if not doc:
            # Return empty category shells instead of 404
            logger.info(f"No grammar system found for {language_code}, returning empty shells")
            empty_categories = [GrammarCategory(name=c) for c in VALID_CATEGORIES]
            return CategoriesResponse(
                language_code=language_code,
                categories=empty_categories,
                count=len(empty_categories),
            )

        categories = []
        for category_name in VALID_CATEGORIES:
            cat_data = doc.get("categories", {}).get(category_name, {})
            categories.append(
                GrammarCategory(
                    name=category_name,
                    description=cat_data.get("description", ""),
                    subcategories=cat_data.get("subcategories", []),
                    notes=cat_data.get("notes", []),
                    examples=cat_data.get("examples", []),
                    ai_confidence=cat_data.get("ai_confidence"),
                    human_verified=cat_data.get("human_verified", False),
                    updated_at=cat_data.get("updated_at"),
                )
            )

        logger.info(f"Retrieved {len(categories)} grammar categories for {language_code}")

        return CategoriesResponse(
            language_code=language_code, categories=categories, count=len(categories)
        )

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Fetch grammar categories for {language}", e) from e


@router.post(
    "/grammar/{language}/categories/{category_name}", response_model=UpdateCategoryResponse
)
async def update_grammar_category(
    language: str = Path(..., description="Language code"),
    category_name: str = Path(..., description="Category name (phonology, morphology, etc.)"),
    request: UpdateCategoryRequest = Body(...),
) -> UpdateCategoryResponse:
    """
    Update grammar category content.

    Replaces notes, subcategories, and examples for a specific category, creating
    the language's grammar document first if it has none. Auto-sets
    human_verified = true. The category's other fields (such as description) are
    left as they are.

    Args:
        language: Target language code
        category_name: Grammar category (phonology, morphology, syntax, semantics, discourse)
        request: The new notes, subcategories and examples

    Returns:
        UpdateCategoryResponse confirming the update

    Raises:
        HTTPException: 400 if invalid category, 500 on database error
    """
    try:
        _require_valid_category(category_name)
        language_code = _stored_language_code(language)

        def write(conn: sqlite3.Connection) -> bool:
            found = _read_document(conn, language_code)
            row_id, document = found or (str(uuid.uuid4()), _new_document(language_code))

            category = document.setdefault("categories", {}).setdefault(category_name, {})
            category["notes"] = [n.model_dump() for n in request.notes]
            category["subcategories"] = [s.model_dump() for s in request.subcategories]
            category["examples"] = [e.model_dump() for e in request.examples]
            category["human_verified"] = True
            category["updated_at"] = utc_now_iso()

            if found:
                _write_document(conn, row_id, document)
            else:
                conn.execute(
                    "INSERT INTO grammar_systems (id, data) VALUES (?, ?)",
                    (row_id, json.dumps(document, ensure_ascii=False)),
                )
            return found is None

        created = await run_db(write, write=True)

        if created:
            logger.info(f"Created new grammar system for {language_code}")
        logger.info(f"Updated grammar category '{category_name}' for {language_code}")

        return UpdateCategoryResponse(
            success=True, category_name=category_name, language_code=language_code, action="updated"
        )

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Update grammar category {category_name} for {language}", e) from e


@router.patch(
    "/grammar/{language}/categories/{category_name}/verify", response_model=VerifyCategoryResponse
)
async def verify_grammar_category(
    language: str = Path(..., description="Language code"),
    category_name: str = Path(..., description="Category name"),
    request: VerifyRequest = Body(...),
) -> VerifyCategoryResponse:
    """
    Update human_verified status for a grammar category.

    Args:
        language: Target language code
        category_name: Grammar category to verify
        request: Contains human_verified status

    Returns:
        VerifyCategoryResponse confirming the update

    Raises:
        HTTPException: 400 if invalid category, 404 if not found, 500 on database error
    """
    try:
        _require_valid_category(category_name)
        language_code = _stored_language_code(language)

        outcome = await run_db(
            lambda conn: _set_verified(
                conn, language_code, category_name, None, 0, request.human_verified
            ),
            write=True,
        )
        _raise_unless_ok(outcome, language, category_name, None, 0)

        logger.info(
            f"Updated verification for '{category_name}' in "
            f"grammar for {language_code}: {request.human_verified}"
        )

        return VerifyCategoryResponse(
            success=True,
            category_name=category_name,
            language_code=language_code,
            human_verified=request.human_verified,
        )

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Verify grammar category {category_name} for {language}", e) from e


@router.patch(
    "/grammar/{language}/categories/{category_name}/subcategories/{index}/verify",
    response_model=VerifySubcategoryResponse,
)
async def verify_grammar_subcategory(
    language: str = Path(..., description="Language code"),
    category_name: str = Path(..., description="Category name"),
    index: int = Path(..., ge=0, description="Subcategory index"),
    request: VerifyRequest = Body(...),
) -> VerifySubcategoryResponse:
    """
    Update human_verified status for a specific subcategory.

    Args:
        language: Target language code
        category_name: Grammar category containing the subcategory
        index: Index of the subcategory in the category's subcategories array
        request: Contains human_verified status

    Returns:
        VerifySubcategoryResponse confirming the update

    Raises:
        HTTPException: 400 if invalid category/index, 404 if not found, 500 on error
    """
    try:
        _require_valid_category(category_name)
        language_code = _stored_language_code(language)

        outcome = await run_db(
            lambda conn: _set_verified(
                conn, language_code, category_name, "subcategories", index, request.human_verified
            ),
            write=True,
        )
        _raise_unless_ok(outcome, language, category_name, "subcategories", index)

        logger.info(
            f"Updated verification for subcategory '{outcome.item_name}' (index {index}) "
            f"in {category_name} for {language_code}: {request.human_verified}"
        )

        return VerifySubcategoryResponse(
            success=True,
            category_name=category_name,
            subcategory_index=index,
            subcategory_name=outcome.item_name,
            language_code=language_code,
            human_verified=request.human_verified,
        )

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Verify subcategory {index} in {category_name} for {language}", e) from e


@router.patch(
    "/grammar/{language}/categories/{category_name}/notes/{index}/verify",
    response_model=VerifyNoteResponse,
)
async def verify_grammar_note(
    language: str = Path(..., description="Language code"),
    category_name: str = Path(..., description="Category name"),
    index: int = Path(..., ge=0, description="Note index"),
    request: VerifyRequest = Body(...),
) -> VerifyNoteResponse:
    """
    Update human_verified status for a specific note.

    Args:
        language: Target language code
        category_name: Grammar category containing the note
        index: Index of the note in the category's notes array
        request: Contains human_verified status

    Returns:
        VerifyNoteResponse confirming the update

    Raises:
        HTTPException: 400 if invalid category/index, 404 if not found, 500 on error
    """
    try:
        _require_valid_category(category_name)
        language_code = _stored_language_code(language)

        outcome = await run_db(
            lambda conn: _set_verified(
                conn, language_code, category_name, "notes", index, request.human_verified
            ),
            write=True,
        )
        _raise_unless_ok(outcome, language, category_name, "notes", index)

        logger.info(
            f"Updated verification for note index {index} "
            f"in {category_name} for {language_code}: {request.human_verified}"
        )

        return VerifyNoteResponse(
            success=True,
            category_name=category_name,
            note_index=index,
            language_code=language_code,
            human_verified=request.human_verified,
        )

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Verify note {index} in {category_name} for {language}", e) from e


@router.patch(
    "/grammar/{language}/categories/{category_name}/examples/{index}/verify",
    response_model=VerifyExampleResponse,
)
async def verify_grammar_example(
    language: str = Path(..., description="Language code"),
    category_name: str = Path(..., description="Category name"),
    index: int = Path(..., ge=0, description="Example index"),
    request: VerifyRequest = Body(...),
) -> VerifyExampleResponse:
    """
    Update human_verified status for a specific example.

    Args:
        language: Target language code
        category_name: Grammar category containing the example
        index: Index of the example in the category's examples array
        request: Contains human_verified status

    Returns:
        VerifyExampleResponse confirming the update

    Raises:
        HTTPException: 400 if invalid category/index, 404 if not found, 500 on error
    """
    try:
        _require_valid_category(category_name)
        language_code = _stored_language_code(language)

        outcome = await run_db(
            lambda conn: _set_verified(
                conn, language_code, category_name, "examples", index, request.human_verified
            ),
            write=True,
        )
        _raise_unless_ok(outcome, language, category_name, "examples", index)

        logger.info(
            f"Updated verification for example index {index} "
            f"in {category_name} for {language_code}: {request.human_verified}"
        )

        return VerifyExampleResponse(
            success=True,
            category_name=category_name,
            example_index=index,
            language_code=language_code,
            human_verified=request.human_verified,
        )

    except HTTPException:
        raise
    except Exception as e:
        raise api_error(f"Verify example {index} in {category_name} for {language}", e) from e
