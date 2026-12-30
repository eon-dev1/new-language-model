"""
Shared fixtures for MCP server tests.

Seeds a temporary SQLite file with test data matching schema_definition.py.
"""

from datetime import datetime

import pytest

from tests.helpers import (
    seed_sqlite_bible_books,
    seed_sqlite_bible_texts,
    seed_sqlite_correction_log,
    seed_sqlite_dictionaries,
    seed_sqlite_languages,
    seed_sqlite_notes,
)

# Test data matching actual schema from schema_definition.py
TEST_LANGUAGES = [
    {
        "_id": "lang_english",
        "language_code": "english",
        "language_name": "English",
        "is_base_language": True,
        "status": "active",
        "created_at": datetime(2024, 1, 1),
        "translation_stats": {
            "books_started": 66,
            "books_completed": 66,
            "verses_translated": 31102,
        },
        "metadata": {"creator": "system"},
    },
    {
        "_id": "lang_heb",
        "language_code": "heb",
        "language_name": "Hebrew",
        "is_base_language": False,
        "status": "active",
        "created_at": datetime(2024, 1, 1),
        "translation_stats": {
            "books_started": 5,
            "books_completed": 2,
            "verses_translated": 1500,
        },
        "metadata": {"creator": "test"},
    },
    {
        "_id": "lang_bughotu",
        "language_code": "bughotu",
        "language_name": "Bughotu",
        "is_base_language": False,
        "status": "active",
        "created_at": datetime(2024, 1, 1),
        "translation_stats": {
            "books_started": 1,
            "books_completed": 0,
            "verses_translated": 2,
        },
        "metadata": {"creator": "test"},
    },
]

TEST_BIBLE_BOOKS = [
    {
        "_id": "book_eng_genesis",
        "language_code": "english",
        "language_name": "English",
        "book_name": "Genesis",
        "book_code": "genesis",
        "translation_type": "human",
        "total_chapters": 50,
        "total_verses": 1533,
        "chapters": [
            {"chapter": 1, "verse_count": 31},
            {"chapter": 2, "verse_count": 25},
        ],
        "created_at": datetime(2024, 1, 1),
        "translation_status": "complete",
        "metadata": {"testament": "old", "canonical_order": 1, "translator_type": "human"},
    },
    {
        "_id": "book_heb_genesis",
        "language_code": "heb",
        "language_name": "Hebrew",
        "book_name": "בראשית",
        "book_code": "genesis",
        "translation_type": "human",
        "total_chapters": 50,
        "total_verses": 1533,
        "chapters": [{"chapter": 1, "verse_count": 31}],
        "created_at": datetime(2024, 1, 1),
        "translation_status": "in_progress",
        "metadata": {"testament": "old", "canonical_order": 1, "translator_type": "human"},
    },
    {
        "_id": "book_bughotu_genesis_ai",
        "language_code": "bughotu",
        "language_name": "Bughotu",
        "book_name": "Genesis",
        "book_code": "genesis",
        "translation_type": "ai",
        "total_chapters": 50,
        "total_verses": 1533,
        "chapters": [{"chapter": 1, "verse_count": 31}],
        "created_at": datetime(2024, 1, 1),
        "translation_status": "in_progress",
        "metadata": {"testament": "old", "canonical_order": 1, "translator_type": "ai"},
    },
]

# Expanded test data for batch testing (15 verses total)
# English Genesis 1:1-10 (10 verses) + Hebrew Genesis 1:1-5 (5 verses)
_ENGLISH_GENESIS_VERSES = [
    "In the beginning God created the heavens and the earth.",
    "Now the earth was formless and empty, darkness was over the surface of the deep.",
    "And God said, Let there be light, and there was light.",
    "God saw that the light was good, and he separated the light from the darkness.",
    "God called the light day, and the darkness he called night.",
    "And God said, Let there be a vault between the waters.",
    "So God made the vault and separated the water under the vault from the water above it.",
    "God called the vault sky. And there was evening, and there was morning.",
    "And God said, Let the water under the sky be gathered to one place.",
    "God called the dry ground land, and the gathered waters he called seas.",
]

_HEBREW_GENESIS_VERSES = [
    "בראשית ברא אלהים את השמים ואת הארץ",
    "והארץ היתה תהו ובהו וחשך על פני תהום",
    "ויאמר אלהים יהי אור ויהי אור",
    "וירא אלהים את האור כי טוב",
    "ויקרא אלהים לאור יום ולחשך קרא לילה",
]

