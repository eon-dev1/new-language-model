"""Small helpers shared by tests in several directories."""

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path

from shared.storage_conventions import to_utc_iso


def as_utc(value: str | datetime) -> datetime:
    """
    Return ``value`` as an aware UTC ``datetime``.

    Accepts an ISO string or a ``datetime``. A value with no offset is read as
    UTC. Python raises ``TypeError`` when comparing naive and aware datetimes,
    so tests convert both sides through this first and never compare the
    string form.
    """
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _jsonable(value):
    """Convert a document-shaped value to what the SQLite ``data`` column stores."""
    if isinstance(value, datetime):
        return to_utc_iso(value if value.tzinfo else value.replace(tzinfo=UTC))
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    return value


def seed_sqlite_languages(db_path: Path, languages: list[dict]) -> None:
    """
    Insert language documents into the ``languages`` table of an existing file.

    For fixtures, which are synchronous and so cannot await ``run_db``. Each
    document is stored as given, except that ``_id`` is dropped (the real data
    keeps identity in the ``id`` column, not in the blob) and datetimes become
    the stored ISO form. A language already in the file is replaced, so seeding
    over the required English row is safe.
    """
    connection = sqlite3.connect(db_path)
    try:
        for language in languages:
            document = _jsonable({k: v for k, v in language.items() if k != "_id"})
            connection.execute(
                "INSERT INTO languages (id, data) VALUES (?, ?) "
                "ON CONFLICT(language_code) DO UPDATE SET data = excluded.data",
                (str(uuid.uuid4()), json.dumps(document)),
            )
        connection.commit()
    finally:
        connection.close()


def seed_sqlite_bible_books(db_path: Path, documents: list[dict]) -> None:
    """
    Insert document-shaped ``bible_books`` documents into an existing file.

    Each document is stored as given in the ``data`` column, except that
    ``_id`` becomes the ``id`` column (a new UUID when absent) and datetimes
    become the stored ISO form. ``language_code`` and ``book_code`` must be
    present: the table's generated columns and its UNIQUE key read them.
    """
    connection = sqlite3.connect(db_path)
    try:
        for document in documents:
            body = _jsonable({key: value for key, value in document.items() if key != "_id"})
            connection.execute(
                "INSERT INTO bible_books (id, data) VALUES (?, ?)",
                (str(document.get("_id") or uuid.uuid4()), json.dumps(body)),
            )
        connection.commit()
    finally:
        connection.close()


def seed_sqlite_notes(db_path: Path, documents: list[dict]) -> None:
    """
    Insert notes into the ``notes`` table of an existing file.

    Takes document-shaped ``language_notes`` documents (one per language, notes in
    an embedded ``notes`` array) and inserts one row per array element, taking
    ``language_code`` from the parent. Rows are inserted in array order, so a
    test can control the insertion order that SQLite falls back to for ties.
    """
    connection = sqlite3.connect(db_path)
    try:
        for document in documents:
            for note in document["notes"]:
                row = _jsonable(note)
                connection.execute(
                    "INSERT INTO notes (id, language_code, title, text, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        row["id"],
                        document["language_code"],
                        row["title"],
                        row["text"],
                        row["created_at"],
                        row["updated_at"],
                    ),
                )
        connection.commit()
    finally:
        connection.close()


_SEED_TIMESTAMP = "2024-01-01T00:00:00.000000+00:00"


def _json_or_none(value) -> str | None:
    return None if value is None else json.dumps(_jsonable(value), ensure_ascii=False)


