# Configuration Guide

## Overview

`~/.nlm/chat_config.json` (auto-created on first use) holds the LLM provider settings and API key. It is the only file holding a secret, and it lives outside the repository.

The database is `~/.nlm/data/nlm.sqlite3` (`%USERPROFILE%\.nlm\data\` on Windows).

---

## Server Configuration

`FAST_API_PORT` is the only server-level configuration variable. It is read directly from the OS environment by `main.py` with no `.env` file loading. It only works for a standalone backend, since the front end hardcodes port 8221.

Set it in your shell before starting the server if you need a non-default port:

```bash
FAST_API_PORT=9000 python main.py
```

---

## Chat Configuration (`~/.nlm/chat_config.json`)

The chat/translation system stores LLM provider settings in a JSON file outside the codebase. This file is auto-created with defaults on first chat attempt.

**Location**: `~/.nlm/chat_config.json` (permissions: `0o600`)

| Key | Default | Description |
|-----|---------|-------------|
| `llm_provider` | `"openrouter"` | `"openrouter"` or `"local"` |
| `openrouter_api_key` | `""` | OpenRouter API key (required for `openrouter` provider) |
| `openrouter_model` | `"anthropic/claude-sonnet-4.6"` | Model ID passed to OpenRouter |
| `local_base_url` | `"http://127.0.0.1:8080"` | Local LLM server URL |
| `local_model` | `"default"` | Model name for local server |
| `local_context_window` | `128000` | Context window size for local LLM |
| `thinking_enabled` | `true` | Enable extended thinking for supported models |
| `dev_features` | `{}` | Developer feature flags (see below) |

**`dev_features` flags:**

| Flag | Default | Description |
|------|---------|-------------|
| `book_of_enoch` | `false` | Enables 1 Enoch as book 67 in the canon. Intended for the rare scenario where a developer knows a low-resource language but it already has both Old and New Testament translations, which could be in the model's training data already. The book of Enoch has a chapter/verse structure and is less likely to be translated into any low resource language |

You can configure this in the app under **Chat Settings** (the gear icon in the chat drawer) or by editing the file directly.

See [chat-system.md](./chat-system.md) for full details on the AI/chat architecture.
