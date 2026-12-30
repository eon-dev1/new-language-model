"""
Chat streaming endpoint.

POST /chat/stream - SSE streaming chat with LLM, tool-use loop, context assembly.

Accepts an optional conversation_id. When provided, the user message and
final assistant response are persisted to the chat_conversations table.
"""

import json
import logging
import pathlib as _pathlib
import sqlite3
from typing import Any, Literal

from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from db_connector.sqlite_connection import run_db
from shared.llm_tool_loop import (
    _append_message,
    get_context_window,
    run_tool_loop,
)
from shared.system_prompt import SYSTEM_PROMPT
from shared.tool_registry import get_tools
from utils.chat_context import assemble_context
from utils.llm_provider import ProviderConfigError, get_provider

logger = logging.getLogger(__name__)
router = APIRouter()

_PROMPTS_DIR = _pathlib.Path(__file__).parent.parent / "prompts"
_TRIOLOGUE_SKILL_PATH = _PROMPTS_DIR / "skills" / "translation-triologue" / "SKILL.md"


def _load_skill(path: _pathlib.Path) -> str | None:
    try:
        content = path.read_text(encoding="utf-8").strip()
        logger.info(f"[chat] Loaded skill: {path.parent.name} ({len(content)} chars)")
        return content
    except FileNotFoundError:
        logger.warning(f"[chat] Skill file not found: {path}")
        return None


_TRIOLOGUE_SKILL = _load_skill(_TRIOLOGUE_SKILL_PATH)


class ChatContext(BaseModel):
    language_code: str | None = None
    book_code: str | None = None
    chapter: int | None = None
    view: str | None = None


class ChatMessage(BaseModel):
    role: str
    content: Any  # str or list of content blocks


class ChatRequest(BaseModel):
    messages: list[ChatMessage]
    context: ChatContext | None = None
    conversation_id: str | None = None
    thinking_enabled: bool = False
    chat_mode: Literal["think", "think_harder", "maximum_thinking", "deep_research"] | None = None


@router.post("/chat/stream")
async def chat_stream(request: ChatRequest):
    """Stream a chat response with tool-use support via SSE."""

    async def generate():
        try:
            # Assemble data context from SQLite
            ctx = request.context or ChatContext()
            data_context = await assemble_context(
                language_code=ctx.language_code,
                book_code=ctx.book_code,
                chapter=ctx.chapter,
                view=ctx.view,
            )

            # Build system prompt: static instructions + data context
            system = SYSTEM_PROMPT
            if data_context:
                system += f"\n\n---\n\nThe user is currently viewing the following data:\n\n{data_context}"

            logger.debug(
                f"[chat] request: chat_mode={request.chat_mode!r}, thinking_enabled={request.thinking_enabled}"
            )

            provider = get_provider()
            tools = get_tools(readonly=False, translation_only=True)
            context_window = get_context_window()

            # Convert messages to plain dicts
            messages = [{"role": m.role, "content": m.content} for m in request.messages]

            # Skill injection for think_harder mode — appended to last user message
            if request.chat_mode == "think_harder" and _TRIOLOGUE_SKILL and messages:
                last_user_idx = next(
                    (i for i in reversed(range(len(messages))) if messages[i]["role"] == "user"),
                    None,
                )
                if last_user_idx is not None:
                    content = messages[last_user_idx]["content"]
                    skill_suffix = f"\n\n---\n\nUse the following skill to guide your response:\n\n{_TRIOLOGUE_SKILL}"
                    if isinstance(content, str):
                        messages[last_user_idx]["content"] = content + skill_suffix
                    elif isinstance(content, list):
                        messages[last_user_idx]["content"] = [
                            *content,
                            {"type": "text", "text": skill_suffix},
                        ]
                    logger.info(
                        f"[chat] Injected triologue skill into user turn "
                        f"(last_user_idx={last_user_idx}, {len(_TRIOLOGUE_SKILL)} chars)"
                    )
                else:
                    logger.warning(
                        "[chat] think_harder: no user message found to inject skill into"
                    )
            elif request.chat_mode == "think_harder" and not _TRIOLOGUE_SKILL:
                logger.warning(
                    "[chat] think_harder mode requested but triologue skill is not loaded — no injection"
                )

            # Persist user message to conversation if conversation_id provided
            if request.conversation_id and request.messages:
                last_msg = request.messages[-1]
                if last_msg.role == "user" and isinstance(last_msg.content, str):
                    await _append_message(request.conversation_id, "user", last_msg.content)

            async for line in run_tool_loop(
                provider,
                messages,
                system,
                tools,
                conversation_id=request.conversation_id,
                context_window=context_window,
                thinking_enabled=request.thinking_enabled,
            ):
                yield line

        except ProviderConfigError as e:
            yield f"data: {json.dumps({'type': 'error', 'content': str(e)})}\n\n"
            yield f"data: {json.dumps({'type': 'done'})}\n\n"
        except Exception:
            logger.exception("Chat stream error")
            yield f"data: {json.dumps({'type': 'error', 'content': 'Server error'})}\n\n"
            yield f"data: {json.dumps({'type': 'done'})}\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


