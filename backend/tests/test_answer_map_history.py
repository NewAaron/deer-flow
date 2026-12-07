"""The post-agent map receipt survives run-event pagination without rewriting events."""

import asyncio
from copy import deepcopy
from typing import TypedDict
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from test_thread_messages_page import _make_app
from test_threads_router import _build_thread_app, _wire_extension_agent

from app.gateway.answer_map_history import archived_answer_matches, branch_answer_maps
from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
from app.gateway.routers import threads
from deerflow.agents.answer_map import finalize
from deerflow.runtime.checkpoint_state import CheckpointStateAccessor
from deerflow.runtime.events.store.memory import MemoryRunEventStore
from deerflow.runtime.journal import RunJournal, build_branch_history_seed_events


class Head(TypedDict):
    messages: list
    cvci_maps: dict


def _snapshot():
    human = HumanMessage(id="h1", content="Give both WGS84 coordinates")
    answer = AIMessage(id="a1", content="WGS84 longitude: 120.1, latitude: 30.1")
    update = finalize({"messages": [human, answer]}, "thread-1")
    assert update is not None
    return human, answer, {"messages": [human, *update["messages"]], "cvci_maps": update["cvci_maps"]}


def _store_head(checkpointer, values, thread="thread-1"):
    graph = StateGraph(Head)
    graph.add_node("write", lambda _: {})
    graph.add_edge(START, "write")
    graph.add_edge("write", END)
    graph.compile(checkpointer=checkpointer).invoke(values, {"configurable": {"thread_id": thread}})


@pytest.mark.asyncio
async def test_summarized_answer_verified_against_original_journal(monkeypatch):
    _, original, state = _snapshot()
    entry = next(iter(state["cvci_maps"].values()))
    store = MemoryRunEventStore()
    await store.put_batch(build_branch_history_seed_events([original], thread_id="thread-1", run_id_prefix="seed", parent_thread_id="parent"))
    monkeypatch.setattr("app.gateway.answer_map_history.get_run_event_store", lambda _: store)
    assert await archived_answer_matches(None, "owner", "thread-1", entry)
    assert not await archived_answer_matches(None, "owner", "thread-1", {**entry, "answerDigest": "changed"})
    assert not await archived_answer_matches(None, "owner", "different-thread", entry)


def test_late_receipt_joins_original_journal_row_after_reload_without_duplicate_or_state_leak(monkeypatch):
    monkeypatch.setenv("DEER_FLOW_ANSWER_MAP_ENABLED", "1")
    _, original, state = _snapshot()
    store, saver = MemoryRunEventStore(), InMemorySaver()

    async def seed():
        journal = RunJournal("run-1", "thread-1", store)
        journal.on_llm_end(LLMResult(generations=[[ChatGeneration(message=original)]]), run_id=uuid4(), tags=["lead_agent"])
        journal.on_chain_end(state, run_id=uuid4())
        await journal.close(flush=True)
        ends = await store.list_events("thread-1", "run-1", event_types=["run.end"])
        assert "cvci_maps" not in ends[0]["content"]
        return await store.list_messages("thread-1")

    raw = asyncio.run(seed())
    assert len(raw) == 1 and "cvci_map" not in raw[0]["content"]["additional_kwargs"]
    _store_head(saver, state)
    app = _make_app(store)
    app.state.checkpointer = saver
    expected = state["messages"][-1].additional_kwargs["cvci_map"]
    with TestClient(app) as client:
        for endpoint in ("messages/page", "messages/page?limit=1", "messages"):
            response = client.get(f"/api/threads/thread-1/{endpoint}")
            assert response.status_code == 200
            body = response.json()
            rows = body if isinstance(body, list) else body["data"]
            assert len(rows) == 1
            assert rows[0]["seq"] == raw[0]["seq"]
            assert rows[0]["content"]["additional_kwargs"]["cvci_map"] == expected
            assert "cvci_maps" not in str(rows)
        monkeypatch.delenv("DEER_FLOW_ANSWER_MAP_ENABLED")
        assert "cvci_map" not in client.get("/api/threads/thread-1/messages/page").json()["data"][0]["content"]["additional_kwargs"]
    assert asyncio.run(store.list_messages("thread-1")) == raw


