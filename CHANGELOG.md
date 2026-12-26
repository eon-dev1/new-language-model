# Changelog

All notable changes to this project will be documented in this file.

---

## Unreleased

### Changed

- **Storage moved from MongoDB to SQLite** — data is in `~/.nlm/data/nlm.sqlite3`. Setup no longer downloads MongoDB or creates a database credential, and backups are a SQLite file. **Existing data is not migrated:** the app starts empty, and the old data stays on disk untouched.
- **Python tooling moved to uv** — one project at the repo root (`pyproject.toml`, committed `uv.lock`, `.python-version` = 3.14.10) replaces `back_end/requirements.txt` and `back_end/nlm_backend_venv/`. The environment is now `<repo>/.venv` (the devcontainer uses `/home/node/.venv` via `UV_PROJECT_ENVIRONMENT`). `npm run setup` runs `uv sync` every time; uv is a new prerequisite, pinned by `required-version`. `exclude-newer = "7 days"` blocks packages published in the last week. The MCP server is launched with `uv run`, and `ci/generate_third_party_licenses.py` reads `UV_PROJECT_ENVIRONMENT` instead of `NLM_BACKEND_VENV`. If `back_end/nlm_backend_venv/` still exists, delete it.

---

## 2026-08-05 to 2026-08-26

### Added

- **Phrase-index search** (`back_end/utils/phrase_index/`) — streaming 4-gram phrase index with a debounced rebuild scheduler, cross-lingual and intra-target lookup modes, exposed as the `get_phrase_context` MCP tool and wired into the bible import/load routes; 34 unit tests covering determinism, idempotency, and edge-case guards
- **Note titles** — `NoteItem.title` added end-to-end: schema (`schema_enforcer/schema_definition.py`), route validation with a strip-then-reject-empty validator, MCP `search_language_notes` now matches title and text, and an idempotent, dry-run-by-default migration (`add_note_titles.py`) that self-verifies and exits non-zero on any title-less survivor
- **Dictionary entry delete + manual entry + conflict handling** — pipeline-based delete route (case- and whitespace-insensitive word matching, `entry_count` kept consistent via `$size`), a 409 conflict response with an `existing_preview` when a manual save would collide with a different existing entry, matching MCP tool support, and full test coverage
- **`setup_auth.py`** (`back_end/db_connector/`, new, ~360 lines) — first-run MongoDB auth decision tree: detects auth state via an anonymous probe, spawns `mongod --auth` or attaches to an already-running instance, creates credentials then demotes via the localhost exception, resumes cleanly from an interrupted run, and writes the credentials file atomically (`mkstemp` + `fsync` + `chmod 0600` + `os.replace`)
- **`front_end/scripts/setup.js`** — new Stage 0–6 setup orchestrator composing `npm install`, venv creation, pip install, MongoDB binary download, and `setup_auth.py` into one first-run script; wired into `package.json`
- **Secret-scanning pre-commit hook** — `.githooks/pre-commit` → `ci/secrets_detector/secret-scan-staged.sh` (trufflehog-based, with a filename guard for `mongodb_credentials.env`); `setup.js` sets `core.hooksPath` and warns if trufflehog is missing
- **Supply-chain hygiene checker** (`ci/supply_chain_hygiene.py`) — stdlib-only, cross-platform, no new dependencies
- **GPG verification for Linux MongoDB downloads** (`download-mongo-binaries.js`) — full error classification, `VALIDSIG` field parsing, ephemeral keyring, and agent cleanup on exit
- **`reconcile_bible_books_shape` migration** — reconciles legacy `bible_books` document shape alongside USFM importer changes, with dedicated tests

### Changed

