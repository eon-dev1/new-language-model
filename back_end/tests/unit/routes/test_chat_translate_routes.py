# tests/unit/routes/test_chat_translate_routes.py
"""
Black-box HTTP tests for the chat, conversation, health-check and translation routes.

Every test talks to the app through ``client`` and reads results back through the
API, so the tests do not depend on which database backs the routes. The streaming
routes get a scripted LLM provider and recording stand-ins for the tools they
dispatch, so no network call and no real tool runs. A streaming route that fails
inside its generator still answers 200 with an ``error`` event, so every streaming
test asserts the content events and not just the status.

Conversations created here carry a unique title prefix and are deleted through the
API when the test ends.
"""

import copy
import json
import sqlite3
import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio

from routes import chat as chat_routes
from routes import check_connection as check_connection_routes
from routes import translate as translate_routes
from shared import llm_tool_loop, tool_registry
from shared.llm_tool_loop import _append_message
from tests.helpers import seed_sqlite_conversations

TITLE_PREFIX = "test_conv_"
MISSING_ID = "0" * 24  # well-formed ObjectId that matches nothing
MALFORMED_ID = "not-an-object-id"

# === FIXTURES ===


@pytest_asyncio.fixture
async def client(sqlite_client):
    """The HTTP client under test."""
    return sqlite_client


@pytest.fixture(autouse=True)
def no_pacing_delay(monkeypatch):
    """The translate routes pace the loop with a 2 s sleep between iterations; skip it."""

    async def instant_sleep(_seconds):
        return None

    monkeypatch.setattr(llm_tool_loop, "asyncio", SimpleNamespace(sleep=instant_sleep))


class ScriptedProvider:
    """Plays back one list of provider events per ``stream_chat`` call and records the calls."""

    def __init__(self):
        self.replies: list[list[dict]] = []
        self.calls: list[dict] = []

    def queue(self, *replies: list[dict]) -> None:
        self.replies.extend(replies)

    async def stream_chat(self, messages, system, tools, thinking_enabled=False):
        self.calls.append(
            {
                "messages": copy.deepcopy(messages),
                "system": system,
                "thinking_enabled": thinking_enabled,
            }
        )
        for event in self.replies.pop(0):
            yield event


@pytest.fixture
def provider(monkeypatch):
    """A scripted provider installed in both streaming route modules."""
    scripted = ScriptedProvider()
    for module in (chat_routes, translate_routes):
        monkeypatch.setattr(module, "get_provider", lambda: scripted)
        # get_context_window() would read, and create when missing, ~/.nlm/chat_config.json.
        monkeypatch.setattr(module, "get_context_window", lambda: 200_000)
    return scripted


class RecordingTool:
    """Stands in for a tool function: records its keyword arguments, returns a fixed result."""

    def __init__(self, result=None, on_call=None):
        self.calls: list[dict] = []
        self.result = {"ok": True} if result is None else result
        self.on_call = on_call

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if self.on_call is not None:
            await self.on_call(kwargs)
        return self.result


@pytest.fixture
def install_tool(monkeypatch):
    """Replace a registered tool function with a RecordingTool for the test."""

    def install(name: str, **options) -> RecordingTool:
        tool = RecordingTool(**options)
        monkeypatch.setitem(tool_registry._TOOL_FUNCTIONS, name, tool)
        return tool

    return install


@pytest_asyncio.fixture
async def conversations(client):
    """Create conversations through the API; delete them when the test ends."""
    created: list[str] = []

    async def create(body: dict | None = None) -> str:
        if body is None:
            body = {"title": f"{TITLE_PREFIX}{uuid.uuid4().hex[:8]}"}
        response = await client.post("/api/chat/conversations", json=body)
        assert response.status_code == 200
        conversation_id = response.json()["id"]
        created.append(conversation_id)
        return conversation_id

    yield create

    for conversation_id in created:
        await client.delete(f"/api/chat/conversations/{conversation_id}")


# === HELPERS ===