# Bughotu Genesis 1:3-7 (AI translations)
_BUGHOTU_GENESIS_VERSES_AI = {
    3: "Na God ke taram, 'Ke rarangai ke atu mai,' ma na rarangai ke atu mai.",
    4: "Na God ke re'a na rarangai ke ke'a, ma ke tufa'i na rarangai hahoru na vunagi.",
    5: "Na God ke goroa na rarangai 'Dani,' ma na vunagi ke goroa 'Bongi.' (AI version)",
    6: "Na God ke taram, 'Ke tohu i loko na beti ke tufa'i na beti hahoru na beti.'",
    7: "Na God ke au'uta na tohu ma ke tufa'i na beti i raro na tohu.",
}

TEST_BIBLE_TEXTS = [
    # English Genesis 1:1-10 (10 verses for batch testing)
    *[
        {
            "_id": f"verse_eng_gen_1_{i + 1}",
            "language_code": "english",
            "book_code": "genesis",
            "chapter": 1,
            "verse": i + 1,
            "translation_type": "human",
            "english_text": _ENGLISH_GENESIS_VERSES[i],
            "created_at": datetime(2024, 1, 1),
        }
        for i in range(10)
    ],
    # Hebrew Genesis 1:1-5 (5 verses for batch testing)
    *[
        {
            "_id": f"verse_heb_gen_1_{i + 1}",
            "language_code": "heb",
            "book_code": "genesis",
            "chapter": 1,
            "verse": i + 1,
            "translation_type": "human",
            "translated_text": _HEBREW_GENESIS_VERSES[i],
            "human_verified": i < 3,  # First 3 verified, last 2 not
            "created_at": datetime(2024, 1, 1),
        }
        for i in range(5)
    ],
    # Bughotu Genesis 1:3-7 (AI translations for parallel fetch testing; one row per verse)
    *[
        {
            "_id": f"verse_bughotu_gen_1_{v}_ai",
            "language_code": "bughotu",
            "book_code": "genesis",
            "chapter": 1,
            "verse": v,
            "translation_type": "ai",
            "translated_text": _BUGHOTU_GENESIS_VERSES_AI[v],
            "human_verified": False,
            "created_at": datetime(2024, 1, 1),
        }
        for v in [3, 4, 5, 6, 7]
    ],
]

TEST_DICTIONARIES = [
    {
        "_id": "dict_heb_human",
        "language_code": "heb",
        "language_name": "Hebrew",
        "translation_type": "human",
        "dictionary_name": "Hebrew Human Dictionary",
        "entry_count": 2,
        "entries": [
            {
                "word": "בראשית",
                "definition": "In the beginning",
                "part_of_speech": "noun",
                "examples": ["Genesis 1:1"],
                "human_verified": True,
                "created_at": datetime(2024, 1, 1),
            },
            {
                "word": "אלהים",
                "definition": "God, gods",
                "part_of_speech": "noun",
                "examples": ["Genesis 1:1"],
                "human_verified": False,
                "created_at": datetime(2024, 1, 1),
            },
        ],
        "created_at": datetime(2024, 1, 1),
    }
]

