"""
Tests for utils/phrase_index/builder.py.

Each test seeds its own SQLite file (``sqlite_db``) and reads the
``phrase_index`` rows the builder wrote.

Run with: pytest tests/unit/phrase_index/test_builder.py -v
"""

import json
import sqlite3
from pathlib import Path

import pytest

import utils.phrase_index.builder as builder_mod
from db_connector.sqlite_connection import run_db
from db_connector.sqlite_schema import init_schema
from tests.helpers import seed_sqlite_bible_texts, seed_sqlite_languages, seed_sqlite_phrase_index
from utils.phrase_index.builder import (
    MAX_LOCATIONS,
    N_PHRASE,
    PHRASE_MIN_DF,
    build_phrase_index,
)


def _emitted(db_path: Path, language_code: str | None = None) -> list[dict]:
    """The phrase_index rows in ``db_path`` (optionally one language), as dicts."""
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute(
            "SELECT language_code, phrase, n, df, min_word_df, locations, last_rebuilt "
            "FROM phrase_index WHERE ? IS NULL OR language_code = ? ORDER BY language_code, phrase",
            (language_code, language_code),
        ).fetchall()
    finally:
        connection.close()
    return [{**dict(row), "locations": json.loads(row["locations"])} for row in rows]


def _verse(lang, book, chapter, verse, text, *, human_verified=None, is_english=False):
    d = {
        "language_code": lang,
        "book_code": book,
        "chapter": chapter,
        "verse": verse,
    }
    if is_english:
        d["english_text"] = text
    else:
        d["translated_text"] = text
        if human_verified is not None:
            d["human_verified"] = human_verified
    return d


def _seed(db_path, language, is_base, verses):
    seed_sqlite_languages(db_path, [{"language_code": language, "is_base_language": is_base}])
    seed_sqlite_bible_texts(db_path, verses)


@pytest.mark.asyncio
async def test_p1_every_doc_df_ge_min(sqlite_db):
    """P1: every emitted doc has df >= PHRASE_MIN_DF (= 2)."""
    # Two verses each with the same 4-gram — df=2. And unique 4-grams in
    # each verse must NOT be emitted (df=1).
    v1 = "the quick brown fox jumps over the lazy dog"
    v2 = "why did the quick brown fox eat a large pizza"
    _seed(
        sqlite_db,
        "english",
        True,
        [
            _verse("english", "genesis", 1, 1, v1, is_english=True),
            _verse("english", "genesis", 1, 2, v2, is_english=True),
        ],
    )

    result = await build_phrase_index("english")

    emitted = _emitted(sqlite_db)
    assert result["phrases_emitted"] == len(emitted) > 0
    for doc in emitted:
        assert doc["df"] >= PHRASE_MIN_DF


@pytest.mark.asyncio
async def test_p2_locations_length_and_no_dup_verses(sqlite_db):
    """P2: len(locations) == min(df, MAX_LOCATIONS); no dup verse refs."""
    # Phrase "a b c d" in 3 distinct verses.
    _seed(
        sqlite_db,
        "english",
        True,
        [_verse("english", "genesis", 1, i, "a b c d e", is_english=True) for i in range(1, 4)],
    )

    await build_phrase_index("english")
    emitted = _emitted(sqlite_db)

    for doc in emitted:
        assert len(doc["locations"]) == min(doc["df"], MAX_LOCATIONS)
        # No duplicate verse refs in locations
        seen = set()
        for loc in doc["locations"]:
            key = (loc["book_code"], loc["chapter"], loc["verse"])
            assert key not in seen
            seen.add(key)


@pytest.mark.asyncio
async def test_p2b_df_exact_past_cap(sqlite_db):
    """
    P2b (load-bearing): df counter is exact past MAX_LOCATIONS. This test
    naked-catches the F-BUG-1 reconciliation. P2 alone passes vacuously
    under the buggy df = len(locations) impl (1000 == min(1000, 1000)).
    """
    # Use small MAX_LOCATIONS to keep the test fast.
    original_max = builder_mod.MAX_LOCATIONS
    builder_mod.MAX_LOCATIONS = 5  # small cap
    try:
        # Same 4-gram in 7 distinct verses; cap is 5.
        _seed(
            sqlite_db,
            "english",
            True,
            [
                _verse("english", "genesis", 1, i, "a b c d filler", is_english=True)
                for i in range(1, 8)
            ],
        )

        await build_phrase_index("english")
        emitted = _emitted(sqlite_db)

        # Find the "a b c d" phrase — it's the only 4-gram that recurs
        # 7 times (each of the other 4-grams differs by position).
        target = next(d for d in emitted if d["phrase"] == "a b c d")
        assert target["df"] == 7, f"df should be 7 (exact past cap), got {target['df']}"
        assert len(target["locations"]) == 5
    finally:
        builder_mod.MAX_LOCATIONS = original_max


