# API Reference

## Base URL

```
http://localhost:8221/api
```

The server binds to localhost only and is not accessible from external networks.

## Authentication

There is no API authentication; the server binds to localhost only.

### Example with curl

```bash
curl -X GET "http://localhost:8221/api/languages"
```

### Example with Python requests

```python
import requests

response = requests.get("http://localhost:8221/api/languages")
```

---

## Endpoints

### POST /api/new-language

Create a new language dataset for Bible translation work.

#### Request

**Parameters**:

| Name | Type | Required | Description |
|------|------|----------|-------------|
| language | string | Yes | Language name (e.g., "Kope", "Swahili") |

**Validation Rules**:
- Alphanumeric characters only
- Spaces, hyphens, and underscores allowed
- Pattern: `^[a-zA-Z0-9_ -]+$`

#### Request Examples

Query parameter:
```bash
curl -X POST "http://localhost:8221/api/new-language?language=Kope"
```

#### Error Responses

An invalid language name returns 400; other failures return 500.

#### Behavior Notes

- **Idempotent for metadata**: If language already exists, updates `updated_at` and `status`
- **Non-duplicating**: Skips existing Bible books, dictionaries, and grammar systems

---

### GET /api/languages

Retrieve a list of all languages in the system with live verification progress.

#### Request

```bash
curl -X GET "http://localhost:8221/api/languages"
```

---

### GET /api/bible-books/{language}

Retrieve Bible book structure for a specific language.

#### Request

```bash
curl -X GET "http://localhost:8221/api/bible-books/kope"
```

---

### GET /api/check-connection

Health check endpoint to verify database connectivity.

#### Request

```bash
curl -X GET "http://localhost:8221/api/check-connection"
```

A failed check returns HTTP 500.

---

### Bible Reader Endpoints

#### GET /api/verses/{language}/{book_code}/{chapter}

Get all verses for a chapter.

#### PUT /api/verses/{language}/{book_code}/{chapter}/{verse}

Update verse translated text. Triggers async word index rebuild for the language.

#### PATCH /api/verses/{language}/{book_code}/{chapter}/{verse}/verify

Toggle human verification status on a verse.

#### GET /api/verses/{language}/search

Search verse text. Query params: `q` (required, 2-200 chars), `limit` (default 50).

---

### Dictionary Endpoints

#### GET /api/dictionary/{language}/entries

All dictionary entries for the language, sorted by word. No pagination or search.

#### POST /api/dictionary/{language}/entries

Create or update a dictionary entry. If the word already exists, returns 409 instead of overwriting it, unless `original_word` names that same word.

#### PATCH /api/dictionary/{language}/entries/{word}/verify

Toggle human verification on a dictionary entry.

---

### Grammar Endpoints

#### GET /api/grammar/{language}/categories

List all 5 grammar categories with content status.

#### POST /api/grammar/{language}/categories/{category_name}

Update grammar category content.

#### PATCH /api/grammar/{language}/categories/{category_name}/verify

Toggle human verification on a grammar category.

---

### Chat Endpoints

See [chat-system.md](./chat-system.md) for the full SSE event protocol and architecture.

#### POST /api/chat/stream

Stream a chat response with tool-use support via SSE.

`chat_mode` options: `null`, `"think"`, `"think_harder"`, `"maximum_thinking"`, `"deep_research"`.

**Response**: SSE stream (see [chat-system.md](./chat-system.md) for event types).

#### POST /api/chat/tool-result

Resume a paused chat stream after user approves/rejects a write tool.

**Response**: SSE stream continuing the conversation.

#### GET /api/chat/config

Get current LLM configuration (API key masked).

#### POST /api/chat/config

Update LLM configuration.

#### POST /api/chat/test-connection

Test connection to the configured LLM provider.

#### GET /api/chat/conversations

List all conversations, newest first (max 100).

#### POST /api/chat/conversations

Create a new conversation.

#### GET /api/chat/conversations/{conversation_id}

Get conversation with full message history.

#### DELETE /api/chat/conversations/{conversation_id}

Delete a conversation.

#### PATCH /api/chat/conversations/{conversation_id}/title

Update conversation title.

#### GET /api/chat/skills

List discoverable skills (those with `skill.json` metadata).

---

### Translation Endpoints

See [chat-system.md](./chat-system.md) for the batch translation state machine and HMAC signing.

#### POST /api/verses/{language}/{book_code}/{chapter}/{verse}/translate-stream

Single verse translation via SSE. Uses the shared tool loop with translation-focused tools.

**Response**: SSE stream.

#### POST /api/verses/{language}/{book_code}/{chapter}/translate-batch-stream

Start a multi-verse batch translation session.

**Response**: SSE stream. First event is `batch_system_prompt` with HMAC signature.

#### POST /api/verses/{language}/{book_code}/{chapter}/translate-batch-resume

Resume a batch session after approving/rejecting a verse proposal.

**Response**: SSE stream continuing the batch.

---

### Import Endpoints

#### POST /api/import-bible

Import USFM Bible files. See [import.md](./import.md) for details.

---

### Export Endpoint

#### POST /api/export-usfm

Export a language's translations to USFM files.

---

### Database Backup

#### POST /api/backup-database

Write a backup to `<output_dir>/nlm_backup_<stamp>/nlm.sqlite3` using SQLite's online backup API, which is safe while the app runs. To restore, follow the module docstring in `routes/db_backup.py`.

---

### Word Index

#### POST /api/word-index/rebuild

Rebuild the word frequency index for a language.

---

### Memories (Language Notes)

#### GET /api/memories/{language}/notes

List all notes for a language, sorted by recency.

#### POST /api/memories/{language}/notes

Create a note.

#### PUT /api/memories/{language}/notes/{note_id}

Update a note.

#### DELETE /api/memories/{language}/notes/{note_id}

Delete a note.

---

### Correction Log

#### POST /api/correction-log/{language}

Log a correction (status 201).

#### GET /api/correction-log/{language}

List correction log entries. Query params: `content_type?`, `page` (default 1), `page_size` (default 20).

#### PUT /api/correction-log/{language}/{log_id}

Update the `what_was_wrong` field.

---

### Other Endpoints

#### POST /api/ensure-base-language

Ensure the English base language and Bible structure exists.

---

## Error Codes Reference

| Code | Status | Description |
|------|--------|-------------|
| 400 | Bad Request | Invalid input data or parameters |
| 404 | Not Found | Resource does not exist |
| 409 | Conflict | Dictionary word already exists |
| 500 | Internal Server Error | Database or server error |

## Common Error Response Format

```json
{
  "detail": "Error message describing what went wrong"
}
```

## Rate Limiting

Currently, no rate limiting is implemented. The server relies on localhost-only binding for access control.

## CORS

CORS is not configured by default since the API is designed for localhost access. If cross-origin access is needed, configure FastAPI middleware:

```python
from fastapi.middleware.cors import CORSMiddleware

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_methods=["*"],
    allow_headers=["*"],
)
```

## Interactive Documentation

Swagger UI and ReDoc are disabled (`docs_url=None, redoc_url=None, openapi_url=None` in `main.py`). Use this document or direct `curl`/`httpie` calls to explore the API.