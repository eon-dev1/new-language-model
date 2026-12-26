# Bible Import Documentation

This document covers importing Bible data into the NLM platform.

## Overview

The NLM backend supports importing Bible text via **USFM** (Unified Standard Format Markers), the standard Bible text format.

Import:
- Upserts, so re-importing does not duplicate verses
- Creates/updates the language document automatically
- Tracks import statistics (inserted vs updated)

---

## USFM Import

### Endpoint

```
POST /api/import-bible
```

### Request Schema

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `language_code` | string | Yes | Unique identifier (e.g., "bughotu", "kope") |
| `language_name` | string | Yes | Display name (e.g., "Bughotu", "Kope") |
| `usfm_directory` | string | Yes | Absolute path to directory containing USFM files |
| `human_verified` | boolean | No | Mark all imported verses as pre-verified (default: `false`) |

### Supported File Extensions

The importer auto-detects USFM files by trying these patterns in order:
1. `*.usfm`
2. `*.SFM`
3. `*.sfm`
4. `*.USFM`

Falls back to `*.usfm` if no files match.

### Directory Structure

```
usfm_directory/
├── 01-GENbook.usfm    # Genesis
├── 02-EXObook.usfm    # Exodus
├── ...
├── 40-MATbook.usfm    # Matthew
├── ...
└── 66-REVbook.usfm    # Revelation
```

File naming is flexible - the parser reads USFM markers inside the file to determine book identity.

### USFM File Format

Standard USFM markers are supported:

```usfm
\id GEN - Genesis
\h Genesis
\c 1
\v 1 In the beginning God created the heavens and the earth.
\v 2 The earth was formless and empty...
\c 2
\v 1 The heavens and the earth were completed...
```

Key markers:
- `\id` - Book identification
- `\h` - Header/book name
- `\c` - Chapter number
- `\v` - Verse number and text
- `\f ... \f*` - Footnotes (stored in a `footnotes` column of the verse row)

---

## Import Behavior

### Verification Status at Import

The `human_verified` flag controls whether imported verses are marked as already reviewed.

| Value | Meaning |
|-------|---------|
| `false` (default) | Verses require in-app verification before use |
| `true` | Verses are pre-approved and skip the verification workflow |

**When to use `human_verified: true`**: The translation has already been reviewed externally (e.g., by a translation committee) and does not need re-verification inside the NLM workflow.

**Re-import behavior**: Re-importing always overwrites `human_verified` to the caller-supplied value. This means:
- Re-importing with `human_verified: true` marks all verses verified, even if they were unverified before.
- Re-importing with `human_verified: false` (default) clears verification on any previously-verified verses.

This is intentional — it allows correcting a mis-classified import. Be aware that re-importing with the default `false` will reset any in-app verification work done since the last import.

**Mixed batches (two-folder import)**: To import some verses as pre-verified and others as unverified, perform two sequential POST requests pointing to different folders — one with `human_verified: true` and one with `human_verified: false`. The folders must contain *different* verses: if both contain the same verse, the second request overwrites the first.

### Upsert Logic

The import upserts on `(language_code, book_code, chapter, verse)`. Every imported field is rewritten and `created_at` is kept.

Re-importing does not duplicate verses.

### Language Document Creation

If the language doesn't exist, the import automatically creates a language document.

If the language exists, the import updates the translation stats.

---

## Error Handling

### Common Errors

| Error | Cause | Solution |
|-------|-------|----------|
| "Directory not found" (HTTP 400) | Invalid path | Check the path exists |

An import can return HTTP 200 with `success: false` (for example, no USFM files in the directory), or `success: true` although some files failed. The response has no `errors` array, so check the counts and the backend log.

### Partial Import Handling

Each file is imported in its own transaction, so verses from files that succeeded are kept. Re-run the import to complete it.

---

## Best Practices

1. **Use absolute paths** for directory arguments
2. **Check response statistics** to confirm expected verse counts
3. **Back up before re-importing** - it replaces verse text and resets verification to the `human_verified` value you send