def seed_sqlite_dictionaries(db_path: Path, documents: list[dict]) -> None:
    """
    Insert document-shaped dictionary documents into ``dictionaries`` and ``entries``.

    Each document (one per language, entries in an embedded ``entries`` array)
    becomes one ``dictionaries`` row, with ``_id`` as its ``id`` (a new UUID
    when absent), plus one ``entries`` row per array element. Words are stored
    exactly as given, so a test that relies on lookups must give them in
    ``normalize_word`` form. Keys with no column (``entry_count``,
    ``translation_type``) are ignored.
    """
    connection = sqlite3.connect(db_path)
    try:
        for document in documents:
            dictionary_id = str(document.get("_id") or uuid.uuid4())
            connection.execute(
                "INSERT INTO dictionaries (id, language_code, dictionary_name, created_at, "
                "language_name, categories, metadata) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    dictionary_id,
                    document["language_code"],
                    document.get("dictionary_name"),
                    _jsonable(document.get("created_at")) or _SEED_TIMESTAMP,
                    document.get("language_name"),
                    _json_or_none(document.get("categories")),
                    _json_or_none(document.get("metadata")),
                ),
            )
            for entry in document.get("entries", []):
                connection.execute(
                    "INSERT INTO entries (dictionary_id, word, definition, part_of_speech, "
                    "human_verified, etymology, examples, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        dictionary_id,
                        entry["word"],
                        entry["definition"],
                        entry.get("part_of_speech"),
                        1 if entry.get("human_verified") else 0,
                        entry.get("etymology"),
                        json.dumps(entry.get("examples", []), ensure_ascii=False),
                        _jsonable(entry.get("created_at")),
                        _jsonable(entry.get("updated_at")),
                    ),
                )
        connection.commit()
    finally:
        connection.close()


def seed_sqlite_bible_texts(db_path: Path, documents: list[dict]) -> None:
    """
    Insert document-shaped verse documents into ``bible_texts``.

    ``_id`` becomes ``id`` (a new UUID when absent); a missing ``created_at``
    gets a fixed timestamp and a missing ``human_verified`` is stored as 0, as
    the converter stores English rows.
    """
    connection = sqlite3.connect(db_path)
    try:
        for document in documents:
            connection.execute(
                "INSERT INTO bible_texts (id, language_code, book_code, chapter, verse, "
                "english_text, translated_text, human_verified, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(document.get("_id") or uuid.uuid4()),
                    document["language_code"],
                    document["book_code"],
                    document["chapter"],
                    document["verse"],
                    document.get("english_text"),
                    document.get("translated_text"),
                    1 if document.get("human_verified") else 0,
                    _jsonable(document.get("created_at")) or _SEED_TIMESTAMP,
                ),
            )
        connection.commit()
    finally:
        connection.close()


def seed_sqlite_conversations(db_path: Path, documents: list[dict]) -> None:
    """
    Insert document-shaped chat conversation documents into ``chat_conversations`` and ``messages``.

    Each document becomes one conversation row, with ``_id`` as its ``id`` (a new
    UUID when absent), plus one ``messages`` row per element of its ``messages``
    array, numbered from 0 in array order. ``message_count`` defaults to the
    number of messages but is stored as given when present, so a test can seed a
    counter that disagrees with the rows. Missing timestamps get a fixed value.
    ``tool_calls`` (a list) is stored as JSON text and ``thinking_content`` as the
    plain string. ``pending_tool_call`` (a dict) is stored as one JSON text value,
    as the code under test writes it.
    """
    connection = sqlite3.connect(db_path)
    try:
        for document in documents:
            conversation_id = str(document.get("_id") or uuid.uuid4())
            messages = document.get("messages", [])
            pending = document.get("pending_tool_call")
            connection.execute(
                "INSERT INTO chat_conversations (id, title, message_count, created_at, "
                "updated_at, pending_tool_call) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    conversation_id,
                    document.get("title", "Seeded conversation"),
                    document.get("message_count", len(messages)),
                    _jsonable(document.get("created_at")) or _SEED_TIMESTAMP,
                    _jsonable(document.get("updated_at")) or _SEED_TIMESTAMP,
                    None if pending is None else json.dumps(pending, ensure_ascii=False),
                ),
            )
            for seq, message in enumerate(messages):
                connection.execute(
                    "INSERT INTO messages (conversation_id, seq, role, content, timestamp, "
                    "tool_calls, thinking_content) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        conversation_id,
                        seq,
                        message["role"],
                        message["content"],
                        _jsonable(message.get("timestamp")) or _SEED_TIMESTAMP,
                        _json_or_none(message.get("tool_calls")),
                        message.get("thinking_content"),
                    ),
                )
        connection.commit()
    finally:
        connection.close()


