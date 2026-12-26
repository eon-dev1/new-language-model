# Architecture Guide

## System Overview

The NLM Backend follows a layered architecture designed for async operations and extensibility for LLM integration.

```
+------------------------------------------------------------------+
|                        CLIENT LAYER                               |
|  (Electron Frontend / External HTTP Clients)                      |
+------------------------------------------------------------------+
                              |
                              | HTTP/REST (no auth required)
                              v
+------------------------------------------------------------------+
|                     FASTAPI APPLICATION                           |
|  main.py                                                          |
|  +------------------------------------------------------------+  |
|  |  TrustedHostMiddleware (127.0.0.1 / localhost only)        |  |
|  +------------------------------------------------------------+  |
|  |  Request ID Middleware (request_id_middleware)              |  |
|  +------------------------------------------------------------+  |
|  |  Routes: see routes/                                       |  |
|  +------------------------------------------------------------+  |
+------------------------------------------------------------------+
                              |
                              v
+------------------------------------------------------------------+
|                    DATABASE LAYER                                 |
|  db_connector/  (all access goes through run_db)                 |
+------------------------------------------------------------------+
                              |
                              v
+------------------------------------------------------------------+
|                    SQLITE                                        |
+------------------------------------------------------------------+
```

## Module Responsibilities

### main.py - Application Entry Point

**Responsibilities**:
- Initialize FastAPI application with metadata
- Register route handlers (see `routes/`) with `/api` prefix
- Attach two middleware layers for security and log tracing
- Start Uvicorn server on localhost:8221

**Note**: API authentication is disabled — see [api.md](./api.md#authentication).

**Key Components**:
```python
# Route registration — no auth dependency
app.include_router(new_language_router, prefix="/api")

# Middleware (LIFO execution order — TrustedHost runs outermost/first):
# 1. TrustedHostMiddleware: blocks requests not from 127.0.0.1 or localhost
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
# 2. request_id_middleware: attaches a short UUID to each request for log correlation
@app.middleware("http")
async def request_id_middleware(request: Request, call_next): ...
```

### db_connector/ - Database Layer

All access to the app database goes through `run_db`, which uses one connection and one transaction per call. A read-then-write belongs in a single `write=True` call. See the `run_db` docstring in `db_connector/sqlite_connection.py`.

### routes/ - API Endpoint Handlers

#### new_language.py - Language Creation

**Responsibilities**:
- Validate language name input
- Create language metadata document
- Generate 66 Bible book structure documents (one per book)
- Initialize dictionary and grammar frameworks (one each)

**Data Flow for New Language Creation** (e.g. `language="Kope"`):
1. Validate input (alphanumeric) → normalize to `language_code = "kope"`
2. Create language metadata document
3. Create 66 Bible book documents (one per book)
4. Create dictionary framework (x1)
5. Create grammar system (x1)
6. Return success response with counts

### utils/ - Utility Modules

#### bible_generator/chapter_verse_numbers.py

**Purpose**: Provides static data for all 66 Bible books with accurate chapter and verse counts based on ESV (English Standard Version).

**Data Structure**:
```python
BIBLE_CHAPTER_VERSES = {
    "Genesis": [(1, 31), (2, 25), ...],  # (chapter, verse_count) tuples
    "Exodus": [...],
    # ... all 66 books
}
```

## Security Architecture

### Authentication Status

API authentication is disabled — see [api.md](./api.md#authentication) for the full rationale.

### Security Measures

1. **Localhost Binding**: The only access control; the server binds to 127.0.0.1
2. **File Permissions**: The database file is owner-only on POSIX
3. **Input Validation**: Language names validated against regex pattern

## Error Handling Strategy

### HTTP Error Responses

| Status Code | Usage |
|------------|-------|
| 400 | Invalid input (e.g., bad language name) |
| 500 | Internal server error (database failures, etc.) |