TEST_LANGUAGE_NOTES = [
    {
        "_id": "notes_heb",
        "language_code": "heb",
        "notes": [
            {
                "id": "note-1",
                # Titles derived mechanically from text by the migration's
                # _derive_title rule (≤60 chars → verbatim). Keeps the same
                # search-hit counts the legacy tests assert against.
                "title": "Hebrew uses right-to-left script",
                "text": "Hebrew uses right-to-left script",
                "created_at": datetime(2024, 1, 1),
                "updated_at": datetime(2024, 3, 1),
            },
            {
                "id": "note-2",
                "title": "Verb conjugation changes by gender",
                "text": "Verb conjugation changes by gender",
                "created_at": datetime(2024, 1, 2),
                "updated_at": datetime(2024, 2, 1),
            },
            {
                "id": "note-3",
                "title": "Nouns have masculine and feminine forms",
                "text": "Nouns have masculine and feminine forms",
                "created_at": datetime(2024, 1, 3),
                "updated_at": datetime(2024, 1, 20),
            },
            {
                "id": "note-4",
                "title": "Construct state links two nouns",
                "text": "Construct state links two nouns",
                "created_at": datetime(2024, 1, 4),
                "updated_at": datetime(2024, 1, 15),
            },
            {
                "id": "note-5",
                "title": "Definite article ha- prefixed to noun",
                "text": "Definite article ha- prefixed to noun",
                "created_at": datetime(2024, 1, 5),
                "updated_at": datetime(2024, 1, 10),
            },
        ],
    },
    {
        # Separate doc so heb's count assertions (total=5) stay valid while
        # giving the title-only / dedup search tests a dedicated surface.
        "_id": "notes_bughotu",
        "language_code": "bughotu",
        "notes": [
            {
                "id": "bn-1",
                # "telicity" appears only in title — body has no match
                "title": "telicity marker overview",
                "text": "Aspect particles indicate event completion",
                "created_at": datetime(2024, 1, 1),
                "updated_at": datetime(2024, 1, 1),
            },
            {
                "id": "bn-2",
                # "aspect" appears in both title and body → must dedup to 1 hit
                "title": "aspect overview",
                "text": "aspect marking is suffixal",
                "created_at": datetime(2024, 1, 2),
                "updated_at": datetime(2024, 1, 2),
            },
            {
                "id": "bn-3",
                # "suffixal" appears only in body — title has no match
                "title": "morphology essentials",
                "text": "Verb agreement is suffixal not prefixal",
                "created_at": datetime(2024, 1, 3),
                "updated_at": datetime(2024, 1, 3),
            },
        ],
    },
]

TEST_CORRECTION_LOG = [
    {
        "_id": "corr-1",
        "language_code": "heb",
        "content_type": "bible_verse",
        "content_reference": {"book": "genesis", "chapter": 1, "verse": 1},
        "original_text": "In beginning God created the heavens",
        "what_was_wrong": "Missing article before beginning",
        "correction": "In the beginning God created the heavens",
        "created_at": datetime(2024, 3, 1),
    },
    {
        "_id": "corr-2",
        "language_code": "heb",
        "content_type": "dictionary_entry",
        "content_reference": {"word": "שלום"},
        "original_text": "shalom means peace only",
        "what_was_wrong": "Incomplete: shalom also means hello and goodbye",
        "correction": "shalom means peace, hello, and goodbye",
        "created_at": datetime(2024, 2, 1),
    },
    {
        "_id": "corr-3",
        "language_code": "heb",
        "content_type": "bible_verse",
        "content_reference": {"book": "genesis", "chapter": 1, "verse": 2},
        "original_text": "Earth was void",
        "what_was_wrong": "Missing formless in the description",
        "correction": "Earth was formless and void",
        "created_at": datetime(2024, 1, 15),
    },
    {
        "_id": "corr-4",
        "language_code": "heb",
        "content_type": "grammar_category",
        "content_reference": {"category": "phonology"},
        "original_text": "Hebrew has 22 letters",
        "what_was_wrong": "Letters are consonants, not full characters",
        "correction": "Hebrew has 22 consonant phonemes",
        "created_at": datetime(2024, 1, 5),
    },
    {
        "_id": "corr-5",
        "language_code": "heb",
        "content_type": "bible_verse",
        "content_reference": {"book": "genesis", "chapter": 1, "verse": 3},
        "original_text": "God said let there light",
        "what_was_wrong": "Missing 'be' in the command",
        "correction": "God said let there be light",
        "created_at": datetime(2024, 1, 1),
    },
]


@pytest.fixture
def mock_mcp_db(sqlite_db):
    """
    Seed the test's SQLite file with the MCP test data.

    Every tool reads SQLite through ``run_db``, so there is nothing to mock; a
    test requests this fixture for the seeding and calls the tools directly.

    Seeded: languages, bible_books, bible_texts, notes, correction_log and
    dictionaries.
    """
    seed_sqlite_languages(sqlite_db, TEST_LANGUAGES)
    seed_sqlite_bible_books(sqlite_db, TEST_BIBLE_BOOKS)
    seed_sqlite_bible_texts(sqlite_db, TEST_BIBLE_TEXTS)
    seed_sqlite_notes(sqlite_db, TEST_LANGUAGE_NOTES)
    seed_sqlite_correction_log(sqlite_db, TEST_CORRECTION_LOG)
    seed_sqlite_dictionaries(sqlite_db, TEST_DICTIONARIES)