@pytest.mark.asyncio
async def test_p4_no_df_cap(sqlite_db):
    """P4: no DF_CAP truncation — high-df phrases are kept."""
    # 50 verses with the same 4-gram → df=50 emitted, not capped.
    _seed(
        sqlite_db,
        "english",
        True,
        [
            _verse("english", "genesis", 1, i, "x y z w extra", is_english=True)
            for i in range(1, 51)
        ],
    )

    await build_phrase_index("english")
    emitted = _emitted(sqlite_db)
    max_df = max(d["df"] for d in emitted)
    assert max_df == 50


@pytest.mark.asyncio
async def test_p5_min_word_df_semantics(sqlite_db):
    """
    P5 (both halves):
        min_word_df == min(word_df[t] for t in tokens(phrase))
        min_word_df >= df
    """
    # "the tent of meeting" recurs; "tent" and "meeting" are rare, "the" and
    # "of" are common. min_word_df should equal the rarest token's word_df.
    _seed(
        sqlite_db,
        "english",
        True,
        [
            _verse("english", "genesis", 1, 1, "the tent of meeting was set up", is_english=True),
            _verse(
                "english", "genesis", 1, 2, "and the tent of meeting stood there", is_english=True
            ),
            _verse("english", "genesis", 1, 3, "the ark of the covenant", is_english=True),
        ],
    )

    await build_phrase_index("english")
    emitted = _emitted(sqlite_db)
    tent = next(d for d in emitted if d["phrase"] == "the tent of meeting")

    # Words present in each verse:
    #   v1: the, tent, of, meeting, was, set, up
    #   v2: and, the, tent, of, meeting, stood, there
    #   v3: the, ark, of, the, covenant
    # word_df: the=3, of=3, tent=2, meeting=2
    # min_word_df("the tent of meeting") = min(3, 2, 3, 2) = 2
    assert tent["min_word_df"] == 2
    assert tent["min_word_df"] >= tent["df"]  # df=2 as well


@pytest.mark.asyncio
async def test_determinism_across_runs(sqlite_db):
    """
    Two runs with identical input produce identical output (sorted by
    phrase, last_rebuilt projected out), and the second run replaces the
    first rather than adding to it.
    """
    _seed(
        sqlite_db,
        "english",
        True,
        [_verse("english", "genesis", 1, i, "a b c d e f g", is_english=True) for i in range(1, 4)],
    )

    def without_timestamps(rows):
        return [{k: v for k, v in row.items() if k != "last_rebuilt"} for row in rows]

    await build_phrase_index("english")
    first = without_timestamps(_emitted(sqlite_db))
    await build_phrase_index("english")
    second = without_timestamps(_emitted(sqlite_db))

    assert first
    assert first == second


@pytest.mark.asyncio
async def test_idempotent_delete_only_target_language(sqlite_db):
    """Rebuild deletes only target language_code; foreign-lang rows survive."""
    # Pre-seed phrase_index with foreign-language rows.
    seed_sqlite_phrase_index(
        sqlite_db,
        [
            {
                "language_code": "french",
                "phrase": "le tent",
                "n": 2,
                "df": 5,
                "min_word_df": 10,
                "locations": [],
            },
        ],
    )
    _seed(
        sqlite_db,
        "english",
        True,
        [
            _verse("english", "genesis", 1, 1, "a b c d e", is_english=True),
            _verse("english", "genesis", 1, 2, "a b c d f", is_english=True),
        ],
    )

    await build_phrase_index("english")
    remaining = _emitted(sqlite_db)
    assert any(d["language_code"] == "french" for d in remaining)


@pytest.mark.asyncio
async def test_no_short_verse_docs(sqlite_db):
    """
    Verses with < 4 tokens contribute no docs. Every emitted doc has n == 4.
    """
    _seed(
        sqlite_db,
        "english",
        True,
        [
            _verse("english", "genesis", 1, 1, "jesus wept", is_english=True),  # 2 tokens
            _verse("english", "genesis", 1, 2, "jesus wept", is_english=True),
            _verse("english", "genesis", 1, 3, "a b c d recurring", is_english=True),
            _verse("english", "genesis", 1, 4, "a b c d recurring", is_english=True),
        ],
    )

    await build_phrase_index("english")
    emitted = _emitted(sqlite_db)
    assert all(d["n"] == N_PHRASE for d in emitted)
    # "jesus wept" is only 2 tokens — no doc from those verses.
    assert not any(d["phrase"] == "jesus wept" for d in emitted)