- **`mongod --auth` enforced by default** — flipped on in both `mongod-manager.ts` and `conftest.py`; the stale `--noauth` comment now points at where enforcement is verified
- **Exception handling sanitized across the backend** — every `except...as e` handler in chat, translate, backup, word-index, and connection code now routes through a new `api_error` helper / `ProviderConfigError`, so raw exception text (paths, credentials) can no longer leak into API responses; verified by a new AST-based scanner (`test_exception_sanitization_invariant.py`) that walks every handler and found 23 pre-fix violations, 0 after
- **Credential redaction centralized** (`back_end/shared/logging_setup.py`, new) — `redact()` strips URI userinfo from log messages and traceback text; wired into `main.py`, `mcp_server/server.py`, and `conftest.py`
- **DB connection validation strengthened** — `connect()` now validates with `list_collection_names()` on the target db instead of `admin.command('ping')`; `get_mongodb_connector()` builds and connects locally, only publishing to the global connector on success
- **Anthropic LLM provider removed** — default provider is now `"openrouter"`; `provider_type` narrowed to `["local", "openrouter"]`; local-LLM support added; a two-layer legacy migration coerces old `anthropic_*` config keys on disk and in memory
- **Schema enforcer hardened** — startup enforcement of 17 indexes including the previously-missing `phrase_lookup` (on `phrase_index`) and `book_lookup` (on `bible_books`); `validate_document` now recurses into embedded schema blocks (e.g. `bible_books.chapters`); `base_structure_bible` seeded at startup; a bare `except: pass` in sample validation now logs a warning instead of swallowing errors
- **Notes UI overhaul** (`front_end/src/components/NotesTab.tsx`) — front-end side of the note-titles feature plus general note-editing improvements
- **Dependency updates** — Electron bumped to `43`, `nanoid` updated, `npm audit fix` applied, unused `@fontsource/orbitron` removed

### Removed

- **HTML-import feature** — `back_end/utils/html_parser/` deleted (~650 lines) along with its routes, MCP tool references, and docs (`import.md`, `api.md`, `architecture.md`)
- **Dead/tautological tests** — a broad sweep removed tests that were guaranteed to pass by construction or duplicated sibling coverage, without touching production code

---

##  2026-05-07

### Added

- **OpenRouter LLM provider** — a third provider option alongside Anthropic and local, selectable from Chat Settings with its own API key field and model picker
- **OpenAI-compatible provider** (`back_end/utils/openai_provider.py`) — separate ~278-line provider class that handles OpenRouter's Qwen models via `/v1/chat/completions` with explicit `reasoning: {enabled: false}`; routed by `model_registry.get_api_format()`
- **Qwen models in the OpenRouter picker** — `qwen/qwen3.5-397b-a17b` and `qwen/qwen3.5-35b-a3b` (262K context, no thinking, OpenAI wire format)
- **Centralized model registry** (`back_end/shared/model_registry.py`) — single source of truth for context windows, thinking support, display labels, and wire format per model; Anthropic Sonnet/Opus 4.6 entries set to a 1,000,000-token context window
- **Global server-enforced `thinking_enabled` flag** — authoritative toggle in Chat Settings that cannot be bypassed from the frontend or API
- **System-prompt skill composition** — new `load_skill()` and `compose_prompt()` overlay skill definitions onto the base system prompt deterministically
- **`verse-translation` skill** (`back_end/prompts/skills/verse-translation/SKILL.md`) — content loaded by the batch translation route's composed system prompt
- **`TrustedHostMiddleware`** — restricts allowed hosts to `127.0.0.1`/`localhost` for the desktop-bundled API
- **API docs surface disabled** — `/docs`, `/redoc`, `/openapi.json` turned off at the `FastAPI(...)` constructor
- **System prompt expanded** — new "Tool Usage — Building Context for Translation" section in `prompts/system-prompt.md` materially changes Scribe's tool-calling order
- **Memory tools wired into translation** — `search_language_notes` and `search_correction_log` now available during the translation tool loop
- **Translation rate-limit pacing** — `run_tool_loop()` accepts a `pace_seconds` parameter; translation endpoints pass `2.0` for a 2-second sleep between LLM iterations to stay under the 30K TPM tier
- **Tooltip font scales with theme** — `MuiTooltip` override added in `createDynamicTheme.ts`
- **OpenRouter integration documentation** (`back_end/docs/openrouter_docs.md`)
- **Broad new backend test coverage** — model registry, system prompt composition, thinking flag enforcement, and the OpenAI-compat provider
- **New frontend test coverage** — `download-mongo-binaries.test.js`, `ChatDrawerThinkingFlag.test.tsx`, and `ChatModes.test.tsx`

