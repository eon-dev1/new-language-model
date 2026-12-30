"""
Tests for mcp_server/tools/phrase_index.py — get_phrase_context.

Each test seeds its own SQLite file (``sqlite_db``); the tool reads it through
``run_db``'s default path.

Run with: pytest tests/unit/phrase_index/test_tool.py -v
"""

import time

import pytest

from db_connector import sqlite_connection
from mcp_server.tools import phrase_index as phrase_tool_mod
from mcp_server.tools.phrase_index import (
    MAX_LANGUAGE_CODE_LEN,
    MAX_TEXT_CHARS,
    MAX_UNIQUE_4GRAMS,
    get_phrase_context,
)
from tests.helpers import seed_sqlite_bible_texts, seed_sqlite_languages, seed_sqlite_phrase_index


@pytest.fixture(autouse=True)
def _empty_sqlite(sqlite_db):
    """Give every test an empty SQLite file; ``_seed_languages`` fills its languages."""


def _db_path():
    return sqlite_connection._default_db_path()


def _seed_languages():
    seed_sqlite_languages(
        _db_path(),
        [
            {"language_code": "english", "language_name": "English", "is_base_language": True},
            {"language_code": "bughotu", "language_name": "Bughotu", "is_base_language": False},
        ],
    )


def _seed(collection, documents):
    seeders = {"phrase_index": seed_sqlite_phrase_index, "bible_texts": seed_sqlite_bible_texts}
    seeders[collection](_db_path(), documents)


def _phrase_doc(lang, phrase, df, min_word_df, locations):
    return {
        "language_code": lang,
        "phrase": phrase,
        "n": 4,
        "df": df,
        "min_word_df": min_word_df,
        "locations": locations,
    }


def _bt(lang, book_code, chapter, verse, text, *, verified=None, base=False):
    d = {
        "language_code": lang,
        "book_code": book_code,
        "chapter": chapter,
        "verse": verse,
    }
    if base:
        d["english_text"] = text
    else:
        d["translated_text"] = text
        if verified is not None:
            d["human_verified"] = verified
    return d


@pytest.mark.asyncio
async def test_cross_lingual_mode_returns_verified_target_text():
    """
    Cross-lingual: pass English text with location_text_language=bughotu,
    receive English phrases with only verified Bughotu text at locations.
    """
    _seed_languages()
    _seed(
        "phrase_index",
        [
            _phrase_doc(
                "english",
                "the tent of meeting",
                df=3,
                min_word_df=50,
                locations=[
                    {"book_code": "exodus", "chapter": 27, "verse": 21},
                    {"book_code": "numbers", "chapter": 1, "verse": 1},
                    {"book_code": "numbers", "chapter": 2, "verse": 2},
                ],
            ),
        ],
    )
    _seed(
        "bible_texts",
        [
            _bt("bughotu", "exodus", 27, 21, "buq-tent-meeting-1", verified=True),
            _bt("bughotu", "numbers", 1, 1, "buq-tent-meeting-2", verified=True),
            # Unverified — must be excluded
            _bt("bughotu", "numbers", 2, 2, "unverified-draft", verified=False),
        ],
    )

    result = await get_phrase_context(
        language_code="english",
        text="the tent of meeting was set up in the wilderness",
        location_text_language="bughotu",
    )

    assert result["phrase_language"] == "english"
    assert result["location_text_language"] == "bughotu"
    assert len(result["phrases"]) == 1
    p = result["phrases"][0]
    assert p["phrase"] == "the tent of meeting"
    texts = [loc["text"] for loc in p["locations"]]
    assert "buq-tent-meeting-1" in texts
    assert "buq-tent-meeting-2" in texts
    assert "unverified-draft" not in texts


@pytest.mark.asyncio
async def test_intra_target_mode_default_location_language():
    """
    Intra-target: language_code=bughotu, default location_text_language →
    returns target phrases with verified target text.
    """
    _seed_languages()
    # A Bughotu 4-gram present in the draft AND indexed in Bughotu phrase_index.
    _seed(
        "phrase_index",
        [
            _phrase_doc(
                "bughotu",
                "na tent na meeting",
                df=2,
                min_word_df=30,
                locations=[
                    {"book_code": "exodus", "chapter": 27, "verse": 21},
                ],
            ),
        ],
    )
    _seed(
        "bible_texts",
        [
            _bt("bughotu", "exodus", 27, 21, "buq-verified-text", verified=True),
        ],
    )

    result = await get_phrase_context(
        language_code="bughotu",
        text="na tent na meeting extra tokens",
    )
    assert result["location_text_language"] == "bughotu"
    assert len(result["phrases"]) == 1
    assert result["phrases"][0]["locations"][0]["text"] == "buq-verified-text"


