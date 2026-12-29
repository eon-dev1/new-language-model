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

---

### Partial Import Handling

Each file is imported in its own transaction, so verses from files that succeeded are kept. Re-run the import to complete it.

---

## Best Practices

**Use absolute paths** for directory arguments
**Back up before re-importing** - it replaces verse text and resets verification to the `human_verified` value you send
