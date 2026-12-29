# Chat & AI Translation System

## LLM Provider (`utils/llm_provider.py`)

`get_provider()` returns the right provider class based on `llm_provider` in `~/.nlm/chat_config.json`.

**Configuration** is loaded from `~/.nlm/chat_config.json` via `shared/chat_config.py`.

The config file is auto-created with defaults on first access. Permissions: directory `0o700`, file `0o600` (owner-only). The `get_public_config()` function masks the API key for frontend display.

## Tool Loop (`shared/llm_tool_loop.py`)

`run_tool_loop()` is an async generator that drives the LLM conversation:

1. Stream LLM response, yielding text/thinking events to the client
2. If LLM requests tool calls, execute them
3. Feed results back to LLM and repeat
4. Stop when LLM produces a final text response (no tool calls)

### Three-Layer Context Budget

| Layer | Threshold | Purpose |
|-------|-----------|---------|
| **Token budget** | 80% of context window | Primary — prevents context overflow |
| **Character budget** | 500K cumulative tool result chars | Secondary — catches large results |
| **Call count** | 50 tool calls | Backstop — prevents infinite loops |

When any budget is exceeded, the loop emits a notification and stops.

### Write-Tool Approvals

Tools are classified as **read** or **write** in the tool registry. Read tools execute automatically.

Per-tool-result truncation: each result is capped at 25K characters with boundary-aware JSON cutting.

## Tool Registry (`shared/tool_registry.py`)

Tools are sourced from MCP server implementations (see `_TOOL_DEFINITIONS` in `shared/tool_registry.py`). Each tool has metadata flags:

| Flag | Purpose |
|------|---------|
| `readonly: true` | Executes without approval (default) |
| `readonly: false` | Requires user approval before execution |
| `translation_only: true` | Excluded by default; only included when caller passes `translation_only=True` |

## SSE Event Protocol

All streaming endpoints use Server-Sent Events. Each event is a JSON object on a `data:` line.

| Event Type | Source | Payload Fields | Description |
|---|---|---|---|
| `text` | llm_tool_loop | `content: string` | Text content chunk |
| `thinking_delta` | llm_provider | `content: string` | Incremental thinking text |
| `thinking_block` | llm_provider | `thinking: string, signature: string` | Complete thinking block (internal, not forwarded to frontend) |
| `tool_call` | llm_tool_loop | `name: string` | Tool execution starting (from `tool_use_start`) |
| `tool_use_start` | llm_provider | `id: string, name: string` | Raw tool use block started |
| `tool_input_delta` | llm_provider | `content: string` | Partial JSON input for tool |
| `tool_use` | llm_provider | `id: string, name: string, input: object` | Complete tool call (used internally) |
| `tool_result` | llm_tool_loop | `name: string, preview: string` | Tool result preview (first 500 chars) |
| `tool_approval` | llm_tool_loop | `call_id: string, tool_name: string, input: object` | Write tool awaiting user approval |
| `context_usage` | llm_tool_loop | `input_tokens: int, max_tokens: int` | Token usage after LLM response |
| `batch_system_prompt` | translate.py | `system: string, system_prompt_sig: string` | Batch system prompt + HMAC signature |
| `done` | llm_tool_loop | (empty) | Stream complete |
| `error` | llm_provider | `content: string` | Error occurred |
| `usage` | llm_provider | `input_tokens: int, output_tokens: int` | Final token usage stats |

## Batch Translation State Machine

Multi-verse translation uses a start/resume protocol:

```
1. Frontend: POST /translate-batch-stream
   Body: {verses: [...], language_name, book_name}

2. Backend emits: batch_system_prompt (with HMAC signature)
   Backend starts LLM tool loop

3. LLM gathers context (read tools execute automatically)
   LLM calls propose_verse_translation (write tool)

4. Backend emits: tool_approval {call_id, tool_name, input, messages_snapshot}
   Backend emits: done (stream pauses)

5. Frontend displays proposed translation for review
   User approves or rejects (with optional feedback)

6. Frontend: POST /translate-batch-resume
   Body: {messages (snapshot), system_prompt, system_prompt_sig,
          call_id, verse_number, decision, feedback?}

7. Backend verifies HMAC signature
   Backend injects decision + feedback into messages
   Backend resumes tool loop
   Repeat from step 3 for next verse
```

### HMAC Signing

The batch system prompt is signed with a per-process ephemeral key (`os.urandom(32)`). This prevents a client from modifying the system prompt between resume calls.

**Important**: The HMAC key is generated at process startup. If the FastAPI process restarts, all in-flight batch sessions become invalid (signature verification fails). This is by design — batch sessions should not survive process restarts.

### Message Snapshots

The `_messages_snapshot_gen()` wrapper intercepts `tool_approval` events from `run_tool_loop` and injects the full `messages` list as `messages_snapshot`. This allows the frontend to echo back the complete conversation state on resume without the backend persisting it (batch translation is stateless on the backend).

## Skills

Skill files live in `back_end/prompts/skills/`