@pytest.mark.asyncio
async def test_self_reference_excluded():
    """
    (book_code, chapter, verse) tuple is excluded from returned locations.
    """
    _seed_languages()
    _seed(
        "phrase_index",
        [
            _phrase_doc(
                "english",
                "a b c d",
                df=3,
                min_word_df=10,
                locations=[
                    {"book_code": "leviticus", "chapter": 1, "verse": 1},  # self-ref
                    {"book_code": "leviticus", "chapter": 2, "verse": 1},
                ],
            ),
        ],
    )
    _seed(
        "bible_texts",
        [
            _bt("english", "leviticus", 1, 1, "self-ref-text", base=True),
            _bt("english", "leviticus", 2, 1, "other-text", base=True),
        ],
    )

    result = await get_phrase_context(
        language_code="english",
        text="a b c d filler",
        book_code="leviticus",
        chapter=1,
        verse=1,
    )
    locs = result["phrases"][0]["locations"]
    keys = [(loc["book_code"], loc["chapter"], loc["verse"]) for loc in locs]
    assert ("leviticus", 1, 1) not in keys
    assert ("leviticus", 2, 1) in keys


@pytest.mark.asyncio
async def test_partial_self_ref_raises_tool_error():
    """Partial self-ref (book_code without chapter) is rejected."""
    _seed_languages()
    result = await get_phrase_context(
        language_code="english",
        text="a b c d",
        book_code="leviticus",  # chapter/verse missing
    )
    assert "error" in result
    assert result["error"]["code"] == "invalid_input"


@pytest.mark.asyncio
async def test_uppercase_language_code_normalized():
    """
    Uppercase language_code returns the same result as lowercase — normalizes
    after validate_language.
    """
    _seed_languages()
    _seed(
        "phrase_index",
        [
            _phrase_doc(
                "bughotu",
                "na na na na",
                df=2,
                min_word_df=5,
                locations=[
                    {"book_code": "genesis", "chapter": 1, "verse": 1},
                ],
            ),
        ],
    )
    _seed(
        "bible_texts",
        [
            _bt("bughotu", "genesis", 1, 1, "buq-text", verified=True),
        ],
    )

    upper = await get_phrase_context("Bughotu", "na na na na extra")
    lower = await get_phrase_context("bughotu", "na na na na extra")
    assert upper == lower
    assert upper["phrase_language"] == "bughotu"


@pytest.mark.asyncio
async def test_unverified_included_for_base_language():
    """
    location_text_language=english (base): no human_verified filter.
    """
    _seed_languages()
    _seed(
        "phrase_index",
        [
            _phrase_doc(
                "english",
                "a b c d",
                df=1,
                min_word_df=10,
                locations=[
                    {"book_code": "genesis", "chapter": 1, "verse": 1},
                ],
            ),
        ],
    )
    # English base rows hold human_verified = 0; the base path must not filter.
    _seed(
        "bible_texts",
        [
            _bt("english", "genesis", 1, 1, "english-text", base=True),
        ],
    )

    result = await get_phrase_context("english", "a b c d filler")
    assert result["phrases"][0]["locations"][0]["text"] == "english-text"


@pytest.mark.asyncio
async def test_min_word_df_max_filter_honored():
    """Phrases above min_word_df_max are filtered out."""
    _seed_languages()
    _seed(
        "phrase_index",
        [
            _phrase_doc(
                "english",
                "a b c d",
                df=2,
                min_word_df=50,
                locations=[
                    {"book_code": "genesis", "chapter": 1, "verse": 1},
                ],
            ),
            _phrase_doc(
                "english",
                "e f g h",
                df=2,
                min_word_df=500,
                locations=[
                    {"book_code": "genesis", "chapter": 1, "verse": 2},
                ],
            ),
        ],
    )
    _seed(
        "bible_texts",
        [
            _bt("english", "genesis", 1, 1, "kept", base=True),
            _bt("english", "genesis", 1, 2, "filtered", base=True),
        ],
    )

    result = await get_phrase_context(
        "english",
        "a b c d e f g h filler",
        min_word_df_max=200,
    )
    phrases = [p["phrase"] for p in result["phrases"]]
    assert "a b c d" in phrases
    assert "e f g h" not in phrases