def seed_sqlite_word_index(db_path: Path, documents: list[dict]) -> None:
    """
    Insert document-shaped ``word_index`` documents, one row each.

    ``occurrences`` (default ``[]``) and ``first_seen`` are stored as JSON text;
    ``last_rebuilt`` defaults to a fixed timestamp. An ``in_dictionary``
    key is ignored: SQLite computes it on read. Rows are inserted in list
    order, so a test can seed ties in an order that differs from the expected
    result order.
    """
    connection = sqlite3.connect(db_path)
    try:
        for document in documents:
            connection.execute(
                "INSERT INTO word_index (language_code, word, total_count, book_count, "
                "chapter_count, occurrences, first_seen, last_rebuilt) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    document["language_code"],
                    document["word"],
                    document["total_count"],
                    document["book_count"],
                    document["chapter_count"],
                    json.dumps(document.get("occurrences", []), ensure_ascii=False),
                    json.dumps(document["first_seen"], ensure_ascii=False),
                    _jsonable(document.get("last_rebuilt")) or _SEED_TIMESTAMP,
                ),
            )
        connection.commit()
    finally:
        connection.close()


def seed_sqlite_phrase_index(db_path: Path, documents: list[dict]) -> None:
    """
    Insert document-shaped ``phrase_index`` documents, one row each.

    ``locations`` is stored as JSON text; ``last_rebuilt`` defaults to a fixed
    timestamp.
    """
    connection = sqlite3.connect(db_path)
    try:
        for document in documents:
            connection.execute(
                "INSERT INTO phrase_index (language_code, phrase, n, df, min_word_df, "
                "locations, last_rebuilt) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    document["language_code"],
                    document["phrase"],
                    document["n"],
                    document["df"],
                    document["min_word_df"],
                    json.dumps(document["locations"], ensure_ascii=False),
                    _jsonable(document.get("last_rebuilt")) or _SEED_TIMESTAMP,
                ),
            )
        connection.commit()
    finally:
        connection.close()


def seed_sqlite_correction_log(db_path: Path, documents: list[dict]) -> None:
    """
    Insert document-shaped correction-log documents into the ``correction_log`` table.

    ``_id`` becomes the ``id`` column and the rest of the document, with
    datetimes in the stored ISO form, becomes ``data``; the generated
    ``language_code``, ``content_type`` and ``created_at`` columns fill
    themselves. Rows are inserted in list order.
    """
    connection = sqlite3.connect(db_path)
    try:
        for document in documents:
            data = _jsonable({k: v for k, v in document.items() if k != "_id"})
            connection.execute(
                "INSERT INTO correction_log (id, data) VALUES (?, ?)",
                (document["_id"], json.dumps(data, ensure_ascii=False)),
            )
        connection.commit()
    finally:
        connection.close()


def write_usfm_book(
    directory: Path,
    usfm_code: str,
    chapters: dict[int, dict[int, str]],
    *,
    file_number: int = 1,
) -> Path:
    """
    Write a minimal USFM file for one book and return its path.

    ``chapters`` maps chapter number to ``{verse number: text}``. The file name
    follows the ``NN-CODEname.usfm`` pattern the directory importer expects.
    Pass an unknown ``usfm_code`` (for example ``"FRT"``) to make a file the
    parser rejects.
    """
    lines = [f"\\id {usfm_code} Test file", "\\ide UTF-8"]
    for chapter, verses in chapters.items():
        lines.extend([f"\\c {chapter}", "\\p"])
        lines.extend(f"\\v {verse} {text}" for verse, text in verses.items())
    path = directory / f"{file_number:02d}-{usfm_code}test.usfm"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