@pytest.mark.parametrize("mode", ["changed", "foreign", "ambiguous"])
def test_changed_or_ambiguous_answer_identity_never_resurrects_a_map(monkeypatch, mode):
    monkeypatch.setenv("DEER_FLOW_ANSWER_MAP_ENABLED", "1")
    _, original, state = _snapshot()
    i = next(iter(state["cvci_maps"]))
    if mode == "changed":
        original = original.model_copy(update={"content": "New answer"})
    elif mode == "foreign":
        state["cvci_maps"][i]["threadId"] = "other-chat"
    else:
        state["cvci_maps"][str(uuid4())] = dict(state["cvci_maps"][i])
    store, saver = MemoryRunEventStore(), InMemorySaver()
    _store_head(saver, state)
    asyncio.run(store.put_batch(build_branch_history_seed_events([original], thread_id="thread-1", run_id_prefix="new-run", parent_thread_id="source")))
    app = _make_app(store)
    app.state.checkpointer = saver
    with TestClient(app) as client:
        rows = client.get("/api/threads/thread-1/messages/page").json()["data"]
    assert len(rows) == 1 and "cvci_map" not in rows[0]["content"]["additional_kwargs"]


@pytest.mark.parametrize("as_dict", [False, True])
def test_owner_branches_bind_only_receipts_visible_at_the_fork(as_dict):
    _, _, state = _snapshot()
    i = next(iter(state["cvci_maps"]))
    future = str(uuid4())
    state["cvci_maps"][future] = {**state["cvci_maps"][i], "messageId": "future-message"}
    if as_dict:
        state["messages"] = [m.model_dump() for m in state["messages"]]
    original_state = deepcopy(state)
    fork = branch_answer_maps(state, "thread-1", "fork", same_owner=True)
    nested = branch_answer_maps(fork, "fork", "nested", same_owner=True)
    assert state == original_state
    assert set(fork["cvci_maps"]) == {i}
    assert nested["cvci_maps"][i]["threadId"] == "nested"
    seed = build_branch_history_seed_events(nested["messages"], thread_id="nested", run_id_prefix="seed", parent_thread_id="fork")
    assert seed[-1]["content"]["additional_kwargs"]["cvci_map"] == {"version": 2, "mapId": i}
    other = branch_answer_maps(state, "thread-1", "another-user", same_owner=False)
    assert other["cvci_maps"] == {}
    seed = build_branch_history_seed_events(other["messages"], thread_id="another-user", run_id_prefix="seed", parent_thread_id="thread-1")
    assert "cvci_map" not in seed[-1]["content"]["additional_kwargs"]


@pytest.mark.parametrize("mode", ["full", "delta"])
def test_real_branch_route_keeps_owner_map_and_its_original_answer_in_both_checkpoint_modes(monkeypatch, mode):
    app, _, saver = _build_thread_app()
    factory = _wire_extension_agent(monkeypatch, app, saver, mode)
    events = MemoryRunEventStore()
    app.state.run_event_store = events
    monkeypatch.setattr(threads, "get_effective_user_id", lambda: "fixture-owner")

    @app.middleware("http")
    async def session(request, call_next):
        request.state.auth_source = AUTH_SOURCE_SESSION
        return await call_next(request)

    human, _, state = _snapshot()
    mid = next(iter(state["cvci_maps"]))

    async def seed():
        await app.state.thread_store.update_owner("thread-1", "fixture-owner", user_id=None)
        accessor = CheckpointStateAccessor.bind(factory(), saver, mode=mode)
        cfg = {"configurable": {"thread_id": "thread-1", "checkpoint_ns": ""}}
        await accessor.aupdate(cfg, {"messages": [human]}, as_node="model")
        await accessor.aupdate(cfg, {"messages": state["messages"][1:], "cvci_maps": state["cvci_maps"]}, as_node="model")

    with TestClient(app) as client:
        assert client.post("/api/threads", json={"thread_id": "thread-1", "metadata": {}, "assistant_id": "extension-agent"}).status_code == 200
        asyncio.run(seed())
        response = client.post("/api/threads/thread-1/branches", json={"message_id": "a1", "message_ids": ["a1"]})
    assert response.status_code == 200, response.text
    branch = response.json()["thread_id"]
    cfg = {"configurable": {"thread_id": branch, "checkpoint_ns": ""}}
    # The ordinary map channel is available without replaying delta messages.
    receipt = asyncio.run(saver.aget_tuple(cfg)).checkpoint["channel_values"]["cvci_maps"][mid]
    assert receipt["threadId"] == branch
    rows = asyncio.run(events.list_messages(branch, user_id=None))
    assert len(rows) == 2
    assert rows[-1]["content"]["additional_kwargs"]["cvci_map"] == {"version": 2, "mapId": mid}