def parse_events(body: str) -> list[dict]:
    """Parse an SSE body into its ``data:`` events."""
    return [
        json.loads(line[len("data: ") :]) for line in body.splitlines() if line.startswith("data: ")
    ]


async def stream(client, url: str, body: dict) -> list[dict]:
    response = await client.post(url, json=body)
    assert response.status_code == 200
    return parse_events(response.text)


def of_type(events: list[dict], event_type: str) -> list[dict]:
    return [event for event in events if event["type"] == event_type]


def text_of(events: list[dict]) -> str:
    return "".join(event["content"] for event in of_type(events, "text"))


async def list_entry(client, conversation_id: str) -> dict:
    listing = (await client.get("/api/chat/conversations")).json()
    return next(entry for entry in listing if entry["id"] == conversation_id)


async def get_messages(client, conversation_id: str) -> list[dict]:
    response = await client.get(f"/api/chat/conversations/{conversation_id}")
    assert response.status_code == 200
    return response.json()["messages"]


def chat_request(conversation_id: str, text: str = "hello") -> dict:
    return {
        "messages": [{"role": "user", "content": text}],
        "conversation_id": conversation_id,
    }


def tool_call_reply(call_id: str, name: str, tool_input: dict) -> list[dict]:
    """One provider reply that calls a tool (the loop emits ``tool_call`` for the start event)."""
    return [
        {"type": "tool_use_start", "name": name},
        {"type": "tool_use", "id": call_id, "name": name, "input": tool_input},
        {"type": "done"},
    ]


def text_reply(text: str) -> list[dict]:
    return [
        {"type": "text", "content": text},
        {"type": "usage", "input_tokens": 10},
        {"type": "done"},
    ]


WRITE_TOOL = "update_grammar_category"
WRITE_INPUT = {"language_code": "tok_pisin", "category": "syntax", "content": {"notes": "n"}}


async def pause_on_write_tool(client, provider, conversation_id: str, call_id: str = "call_1"):
    """Run a chat turn that stops at the approval gate; return its events."""
    provider.queue(tool_call_reply(call_id, WRITE_TOOL, WRITE_INPUT))
    events = await stream(client, "/api/chat/stream", chat_request(conversation_id))
    assert of_type(events, "tool_approval")[0]["call_id"] == call_id
    return events


def resume_request(conversation_id: str, call_id: str, decision: str, **extra) -> dict:
    return {
        "conversation_id": conversation_id,
        "call_id": call_id,
        "decision": decision,
        **extra,
    }


# === CONVERSATIONS ===


class TestConversations:
    async def test_create_is_listed_with_title_and_zero_messages(self, client, conversations):
        conversation_id = await conversations({"title": f"{TITLE_PREFIX}listed"})

        entry = await list_entry(client, conversation_id)

        assert entry["title"] == f"{TITLE_PREFIX}listed"
        assert entry["message_count"] == 0
        assert entry["created_at"]
        assert entry["updated_at"]

    async def test_default_title(self, client, conversations):
        conversation_id = await conversations({})

        assert (await list_entry(client, conversation_id))["title"] == "New conversation"

    async def test_get_returns_empty_messages(self, client, conversations):
        conversation_id = await conversations()

        body = (await client.get(f"/api/chat/conversations/{conversation_id}")).json()

        assert body["id"] == conversation_id
        assert body["messages"] == []
        assert set(body) == {"id", "title", "messages", "created_at", "updated_at"}

    async def test_patch_title_moves_conversation_to_top(self, client, conversations):
        older = await conversations()
        newer = await conversations()
        ids_before = [c["id"] for c in (await client.get("/api/chat/conversations")).json()]
        assert ids_before.index(newer) < ids_before.index(older)

        response = await client.patch(
            f"/api/chat/conversations/{older}/title", json={"title": f"{TITLE_PREFIX}renamed"}
        )

        assert response.status_code == 200
        listing = (await client.get("/api/chat/conversations")).json()
        assert listing[0]["id"] == older
        assert listing[0]["title"] == f"{TITLE_PREFIX}renamed"

    @pytest.mark.parametrize("unknown_id", [MISSING_ID, MALFORMED_ID])
    async def test_unknown_id_is_404(self, client, unknown_id):
        url = f"/api/chat/conversations/{unknown_id}"

        assert (await client.get(url)).status_code == 404
        assert (await client.patch(f"{url}/title", json={"title": "x"})).status_code == 404
        assert (await client.delete(url)).status_code == 404

    async def test_delete_removes_from_list(self, client, conversations):
        conversation_id = await conversations()

        assert (
            await client.delete(f"/api/chat/conversations/{conversation_id}")
        ).status_code == 200

        listing = (await client.get("/api/chat/conversations")).json()
        assert conversation_id not in [entry["id"] for entry in listing]
        assert (await client.get(f"/api/chat/conversations/{conversation_id}")).status_code == 404