### Added (Windows compatibility)

- **Windows MongoDB binaries** — `download-mongo-binaries.js` now downloads pinned `mongodb-windows-x86_64-8.0.19.zip` and `mongodb-database-tools-windows-x86_64-100.14.0.zip` with their own SHA256 hashes
- **PowerShell `Expand-Archive` extraction path** with tmp directory cleanup in a `finally` block
- **`scripts/wait-file.js`** — replaces `wait-on`, working around Windows `ReadDirectoryChangesW` events that fire with `name === null`
- **`shell.openExternal` IPC bridge** with an https-only allowlist enforced in the main process
- **"AI Thinking" master toggle in Chat Settings** — global switch that hides the thinking-mode bar and forces thinking off at send time
- **"Support" menu item in TopBar** — opens the project support page via the new external-link IPC

### Changed

- **MongoDB credentials simplified to a single `~/.nlm/mongodb_credentials.env`** — *breaking for existing installs*; replaces the previous two-tier pointer-file model. `DATABASE_NAME` is now optional and defaults to `"nlm_translator"`, so installs that previously used a custom DB name (e.g., `nlm_db` from the old README) must carry that value forward or they will silently bind to a different database
- **Translation route refactored** — system prompt is now static (single-verse base or precomposed batch), with all dynamic context moved into the user message; HMAC signing over the batch system prompt is precomputed at import (now vestigial — signs a static server-known constant — but kept for client echo/verify backward compatibility)
- **`AnthropicProvider.is_local` replaced by `provider_type`** — `Literal["anthropic", "local", "openrouter"]`; thinking exclusion and routing now key off this discriminator
- **`THINKING_BETA_HEADER`** set to `"interleaved-thinking-2025-05-14"` for production API compatibility
- **Cross-platform `mongod` binary resolution** — picks `mongod.exe` on win32 and `mongod` elsewhere; `GLIBC_TUNABLES=glibc.pthread.rseq=0` now gated to Linux only
- **API base URL hardcoded to `http://127.0.0.1:8221/api`** — removes the `.env` / `VITE_API_BASE_URL` setup step
- **Python target lowered from 3.12+ to 3.10+** — broader contributor compatibility
- **pytest upgraded** from `8.x` to `9.x` (and `pytest-asyncio` from `0.23.x` to `1.x`)
- **Electron** bumped from `^39.2.4` to `^39.8.9`; **Vite** from `^7.0.4` to `^7.3.2`
- **SHA256 pinning enforced** — `installBinary()` asserts a 64-char hex hash is configured and verifies the downloaded archive against it before extraction (runs at `npm run prepare:mongo`)
- **Local LLM setup overhauled** — `local_llm/SETUP.md` rewritten into a full clone/build/run guide (~33 → ~107 lines, with Linux/Windows/macOS CUDA/Metal instructions); new `local_llm/local_llm_config.env.example`; `start-server.sh` rewritten to source and validate `NLM_LLAMA_CPP` and `NLM_MODEL_PATH`; default chat template changed to `ibm-granite-4-tiny.jinja`
- **Repo-root `pytest.ini`** — log level raised from `INFO` to `DEBUG`; `integration` marker registered
- **Documentation refresh** — `back_end/docs/*` and `front_end/docs/*` updated alongside the new `back_end/docs/openrouter_docs.md`
- **README rewritten** with Windows PowerShell setup instructions alongside Linux bash; explicitly states "Tested on Ubuntu 22.04 and Windows. macOS not yet supported"

### Removed