@pytest.mark.asyncio
async def test_max_locations_per_phrase_cap_honored():
    """Locations are trimmed to max_locations_per_phrase."""
    _seed_languages()
    _seed(
        "phrase_index",
        [
            _phrase_doc(
                "english",
                "a b c d",
                df=5,
                min_word_df=10,
                locations=[{"book_code": "genesis", "chapter": 1, "verse": i} for i in range(1, 6)],
            ),
        ],
    )
    _seed(
        "bible_texts",
        [_bt("english", "genesis", 1, i, f"text-{i}", base=True) for i in range(1, 6)],
    )

    result = await get_phrase_context(
        "english",
        "a b c d filler",
        max_locations_per_phrase=2,
    )
    assert len(result["phrases"][0]["locations"]) == 2


@pytest.mark.asyncio
async def test_phrase_ordering_by_min_word_df_asc_then_df_desc():
    """Ordered by min_word_df ascending, df descending as tie-break."""
    _seed_languages()
    _seed(
        "phrase_index",
        [
            _phrase_doc(
                "english",
                "p1 x x x",
                df=3,
                min_word_df=100,
                locations=[{"book_code": "genesis", "chapter": 1, "verse": 1}],
            ),
            _phrase_doc(
                "english",
                "p2 y y y",
                df=5,
                min_word_df=50,
                locations=[{"book_code": "genesis", "chapter": 1, "verse": 2}],
            ),
            _phrase_doc(
                "english",
                "p3 z z z",
                df=10,
                min_word_df=50,
                locations=[{"book_code": "genesis", "chapter": 1, "verse": 3}],
            ),
        ],
    )
    _seed("bible_texts", [_bt("english", "genesis", 1, i, f"t{i}", base=True) for i in range(1, 4)])

    result = await get_phrase_context(
        "english",
        "p1 x x x p2 y y y p3 z z z filler",
    )
    phrases = [p["phrase"] for p in result["phrases"]]
    # min_word_df=50 group first, tie-broken by df desc (10 > 5), then 100.
    assert phrases == ["p3 z z z", "p2 y y y", "p1 x x x"]


@pytest.mark.asyncio
async def test_empty_locations_phrase_dropped():
    """
    Recurring phrase with zero verified renderings in location_text_language
    is DROPPED from the result — never returned with empty locations.
    """
    _seed_languages()
    _seed(
        "phrase_index",
        [
            _phrase_doc(
                "english",
                "a b c d",
                df=2,
                min_word_df=10,
                locations=[
                    {"book_code": "genesis", "chapter": 1, "verse": 1},
                ],
            ),
        ],
    )
    _seed(
        "bible_texts",
        [
            # Only unverified target text exists → verified-only filter drops it.
            _bt("bughotu", "genesis", 1, 1, "unverified", verified=False),
        ],
    )

    result = await get_phrase_context(
        "english",
        "a b c d filler",
        location_text_language="bughotu",
    )
    assert result["phrases"] == []


@pytest.mark.asyncio
async def test_empty_text_returns_empty_phrases_no_error():
    """Empty/short text → phrases: [], no error."""
    _seed_languages()
    result = await get_phrase_context("english", "")
    assert result["phrases"] == []
    assert "error" not in result