class TestConversationStorage:
    """What the routes return for rows the converter or the chat loop wrote."""

    async def test_append_moves_a_conversation_to_the_top(self, client, sqlite_db):
        seed_sqlite_conversations(
            sqlite_db,
            [
                {"_id": "a", "title": "A"},
                {"_id": "b", "title": "B", "updated_at": "2024-06-01T00:00:00.000000+00:00"},
            ],
        )
        assert [c["id"] for c in (await client.get("/api/chat/conversations")).json()] == ["b", "a"]

        await _append_message("a", "user", "hello")

        listing = (await client.get("/api/chat/conversations")).json()
        assert [c["id"] for c in listing] == ["a", "b"]
        assert listing[0]["message_count"] == 1

    async def test_equal_timestamps_list_by_id_descending(self, client, sqlite_db):
        seed_sqlite_conversations(
            sqlite_db, [{"_id": conversation_id} for conversation_id in ("b", "c", "a")]
        )

        listing = (await client.get("/api/chat/conversations")).json()

        assert [c["id"] for c in listing] == ["c", "b", "a"]

    async def test_list_is_limited_to_100(self, client, sqlite_db):
        seed_sqlite_conversations(sqlite_db, [{"_id": f"c{n:03d}"} for n in range(101)])

        assert len((await client.get("/api/chat/conversations")).json()) == 100

    async def test_get_returns_messages_in_order_with_optional_keys(self, client, sqlite_db):
        seed_sqlite_conversations(
            sqlite_db,
            [
                {
                    "_id": "c",
                    "messages": [
                        {"role": "user", "content": "q"},
                        {
                            "role": "assistant",
                            "content": "a",
                            "tool_calls": ["list_languages"],
                            "thinking_content": "hmm",
                        },
                        {"role": "user", "content": "q2"},
                    ],
                }
            ],
        )

        body = (await client.get("/api/chat/conversations/c")).json()

        assert [m["content"] for m in body["messages"]] == ["q", "a", "q2"]
        assert set(body["messages"][0]) == {"role", "content", "timestamp"}
        assert body["messages"][1]["tool_calls"] == ["list_languages"]
        assert body["messages"][1]["thinking_content"] == "hmm"

    async def test_delete_removes_the_messages(self, client, sqlite_db):
        seed_sqlite_conversations(
            sqlite_db,
            [{"_id": "c", "messages": [{"role": "user", "content": "q"}]}],
        )

        assert (await client.delete("/api/chat/conversations/c")).status_code == 200

        connection = sqlite3.connect(sqlite_db)
        try:
            assert connection.execute("SELECT COUNT(*) FROM messages").fetchone() == (0,)
        finally:
            connection.close()

    async def test_patch_of_an_unknown_id_creates_nothing(self, client, sqlite_db):
        response = await client.patch("/api/chat/conversations/missing/title", json={"title": "x"})

        assert response.status_code == 404
        assert (await client.get("/api/chat/conversations")).json() == []

    async def test_pending_call_is_not_exposed(self, client, sqlite_db):
        seed_sqlite_conversations(
            sqlite_db,
            [{"_id": "c", "pending_tool_call": {"call_id": "x", "messages_snapshot": []}}],
        )

        listing = (await client.get("/api/chat/conversations")).json()
        opened = (await client.get("/api/chat/conversations/c")).json()

        assert "pending_tool_call" not in listing[0]
        assert "pending_tool_call" not in opened