class ToolResultRequest(BaseModel):
    conversation_id: str
    call_id: str
    decision: str  # "approve" or "reject"
    modified_input: dict | None = None


def _claim_pending_tool_call(
    conn: sqlite3.Connection, conversation_id: str, call_id: str
) -> dict | str:
    """
    Read a conversation's pending tool call and clear it, in the caller's transaction.

    Returns ``"none"`` when the conversation has no pending call (or does not exist),
    ``"mismatch"`` (leaving the call in place) when ``call_id`` is not the pending
    call's id, and otherwise the pending call, which is no longer stored.
    """
    row = conn.execute(
        "SELECT pending_tool_call FROM chat_conversations WHERE id = ?", (conversation_id,)
    ).fetchone()
    if row is None or row[0] is None:
        return "none"
    pending = json.loads(row[0])
    if pending["call_id"] != call_id:
        return "mismatch"
    conn.execute(
        "UPDATE chat_conversations SET pending_tool_call = NULL WHERE id = ?", (conversation_id,)
    )
    return pending


@router.post("/chat/tool-result")
async def chat_tool_result(request: ToolResultRequest):
    """Resume a paused chat stream after user approves/rejects a write tool.

    Returns SSE StreamingResponse continuing the LLM conversation.
    """

    async def generate():
        try:
            # Claim the pending call before anything runs, so a second approval of the
            # same call (a double click, a retry) finds nothing and cannot run the tool again.
            claim = await run_db(
                lambda conn: _claim_pending_tool_call(
                    conn, request.conversation_id, request.call_id
                ),
                write=True,
            )
            if claim == "none":
                yield f"data: {json.dumps({'type': 'error', 'content': 'No pending tool call found'})}\n\n"
                yield f"data: {json.dumps({'type': 'done'})}\n\n"
                return
            if claim == "mismatch":
                yield f"data: {json.dumps({'type': 'error', 'content': 'Tool call ID mismatch'})}\n\n"
                yield f"data: {json.dumps({'type': 'done'})}\n\n"
                return

            pending = claim

            # Execute or reject the tool
            from shared.tool_registry import call_tool

            tool_name = pending["tool_name"]
            if request.decision == "approve":
                tool_input = request.modified_input or pending["input"]
                # `modified_input` means the user edited the entry in the approval card
                # before submitting; knowing which of the two payloads actually ran is
                # essential when the saved result doesn't match what was on screen.
                logger.info(
                    f"Tool approved: {tool_name} "
                    f"source={'modified_input' if request.modified_input else 'original_input'} "
                    f"arg_keys={sorted(tool_input.keys()) if isinstance(tool_input, dict) else type(tool_input).__name__}"
                )
                try:
                    result = await call_tool(tool_name, tool_input)
                    tool_content = json.dumps(result, default=str)
                    logger.info(f"Tool result ({tool_name}): {tool_content[:500]}")
                except Exception as e:
                    logger.exception(f"Tool execution error ({tool_name})")
                    tool_content = json.dumps(
                        {"error": f"Tool '{tool_name}' failed ({type(e).__name__})"}
                    )
            else:
                logger.info(f"Tool rejected by user: {tool_name}")
                tool_content = json.dumps({"error": "User rejected this action"})

            # Rebuild messages from snapshot, replacing the placeholder result
            messages = pending["messages_snapshot"]

            if messages and messages[-1].get("role") == "user":
                last_content = messages[-1]["content"]
                if isinstance(last_content, list):
                    for item in last_content:
                        if isinstance(item, dict) and item.get("tool_use_id") == request.call_id:
                            item["content"] = tool_content
                            break

            # Resume via shared tool loop
            provider = get_provider()
            tools = get_tools(readonly=False, translation_only=True)
            context_window = get_context_window()

            # Use assembled system prompt if stored, otherwise bare SYSTEM_PROMPT
            system = pending.get("system_prompt", SYSTEM_PROMPT)
            thinking_enabled = pending.get("thinking_enabled", False)

            async for line in run_tool_loop(
                provider,
                messages,
                system,
                tools,
                conversation_id=request.conversation_id,
                context_window=context_window,
                thinking_enabled=thinking_enabled,
            ):
                yield line

        except Exception:
            logger.exception("Chat tool-result stream error")
            yield f"data: {json.dumps({'type': 'error', 'content': 'Server error'})}\n\n"
            yield f"data: {json.dumps({'type': 'done'})}\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