- **`back_end/db_connector/mongo_credentials_path.env.example`** — obsolete with the single-file credentials model
- **`back_end/pytest.ini`** — consolidated into the repo-root `pytest.ini`; pytest must now be invoked from the repo root
- **Obsolete credentials-path test class** in `test_imports_and_structure.py` — replaced by the new home-directory-based test suite
- **`wait-on` dependency** — replaced by in-tree `scripts/wait-file.js`
- **`scripts/download-mongod.js`** — superseded Linux-only downloader, now removed
- **Renderer-side "Show Console Log" menu item and its custom DevTools IPC handler** — replaced by Electron's built-in `toggleDevTools` role; `devtools-manager.ts` itself remains and still drives auto-open behavior from the saved startup preference
- **`repository` field from `front_end/package.json`**

### Fixed (Windows compatibility)

- **Explicit UTF-8 encoding on file I/O** across chat config, MCP tool result writes, and tests (the credentials reader uses `utf-8-sig` to tolerate a BOM) — prevents silent corruption from Windows' default `cp1252` codec on non-Latin Bible text
- **`mongodump` binary selection on Windows** (`mongodump.exe`) and skipped POSIX `os.chmod(0o400)` on win32
- **HTTPX test client base URL** changed to `http://localhost` so route tests pass through the new `TrustedHostMiddleware`

### Security

- **TrustedHost binding** — closes host-header spoofing on the desktop-bundled API port
- **API docs surface disabled** — `/docs`, `/redoc`, `/openapi.json` turned off, removing unintended endpoint enumeration
- **External link opener restricted to https://** — blocks `file://`, `javascript:`, etc. from the renderer
- **Windows MongoDB downloads SHA256-pinned** — supply-chain integrity for the new download path

---

## 2026-03-27

### Infrastructure

- **Removed Docker** in favor of a bundled MongoDB binary managed directly by the Electron main process — no external install or Docker setup required
- **Replaced MCP-based communication** with direct REST API calls between the frontend and FastAPI backend
- **Beginning local LLM support** — initial scaffolding and setup scripts for running a local LLM server as an alternative to the Anthropic API (not yet fully tested)

### Added

- **In-app chat system** — a persistent chat drawer with conversation history, context management, and per-project chat sessions
- **Tool approval UI** — users can review and approve or deny AI tool calls before they execute
- **Skills system** — prompt-based skills including a translation roundtable, translation triologue, and dictionary entry generation
- **LLM provider abstraction** — backend now supports multiple LLM providers (Anthropic API and local models) via a unified provider interface
- **Batch translation** — translate multiple verses in a single operation
- **Verse selection toolbar** — select and act on ranges of verses directly in the Bible reader
- **Word index** — tokenizer and index builder for word-level search and lookup, exposed as both an API route and MCP tool
- **Correction log** — track and review translation corrections over time
- **Notes tab** — per-project notes panel
- **Export Bible route** — export translated Bible content (note: not yet tested with cross-references, footnotes, etc.)
- **Load base language route** — dedicated endpoint for loading a base language dataset
- **MongoDB backup** — database backup route for exporting and preserving project data

### Changed

- **Grammar renamed to Memories** — the grammar tab and all related backend routes, MCP tools, and data structures have been renamed to "Memories" to better reflect intended usage
- **LLM config moved to `~/.nlm/chat_config.json`** — provider, API key, and model settings are now stored in the user's home directory outside the repository; no `.env` file needed for LLM configuration
- **Extended thinking** — supported on Anthropic Sonnet and Opus models; automatically disabled for local LLMs and Haiku
- **Write tool approval with inline editing** — when the AI proposes a write operation (e.g. dictionary or memories update), the stream pauses and the user can review, edit, and approve or reject before execution resumes

### Developer

- Added Enoch JSON → USFM conversion utility — a niche developer tool for POC testing on medium-resource languages that already have a New Testament translation or more; not relevant for most use cases
- **`npm run prepare:mongo` required on first setup** — downloads bundled MongoDB binaries; runs automatically via `predev` hook before `npm run dev`
- **New test suites** — added coverage for chat system, tool registry, word index, memories, correction log, and database backup (including credential leak verification)

---

## 2026-01-05

Initial public release.