class TestHealth:
    async def test_check_connection_is_200_json_object(self, client):
        response = await client.get("/api/check-connection")

        assert response.status_code == 200
        assert response.json() == {"status": "healthy", "connected": True}

    async def test_failed_probe_is_500_without_exception_text(self, client, monkeypatch):
        async def failing_run_db(*args, **kwargs):
            raise RuntimeError("secret detail")

        monkeypatch.setattr(check_connection_routes, "run_db", failing_run_db)

        response = await client.get("/api/check-connection")

        assert response.status_code == 500
        assert "secret detail" not in response.text


# === CHAT STREAM ===


class TestChatStream:
    async def test_text_reply_is_streamed_and_stored(self, client, provider, conversations):
        conversation_id = await conversations()
        provider.queue(text_reply("Hi there"))

        events = await stream(client, "/api/chat/stream", chat_request(conversation_id, "hello"))

        assert text_of(events) == "Hi there"
        assert events[-1] == {"type": "done"}
        messages = await get_messages(client, conversation_id)
        assert [(m["role"], m["content"]) for m in messages] == [
            ("user", "hello"),
            ("assistant", "Hi there"),
        ]
        assert (await list_entry(client, conversation_id))["message_count"] == 2

    async def test_read_tool_call_is_streamed_and_recorded(
        self, client, provider, conversations, install_tool
    ):
        conversation_id = await conversations()
        tool = install_tool("list_languages", result={"languages": ["tok_pisin"]})
        provider.queue(tool_call_reply("read_1", "list_languages", {}), text_reply("Done"))

        events = await stream(client, "/api/chat/stream", chat_request(conversation_id))

        assert of_type(events, "tool_call")[0]["name"] == "list_languages"
        assert of_type(events, "tool_result")[0]["name"] == "list_languages"
        assert text_of(events) == "Done"
        assert tool.calls == [{}]
        messages = await get_messages(client, conversation_id)
        assert messages[-1]["role"] == "assistant"
        assert messages[-1]["tool_calls"] == ["list_languages"]

    async def test_thinking_is_stored_with_the_assistant_message(
        self, client, provider, conversations
    ):
        conversation_id = await conversations()
        provider.queue(
            [
                {"type": "thinking_delta", "content": "pondering"},
                *text_reply("Answer"),
            ]
        )

        await stream(
            client,
            "/api/chat/stream",
            {**chat_request(conversation_id), "thinking_enabled": True},
        )

        messages = await get_messages(client, conversation_id)
        assert messages[-1]["thinking_content"] == "pondering"
        assert provider.calls[0]["thinking_enabled"] is True


# === APPROVAL PAUSE AND RESUME ===


