"""
Phrase index MCP tool: get_phrase_context.

One parameterized tool serving two use cases:

  (a) Cross-lingual reuse. AI is translating an English verse; pass the
      English text with language_code="english" and location_text_language
      set to the target — get English 4-grams plus verified target
      translations at other locations for pattern-matching.

  (b) Intra-target consistency. AI has a target-language draft; pass the
      draft with language_code=<target> and default location_text_language
      — get target 4-grams plus verified target text at other locations.

The stored phrase form is canonical:
    phrase = " ".join(tokenize_verse(text))
This tool MUST build lookup keys with the exact same form as the builder.
A mismatch is the most plausible silent-failure mode.
"""

import json
import sqlite3
from typing import Any

from db_connector.sqlite_connection import run_db
from mcp_server.tools.base import (
    ToolError,
    error_response,
    validate_language,
)
from utils.word_index.tokenizer import tokenize_verse

# n-gram size — must match utils/phrase_index/builder.py N_PHRASE.
N_PHRASE = 4

# Input size guards. MAX_TEXT_CHARS is the LLM's natural per-call budget
# (~50K chars ≈ a long chapter).
MAX_TEXT_CHARS = 50_000
# Bounds the phrase lookup and the downstream result set. Enforced after
# dedup so a huge repeated-token blob doesn't slip through.
MAX_UNIQUE_4GRAMS = 5_000
# Upper bound on a language code. The value is echoed in error messages and
# bound into a query, so an arbitrarily long string is cheap to send and
# pointless to process.
MAX_LANGUAGE_CODE_LEN = 64

_PHRASES_SQL = (
    "SELECT phrase, n, df, min_word_df, locations FROM phrase_index "
    "WHERE language_code = ? AND min_word_df <= ? "
    "AND phrase IN (SELECT value FROM json_each(?)) ORDER BY phrase"
)

# Verse texts at a set of references, bound as one JSON array of
# [book_code, chapter, verse] (a candidate set can reach one reference per
# verse of the language, more than three bound variables each would allow).
# Written as a row-value IN so the planner probes the bible_texts
# (language_code, book_code, chapter, verse) unique index once per reference.
# Do not rewrite it as `bible_texts JOIN json_each(?) ON ...`: the planner then
# scans every verse of the language and re-reads the whole array for each one
# (seconds at a thousand references, minutes at ten thousand).
# Base-language text is in english_text and every row counts; other languages
# use translated_text and only human-verified rows (English rows hold 0).
_BASE_TEXTS_SQL = (
    "SELECT book_code, chapter, verse, english_text FROM bible_texts "
    "WHERE language_code = ? AND (book_code, chapter, verse) IN "
    "(SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]'), "
    "json_extract(value, '$[2]') FROM json_each(?))"
)
_TARGET_TEXTS_SQL = (
    "SELECT book_code, chapter, verse, translated_text FROM bible_texts "
    "WHERE language_code = ? AND (book_code, chapter, verse) IN "
    "(SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]'), "
    "json_extract(value, '$[2]') FROM json_each(?)) AND human_verified = 1"
)