@pytest.mark.asyncio
async def test_text_exceeding_max_chars_raises(monkeypatch):
    """Text over MAX_TEXT_CHARS → ToolError, before any database lookup."""
    _seed_languages()

    async def refuse_lookup(*args, **kwargs):
        raise AssertionError("phrase lookup ran for over-long text")

    monkeypatch.setattr(phrase_tool_mod, "run_db", refuse_lookup)
    huge = "x " * ((MAX_TEXT_CHARS // 2) + 100)  # comfortably over
    assert len(huge) > MAX_TEXT_CHARS
    result = await get_phrase_context("english", huge)
    assert "error" in result
    assert result["error"]["code"] == "invalid_input"


@pytest.mark.asyncio
async def test_unique_4gram_count_exceeds_max_raises():
    """Unique 4-gram count over MAX_UNIQUE_4GRAMS → ToolError."""
    _seed_languages()
    # Build a text with distinct tokens so each 4-gram is unique.
    # For >MAX_UNIQUE_4GRAMS unique 4-grams, need >MAX_UNIQUE_4GRAMS + 3 tokens.
    n_tokens = MAX_UNIQUE_4GRAMS + 10
    tokens = [f"t{i}" for i in range(n_tokens)]
    text = " ".join(tokens)
    # But cap by MAX_TEXT_CHARS.
    if len(text) > MAX_TEXT_CHARS:
        pytest.skip("Cannot construct case within MAX_TEXT_CHARS")
    result = await get_phrase_context("english", text)
    assert "error" in result
    assert result["error"]["code"] == "invalid_input"


@pytest.mark.asyncio
async def test_over_long_language_code_raises():
    """language_code longer than MAX_LANGUAGE_CODE_LEN → ToolError."""
    _seed_languages()
    long_code = "x" * (MAX_LANGUAGE_CODE_LEN + 1)
    result = await get_phrase_context(long_code, "a b c d filler")
    assert "error" in result
    assert result["error"]["code"] == "invalid_input"


@pytest.mark.asyncio
async def test_text_from_another_language_never_returned():
    """
    Location text comes only from location_text_language: a verified verse at
    the same reference in another language is not used.
    """
    _seed_languages()
    _seed(
        "phrase_index",
        [
            _phrase_doc(
                "bughotu",
                "na tent na meeting",
                df=2,
                min_word_df=30,
                locations=[
                    {"book_code": "exodus", "chapter": 27, "verse": 21},
                    {"book_code": "exodus", "chapter": 27, "verse": 22},
                ],
            ),
        ],
    )
    _seed(
        "bible_texts",
        [
            _bt("bughotu", "exodus", 27, 21, "bughotu-text", verified=True),
            _bt("kope", "exodus", 27, 21, "kope-text-21", verified=True),
            _bt("kope", "exodus", 27, 22, "kope-text-22", verified=True),
        ],
    )

    result = await get_phrase_context("bughotu", "na tent na meeting")

    locations = result["phrases"][0]["locations"]
    assert [(loc["verse"], loc["text"]) for loc in locations] == [(21, "bughotu-text")]


@pytest.mark.asyncio
async def test_large_candidate_set_is_fast():
    """
    12,000 candidate references (400 phrases x 30 locations, every one a
    distinct verse) in one text lookup. That is more references than three
    bound parameters each would allow (32,766 / 3 = 10,922), and the lookup
    must stay an index probe per reference: the scan-shaped query takes over
    30 seconds at this size, the probe a few milliseconds, so the bound does
    not depend on machine speed. Elapsed time is measured after the call
    returns, because a started database thread cannot be cancelled.
    """
    phrase_count, locations_per_phrase = 400, 30
    reference_count = phrase_count * locations_per_phrase
    assert reference_count > 32_766 // 3

    def ref(index):
        return {"book_code": "genesis", "chapter": index // 100 + 1, "verse": index % 100 + 1}

    _seed_languages()
    phrases = [f"a{i} b{i} c{i} d{i}" for i in range(phrase_count)]
    _seed(
        "phrase_index",
        [
            _phrase_doc(
                "bughotu",
                phrase,
                df=locations_per_phrase,
                min_word_df=locations_per_phrase,
                locations=[ref(i * locations_per_phrase + j) for j in range(locations_per_phrase)],
            )
            for i, phrase in enumerate(phrases)
        ],
    )
    _seed(
        "bible_texts",
        [
            _bt("bughotu", **ref(index), text=f"verse-{index}", verified=True)
            for index in range(reference_count)
        ],
    )

    started = time.monotonic()
    result = await get_phrase_context("bughotu", " ".join(phrases))
    elapsed = time.monotonic() - started

    assert elapsed < 5, f"text lookup took {elapsed:.1f}s"
    assert len(result["phrases"]) == phrase_count
    first = next(p for p in result["phrases"] if p["phrase"] == "a0 b0 c0 d0")
    assert [loc["text"] for loc in first["locations"]] == [f"verse-{j}" for j in range(10)]