class TestApprovalResume:
    async def test_pause_emits_tool_approval(self, client, provider, conversations, install_tool):
        conversation_id = await conversations()
        tool = install_tool(WRITE_TOOL)

        events = await pause_on_write_tool(client, provider, conversation_id)

        approval = of_type(events, "tool_approval")[0]
        assert approval["tool_name"] == WRITE_TOOL
        assert approval["input"] == WRITE_INPUT
        assert tool.calls == []  # nothing runs before the user decides

    async def test_reject_resumes_with_rejection_result(
        self, client, provider, conversations, install_tool
    ):
        conversation_id = await conversations()
        tool = install_tool(WRITE_TOOL)
        await pause_on_write_tool(client, provider, conversation_id)
        provider.queue(text_reply("Understood"))

        events = await stream(
            client,
            "/api/chat/tool-result",
            resume_request(conversation_id, "call_1", "reject"),
        )

        assert text_of(events) == "Understood"
        assert tool.calls == []
        sent_to_model = provider.calls[-1]["messages"][-1]["content"][0]
        assert sent_to_model["tool_use_id"] == "call_1"
        assert json.loads(sent_to_model["content"]) == {"error": "User rejected this action"}
        messages = await get_messages(client, conversation_id)
        assert (messages[-1]["role"], messages[-1]["content"]) == ("assistant", "Understood")

    async def test_approve_runs_the_tool_with_modified_input(
        self, client, provider, conversations, install_tool
    ):
        conversation_id = await conversations()
        tool = install_tool(WRITE_TOOL, result={"saved": True})
        await pause_on_write_tool(client, provider, conversation_id)
        provider.queue(text_reply("Saved"))
        edited = {**WRITE_INPUT, "content": {"notes": "edited by the user"}}

        events = await stream(
            client,
            "/api/chat/tool-result",
            resume_request(conversation_id, "call_1", "approve", modified_input=edited),
        )

        assert text_of(events) == "Saved"
        assert tool.calls == [edited]
        sent_to_model = provider.calls[-1]["messages"][-1]["content"][0]
        assert json.loads(sent_to_model["content"]) == {"saved": True}

    async def test_approve_without_modified_input_runs_the_original(
        self, client, provider, conversations, install_tool
    ):
        conversation_id = await conversations()
        tool = install_tool(WRITE_TOOL)
        await pause_on_write_tool(client, provider, conversation_id)
        provider.queue(text_reply("Saved"))

        await stream(
            client,
            "/api/chat/tool-result",
            resume_request(conversation_id, "call_1", "approve"),
        )

        assert tool.calls == [WRITE_INPUT]

    async def test_wrong_call_id_leaves_the_call_pending(
        self, client, provider, conversations, install_tool
    ):
        conversation_id = await conversations()
        tool = install_tool(WRITE_TOOL)
        await pause_on_write_tool(client, provider, conversation_id)

        mismatch = await stream(
            client,
            "/api/chat/tool-result",
            resume_request(conversation_id, "other", "approve"),
        )

        assert of_type(mismatch, "error")[0]["content"] == "Tool call ID mismatch"
        assert tool.calls == []

        provider.queue(text_reply("Now it works"))
        resumed = await stream(
            client,
            "/api/chat/tool-result",
            resume_request(conversation_id, "call_1", "approve"),
        )

        assert text_of(resumed) == "Now it works"
        assert len(tool.calls) == 1

    async def test_no_pending_call(self, client, conversations):
        conversation_id = await conversations()

        events = await stream(
            client,
            "/api/chat/tool-result",
            resume_request(conversation_id, "call_1", "reject"),
        )

        assert of_type(events, "error")[0]["content"] == "No pending tool call found"

    async def test_second_resume_finds_no_pending_call(
        self, client, provider, conversations, install_tool
    ):
        conversation_id = await conversations()
        install_tool(WRITE_TOOL)
        await pause_on_write_tool(client, provider, conversation_id)
        provider.queue(text_reply("First"))
        first = await stream(
            client,
            "/api/chat/tool-result",
            resume_request(conversation_id, "call_1", "approve"),
        )
        assert text_of(first) == "First"

        second = await stream(
            client,
            "/api/chat/tool-result",
            resume_request(conversation_id, "call_1", "approve"),
        )

        assert of_type(second, "error")[0]["content"] == "No pending tool call found"

    async def test_second_approval_during_the_tool_run_does_not_run_it_again(
        self, client, provider, conversations, install_tool
    ):
        conversation_id = await conversations()
        nested_events: list[dict] = []

        async def approve_again(_kwargs):
            # A second click for the same call, arriving while the tool is running.
            # Only the first run sends it: if the claim fails and the tool runs again,
            # re-sending would recurse without end instead of failing the assertions.
            if len(tool.calls) > 1:
                return
            nested_events.extend(
                await stream(
                    client,
                    "/api/chat/tool-result",
                    resume_request(conversation_id, "call_1", "approve"),
                )
            )

        tool = install_tool(WRITE_TOOL, on_call=approve_again)
        await pause_on_write_tool(client, provider, conversation_id)
        provider.queue(text_reply("Saved"))

        events = await stream(
            client,
            "/api/chat/tool-result",
            resume_request(conversation_id, "call_1", "approve"),
        )

        assert text_of(events) == "Saved"
        assert len(tool.calls) == 1
        assert of_type(nested_events, "error")[0]["content"] == "No pending tool call found"

    async def test_resume_uses_the_system_prompt_and_thinking_flag_from_the_pause(
        self, client, provider, conversations, install_tool
    ):
        conversation_id = await conversations()
        install_tool(WRITE_TOOL)
        provider.queue(tool_call_reply("call_1", WRITE_TOOL, WRITE_INPUT))
        await stream(
            client,
            "/api/chat/stream",
            {**chat_request(conversation_id), "thinking_enabled": True},
        )
        paused_with = provider.calls[0]
        provider.queue(text_reply("Done"))

        await stream(
            client,
            "/api/chat/tool-result",
            resume_request(conversation_id, "call_1", "reject"),
        )

        assert provider.calls[1]["system"] == paused_with["system"]
        assert provider.calls[1]["thinking_enabled"] is True