async def get_phrase_context(
    language_code: str,
    text: str,
    location_text_language: str | None = None,
    book_code: str | None = None,
    chapter: int | None = None,
    verse: int | None = None,
    min_word_df_max: int = 200,
    max_locations_per_phrase: int = 10,
) -> dict[str, Any]:
    """
    Find recurring distinctive 4-grams in `text` and return where else they
    appear in the corpus, with verified text at those locations.

    Args:
        language_code: Which phrase_index to query. For source-side reuse
            (cross-lingual), pass "english". For intra-target consistency,
            pass the target language code. Must match the language of `text`.
        text: Text to scan for recurring 4-grams; must be in `language_code`.
        location_text_language: Language to fetch text in at each location.
            Defaults to language_code. Set to a different language for
            cross-lingual reuse (e.g., scan English, fetch target).
        book_code, chapter, verse: Optional self-reference. If any is set,
            all three must be set; the tuple is excluded from returned
            locations. book_code is lowercased on entry to match stored form.
        min_word_df_max: Scaffolding filter — keep only phrases whose rarest
            token appears in <= N verses. Default 200 (empirically drops
            "the children of israel"-style phrases where "israel" is
            everywhere). Use 50 for the most distinctive only.
        max_locations_per_phrase: Cap locations per phrase (default 10).

    Returns:
        {phrase_language, location_text_language, self_ref, phrases: [...]}
        with phrases ordered by min_word_df asc, df desc. Empty phrases list
        is a normal result (no recurring distinctive matches).
    """
    try:
        # Input size guards — check BEFORE any DB / regex work.
        if len(text) > MAX_TEXT_CHARS:
            raise ToolError(
                "invalid_input",
                f"text length {len(text)} exceeds max {MAX_TEXT_CHARS}",
                {"len": len(text), "max": MAX_TEXT_CHARS},
            )
        if len(language_code) > MAX_LANGUAGE_CODE_LEN:
            raise ToolError(
                "invalid_input",
                f"language_code length exceeds max {MAX_LANGUAGE_CODE_LEN}",
                {"len": len(language_code), "max": MAX_LANGUAGE_CODE_LEN},
            )
        if (
            location_text_language is not None
            and len(location_text_language) > MAX_LANGUAGE_CODE_LEN
        ):
            raise ToolError(
                "invalid_input",
                f"location_text_language length exceeds max {MAX_LANGUAGE_CODE_LEN}",
                {"len": len(location_text_language), "max": MAX_LANGUAGE_CODE_LEN},
            )

        # Partial self-ref guard — all-or-nothing. A partial tuple would
        # silently produce a no-op exclusion (no stored location matches
        # the partial tuple), masking caller intent.
        self_ref_parts = (book_code, chapter, verse)
        if any(p is not None for p in self_ref_parts) and not all(
            p is not None for p in self_ref_parts
        ):
            raise ToolError(
                "invalid_input",
                "self-ref requires all of book_code, chapter, verse, or none of them",
                {"book_code": book_code, "chapter": chapter, "verse": verse},
            )

        # Validate languages. validate_language folds case for its own lookup but
        # leaves our variable alone, and the stored codes are lowercase, so we
        # MUST normalize after validation — otherwise a caller passing
        # "Bughotu" silently matches zero rows.
        await validate_language(language_code)
        language_code = language_code.lower()

        if location_text_language is None:
            location_text_language = language_code
        # Always validated (even when it equals language_code): the returned
        # document says whether the location language is the base language,
        # which picks the text column and the verified-only filter.
        location_language_doc = await validate_language(location_text_language)
        location_text_language = location_text_language.lower()
        texts_sql = (
            _BASE_TEXTS_SQL if location_language_doc.get("is_base_language") else _TARGET_TEXTS_SQL
        )

        # Lowercase book_code on entry so self-ref exclusion matches the
        # stored canonical form. An LLM passing "Leviticus" would otherwise
        # silently miss the exclusion.
        if book_code is not None:
            book_code = book_code.lower()

        # Tokenize input, generate 4-grams, dedup preserving first-occurrence
        # order. Canonical form MUST match the builder's " ".join(tokens).
        tokens = tokenize_verse(text)
        seen: set[str] = set()
        unique_4grams: list[str] = []
        for i in range(len(tokens) - N_PHRASE + 1):
            phrase = " ".join(tokens[i : i + N_PHRASE])
            if phrase not in seen:
                seen.add(phrase)
                unique_4grams.append(phrase)

        if not unique_4grams:
            return {
                "phrase_language": language_code,
                "location_text_language": location_text_language,
                "self_ref": _self_ref_dict(book_code, chapter, verse),
                "phrases": [],
            }

        if len(unique_4grams) > MAX_UNIQUE_4GRAMS:
            raise ToolError(
                "invalid_input",
                f"unique 4-gram count {len(unique_4grams)} exceeds max {MAX_UNIQUE_4GRAMS}",
                {"unique_4grams": len(unique_4grams), "max": MAX_UNIQUE_4GRAMS},
            )

        def read(
            conn: sqlite3.Connection,
        ) -> tuple[list[dict[str, Any]], dict[str, list[dict]], dict[tuple, str]]:
            # One batched phrase lookup. Misses (non-recurring phrases) just
            # don't come back. The min_word_df filter rides on the same query.
            phrase_rows = [
                {
                    "phrase": phrase,
                    "n": n,
                    "df": df,
                    "min_word_df": min_word_df,
                    "locations": json.loads(locations),
                }
                for phrase, n, df, min_word_df, locations in conn.execute(
                    _PHRASES_SQL,
                    (language_code, min_word_df_max, json.dumps(unique_4grams, ensure_ascii=False)),
                )
            ]

            # For each phrase, take an oversampled candidate slice of its
            # stored locations (in book_code, chapter, verse order). The
            # oversample protects cross-lingual queries where the first
            # locations may all be unverified in the target language — which
            # would otherwise return zero despite verified renderings existing
            # later.
            oversample = max(3 * max_locations_per_phrase, 30)
            candidate_refs: set[tuple[str, int, int]] = set()
            per_phrase_candidates: dict[str, list[dict[str, Any]]] = {}

            for row in phrase_rows:
                picks: list[dict[str, Any]] = []
                for loc in row["locations"]:
                    if (
                        book_code is not None
                        and loc["book_code"] == book_code
                        and loc["chapter"] == chapter
                        and loc["verse"] == verse
                    ):
                        continue
                    picks.append(loc)
                    candidate_refs.add((loc["book_code"], loc["chapter"], loc["verse"]))
                    if len(picks) >= oversample:
                        break
                per_phrase_candidates[row["phrase"]] = picks

            # One batched text lookup for every candidate reference. An empty
            # candidate set is possible if every phrase's locations were the
            # self-ref only.
            text_map: dict[tuple[str, int, int], str] = {}
            if candidate_refs:
                refs_json = json.dumps([list(ref) for ref in candidate_refs], ensure_ascii=False)
                for ref_book, ref_chapter, ref_verse, verse_text in conn.execute(
                    texts_sql, (location_text_language, refs_json)
                ):
                    text_map[(ref_book, ref_chapter, ref_verse)] = verse_text or ""

            return phrase_rows, per_phrase_candidates, text_map

        phrase_rows, per_phrase_candidates, text_map = await run_db(read)

        # Build result: per phrase, trim to max_locations_per_phrase in stored
        # order, drop phrases whose post-trim locations list is empty.
        # Returning a recurring phrase with zero examples wastes the AI's
        # tokens and offers no actionable signal.
        result_phrases: list[dict[str, Any]] = []
        for row in phrase_rows:
            phrase = row["phrase"]
            enriched: list[dict[str, Any]] = []
            for loc in per_phrase_candidates.get(phrase, []):
                key = (loc["book_code"], loc["chapter"], loc["verse"])
                if key not in text_map:
                    continue
                enriched.append(
                    {
                        "book_code": loc["book_code"],
                        "chapter": loc["chapter"],
                        "verse": loc["verse"],
                        "text": text_map[key],
                    }
                )
                if len(enriched) >= max_locations_per_phrase:
                    break

            if not enriched:
                continue

            result_phrases.append(
                {
                    "phrase": phrase,
                    "df": row["df"],
                    "min_word_df": row["min_word_df"],
                    "n": row["n"],
                    "locations": enriched,
                }
            )

        # Order by min_word_df asc, df desc. Python's sort is stable, so a
        # single key tuple gives a stable tie-break.
        result_phrases.sort(key=lambda p: (p["min_word_df"], -p["df"]))

        return {
            "phrase_language": language_code,
            "location_text_language": location_text_language,
            "self_ref": _self_ref_dict(book_code, chapter, verse),
            "phrases": result_phrases,
        }

    except ToolError as e:
        return error_response(e)


def _self_ref_dict(
    book_code: str | None,
    chapter: int | None,
    verse: int | None,
) -> dict[str, Any] | None:
    if book_code is None or chapter is None or verse is None:
        return None
    return {"book_code": book_code, "chapter": chapter, "verse": verse}
