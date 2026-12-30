# NLM Backend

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

## Related Documentation

- [API Reference](./api.md) - Complete endpoint documentation
- [Chat & AI System](./chat-system.md) - LLM integration, tool loop, SSE protocol, batch translation
- [Database Schema](./database.md) - Where the schema is defined
- [Configuration Guide](./configuration.md) - Environment setup
- [Bible Import](./import.md) - USFM import
- [OpenRouter Integration](./openrouter_docs.md) - OpenRouter-specific API details (thinking, caching, provider routing)