# === TRANSLATE ===

VERSE_URL = "/api/verses/tok_pisin/john/3"
TRANSLATE_BODY = {
    "english_text": "In the beginning",
    "language_name": "Tok Pisin",
    "book_name": "John",
}
BATCH_BODY = {
    "verses": [{"verse_number": 1, "english_text": "In the beginning"}],
    "language_name": "Tok Pisin",
    "book_name": "John",
}
PROPOSAL = {
    "translated_text": "Long taim bipo",
    "confidence": 0.9,
    "rationale": "literal",
    "verse_number": 1,
}


class TestTranslate:
    async def test_single_verse_stream(self, client, provider, install_tool):
        tool = install_tool("get_language_info")
        provider.queue(
            tool_call_reply("g1", "get_language_info", {"language_code": "tok_pisin"}),
            text_reply("Translated"),
        )

        events = await stream(client, f"{VERSE_URL}/16/translate-stream", TRANSLATE_BODY)

        assert of_type(events, "tool_call")[0]["name"] == "get_language_info"
        assert of_type(events, "tool_result")[0]["name"] == "get_language_info"
        assert text_of(events) == "Translated"
        assert events[-1] == {"type": "done"}
        assert tool.calls == [{"language_code": "tok_pisin"}]

    async def test_batch_stream_emits_signed_prompt_and_snapshot(self, client, provider):
        provider.queue(tool_call_reply("p1", "propose_verse_translation", PROPOSAL))

        events = await stream(client, f"{VERSE_URL}/translate-batch-stream", BATCH_BODY)

        assert events[0]["type"] == "batch_system_prompt"
        assert events[0]["system_prompt_sig"]
        approval = of_type(events, "tool_approval")[0]
        assert approval["call_id"] == "p1"
        assert approval["input"] == PROPOSAL
        assert approval["messages_snapshot"][-1]["role"] == "user"

    async def test_batch_resume_rejects_a_wrong_signature(self, client, provider):
        response = await client.post(
            f"{VERSE_URL}/translate-batch-resume",
            json={
                "messages": [],
                "system_prompt": "anything",
                "system_prompt_sig": "not-a-signature",
                "call_id": "p1",
                "verse_number": 1,
                "decision": "approve",
            },
        )

        assert response.status_code == 400

    async def test_batch_resume_continues_from_the_snapshot(self, client, provider):
        provider.queue(tool_call_reply("p1", "propose_verse_translation", PROPOSAL))
        started = await stream(client, f"{VERSE_URL}/translate-batch-stream", BATCH_BODY)
        prompt = started[0]
        snapshot = of_type(started, "tool_approval")[0]["messages_snapshot"]
        provider.queue(text_reply("All done"))

        events = await stream(
            client,
            f"{VERSE_URL}/translate-batch-resume",
            {
                "messages": snapshot,
                "system_prompt": prompt["system"],
                "system_prompt_sig": prompt["system_prompt_sig"],
                "call_id": "p1",
                "verse_number": 1,
                "decision": "approve",
            },
        )

        assert text_of(events) == "All done"
        assert events[-1] == {"type": "done"}
        decided = provider.calls[-1]["messages"][-1]["content"][0]
        assert json.loads(decided["content"]) == {"status": "approve", "verse_number": 1}
