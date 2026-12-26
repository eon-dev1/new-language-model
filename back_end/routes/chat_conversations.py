"""
Chat conversation persistence endpoints.

CRUD for the chat_conversations and messages tables in SQLite.
Conversations are global (not scoped to a language).
App context is sent per-message, not per-conversation.
"""

import json
import logging
import sqlite3
import uuid

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from db_connector.sqlite_connection import run_db
from routes.dependencies import api_error
from shared.storage_conventions import utc_now_iso

logger = logging.getLogger(__name__)
router = APIRouter()

# The most recent conversations the list returns.
LIST_LIMIT = 100


class ConversationCreate(BaseModel):
    title: str | None = None


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("/chat/conversations")
async def list_conversations():
    """List the most recent conversations, newest first."""
    try:

        def read(conn: sqlite3.Connection) -> list[tuple]:
            # `id DESC` makes the order total when two conversations share a timestamp.
            return conn.execute(
                "SELECT id, title, created_at, updated_at, message_count "
                "FROM chat_conversations ORDER BY updated_at DESC, id DESC LIMIT ?",
                (LIST_LIMIT,),
            ).fetchall()

        return [
            {
                "id": conversation_id,
                "title": title,
                "created_at": created_at,
                "updated_at": updated_at,
                "message_count": message_count,
            }
            for conversation_id, title, created_at, updated_at, message_count in await run_db(read)
        ]
    except Exception as e:
        raise api_error("list conversations", e) from e


@router.post("/chat/conversations")
async def create_conversation(body: ConversationCreate):
    """Create a new conversation. Returns the new conversation ID."""
    try:
        conversation_id = str(uuid.uuid4())
        now = utc_now_iso()
        title = body.title or "New conversation"

        def insert(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT INTO chat_conversations (id, title, message_count, created_at, updated_at) "
                "VALUES (?, ?, 0, ?, ?)",
                (conversation_id, title, now, now),
            )

        await run_db(insert, write=True)
        return {"id": conversation_id}
    except Exception as e:
        raise api_error("create conversation", e) from e


@router.get("/chat/conversations/{conversation_id}")
async def get_conversation(conversation_id: str):
    """Get a conversation with full message history."""
    try:

        def read(conn: sqlite3.Connection) -> tuple[tuple, list[tuple]] | None:
            conversation = conn.execute(
                "SELECT id, title, created_at, updated_at FROM chat_conversations WHERE id = ?",
                (conversation_id,),
            ).fetchone()
            if conversation is None:
                return None
            messages = conn.execute(
                "SELECT role, content, timestamp, tool_calls, thinking_content "
                "FROM messages WHERE conversation_id = ? ORDER BY seq",
                (conversation_id,),
            ).fetchall()
            return conversation, messages

        found = await run_db(read)
        if found is None:
            raise HTTPException(status_code=404, detail="Conversation not found")
        (stored_id, title, created_at, updated_at), rows = found

        messages = []
        for role, content, timestamp, tool_calls, thinking_content in rows:
            message = {"role": role, "content": content, "timestamp": timestamp}
            # The front end treats these keys as optional, so a NULL column is left out
            # instead of sent as null.
            if tool_calls is not None:
                message["tool_calls"] = json.loads(tool_calls)
            if thinking_content is not None:
                message["thinking_content"] = thinking_content
            messages.append(message)

        return {
            "id": stored_id,
            "title": title,
            "messages": messages,
            "created_at": created_at,
            "updated_at": updated_at,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise api_error("get conversation", e) from e


@router.delete("/chat/conversations/{conversation_id}")
async def delete_conversation(conversation_id: str):
    """Delete a conversation and, through the foreign key cascade, its messages."""
    try:

        def delete(conn: sqlite3.Connection) -> int:
            return conn.execute(
                "DELETE FROM chat_conversations WHERE id = ?", (conversation_id,)
            ).rowcount

        if await run_db(delete, write=True) == 0:
            raise HTTPException(status_code=404, detail="Conversation not found")
        return {"deleted": True}
    except HTTPException:
        raise
    except Exception as e:
        raise api_error("delete conversation", e) from e


@router.patch("/chat/conversations/{conversation_id}/title")
async def update_conversation_title(conversation_id: str, body: ConversationCreate):
    """Update conversation title."""
    try:
        title = body.title or "Untitled"
        now = utc_now_iso()

        def update(conn: sqlite3.Connection) -> int:
            return conn.execute(
                "UPDATE chat_conversations SET title = ?, updated_at = ? WHERE id = ?",
                (title, now, conversation_id),
            ).rowcount

        if await run_db(update, write=True) == 0:
            raise HTTPException(status_code=404, detail="Conversation not found")
        return {"updated": True}
    except HTTPException:
        raise
    except Exception as e:
        raise api_error("update conversation title", e) from e
