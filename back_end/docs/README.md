# NLM Backend - FastAPI Bible Translation Platform

## Overview

The NLM (New Language Model) Backend is a FastAPI-based REST API that powers a Bible translation management platform. It provides services for managing multilingual Bible translations, dictionaries, and grammar systems with support for both human-curated and AI-generated content.

**Status**: Active development

## Key Features

- **Localhost-Only Binding**: Server binds to 127.0.0.1 for security (no external network exposure)
- **Comprehensive Bible Structure**: Full 66-book Bible framework with accurate chapter/verse counts

**Note**: API authentication is disabled — see [api.md](./api.md#authentication).

## Setup

See the [repo root README](../../README.md) for full setup instructions (`uv sync`).

## Running the Server

Activate the repo-root `.venv` first (or prefix each command with `uv run`), then:

```bash
cd back_end

# Standard startup
uv run python main.py

# With hot reload (development)
uv run python -m uvicorn main:app --host 127.0.0.1 --port 8221 --reload
```

The server binds to `localhost:8221` only (not exposed to external networks).

## Running Tests

```bash
cd back_end
# activate venv first

pytest        # all tests
pytest -v     # verbose
pytest tests/unit/db_connector/test_sqlite_connection.py  # specific file
```

## Core Concepts

English is the base language (`is_base_language: true`). Its verses use `english_text`; all other languages use `translated_text`.

### Authentication

API authentication is disabled — see [api.md](./api.md#authentication) for the full rationale.

## API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/api/new-language` | Create a new language |
| GET | `/api/languages` | List all languages |
| GET | `/api/bible-books/{language}` | Get Bible structure for language |
| GET | `/api/check-connection` | Health check |

See [api.md](./api.md) for detailed API documentation.

## Related Documentation

- [Architecture Guide](./architecture.md) - System design and patterns
- [API Reference](./api.md) - Complete endpoint documentation
- [Chat & AI System](./chat-system.md) - LLM integration, tool loop, SSE protocol, batch translation
- [Database Schema](./database.md) - Where the schema is defined
- [Configuration Guide](./configuration.md) - Environment setup
- [Bible Import](./import.md) - USFM import
- [OpenRouter Integration](./openrouter_docs.md) - OpenRouter-specific API details (thinking, caching, provider routing)

## Technology Stack

- **FastAPI** - Async web framework
- **Uvicorn** - ASGI server
- **SQLite** - Database (Python's `sqlite3`)
- **Pydantic** - Data validation and settings
- **pytest** - Testing framework