@pytest.mark.asyncio
async def test_intra_verse_repeat_dedup(sqlite_db):
    """
    Same 4-gram twice within one verse counts df once and appears in
    locations once.
    """
    # "a b c d" appears twice in verse 1 (5-token overlap), then once in verse 2.
    # Actually, to appear twice within a single verse: "a b c d x a b c d" —
    # 4-grams starting at pos 0 and pos 5.
    _seed(
        sqlite_db,
        "english",
        True,
        [
            _verse("english", "genesis", 1, 1, "a b c d x a b c d", is_english=True),
            _verse("english", "genesis", 1, 2, "a b c d ending", is_english=True),
        ],
    )

    await build_phrase_index("english")
    emitted = _emitted(sqlite_db)
    target = next(d for d in emitted if d["phrase"] == "a b c d")
    # 2 distinct verses, despite twice-in-verse-1.
    assert target["df"] == 2
    keys = [(loc["book_code"], loc["chapter"], loc["verse"]) for loc in target["locations"]]
    assert keys == [("genesis", 1, 1), ("genesis", 1, 2)]


@pytest.mark.asyncio
async def test_verified_only_filter_non_base(sqlite_db):
    """
    Target-language build: unverified verses do not contribute.
    English build: all verses contribute (no human_verified filter).
    """
    _seed(
        sqlite_db,
        "bughotu",
        False,
        [
            _verse("bughotu", "genesis", 1, 1, "a b c d recurring", human_verified=True),
            _verse("bughotu", "genesis", 1, 2, "a b c d recurring", human_verified=True),
            # Unverified recurring — must NOT contribute.
            _verse("bughotu", "genesis", 1, 3, "x y z w unverified", human_verified=False),
            _verse("bughotu", "genesis", 1, 4, "x y z w unverified", human_verified=False),
        ],
    )

    await build_phrase_index("bughotu")
    emitted = _emitted(sqlite_db)
    phrases = {d["phrase"] for d in emitted}
    assert "a b c d" in phrases
    assert "x y z w" not in phrases  # unverified pair should be filtered


@pytest.mark.asyncio
async def test_empty_build_removes_old_rows(sqlite_db):
    """
    Verified-only target build with zero verified verses: no crash, returns
    phrases_emitted=0, and the language's previous rows are gone.
    """
    seed_sqlite_phrase_index(
        sqlite_db,
        [
            {
                "language_code": "bughotu",
                "phrase": "old stale phrase row",
                "n": 4,
                "df": 2,
                "min_word_df": 2,
                "locations": [],
            }
        ],
    )
    _seed(
        sqlite_db,
        "bughotu",
        False,
        [
            _verse("bughotu", "genesis", 1, 1, "a b c d e", human_verified=False),
            _verse("bughotu", "genesis", 1, 2, "a b c d f", human_verified=False),
        ],
    )

    result = await build_phrase_index("bughotu")
    assert result["phrases_emitted"] == 0
    assert _emitted(sqlite_db, "bughotu") == []


@pytest.mark.asyncio
async def test_failed_insert_keeps_previous_index(sqlite_db, monkeypatch):
    """
    The delete and the inserts are one transaction: an insert that fails
    (here a NULL last_rebuilt, which breaks NOT NULL) leaves the previous
    rows in place instead of an empty or partial index.
    """
    _seed(
        sqlite_db,
        "english",
        True,
        [_verse("english", "genesis", 1, i, "a b c d e", is_english=True) for i in (1, 2)],
    )
    await build_phrase_index("english")
    before = _emitted(sqlite_db)
    assert before

    monkeypatch.setattr(builder_mod, "utc_now_iso", lambda: None)
    with pytest.raises(sqlite3.IntegrityError):
        await build_phrase_index("english")

    assert _emitted(sqlite_db) == before


@pytest.mark.asyncio
async def test_db_path_is_used_for_read_and_write(sqlite_db, tmp_path):
    """
    With db_path set, the source rows are read from that file and the index
    is written there; the default database is not touched. The source rows
    exist only in the scratch file, so a read that ignored db_path would
    find no verses.
    """
    scratch = tmp_path / "scratch.sqlite3"
    await run_db(init_schema, scratch, write=True)
    _seed(
        scratch,
        "english",
        True,
        [_verse("english", "genesis", 1, i, "a b c d e", is_english=True) for i in (1, 2)],
    )

    result = await build_phrase_index("english", db_path=scratch)

    assert result["phrases_emitted"] == 2
    assert [row["phrase"] for row in _emitted(scratch)] == ["a b c d", "b c d e"]
    assert _emitted(sqlite_db) == []
