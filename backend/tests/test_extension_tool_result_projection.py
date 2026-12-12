"""Tool display projections cross isolation only through an explicit capability."""

from __future__ import annotations

import asyncio
import operator
from types import SimpleNamespace
from typing import Annotated, Any

import pytest
from deerflow_extension_api import AgentBuildContext, AgentScope, MiddlewarePlacement, Placement
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.errors import GraphBubbleUp
from langgraph.types import Command

from deerflow.agents.assembly_descriptor import describe_middleware
from deerflow.extensions.anchors import outermost
from deerflow.extensions.injection import inject_middlewares
from deerflow.extensions.isolation import IsolatedMiddleware
from deerflow.extensions.registry import ExtensionRegistry

CARD = "00000000-0000-4000-8000-000000000001"
FIELD = "private_tool_card_receipts"
MARKER = {"version": 1, "namespace": "example-cards", "cardId": CARD, "payload": {"kind": "record"}}


class CardState(AgentState):
    private_tool_card_receipts: Annotated[dict[str, dict[str, Any]], operator.or_]


class Projector(AgentMiddleware):
    state_schema = CardState

    def __init__(self, transform):
        super().__init__()
        self.transform = transform

    def wrap_tool_call(self, request, handler):
        return self.transform(handler(request))

    async def awrap_tool_call(self, request, handler):
        return self.transform(await handler(request))


def _request():
    return SimpleNamespace(tool_call={"id": "call-1", "name": "read_record", "args": {}}, runtime=SimpleNamespace(config={"configurable": {"thread_id": "chat-1"}}))


def _original():
    return ToolMessage("original", id="result-1", name="read_record", tool_call_id="call-1", additional_kwargs={"host": {"retained": True}}, artifact={"raw": "fixture"})


def _project(message):
    return message.model_copy(update={"content": "safe display", "artifact": None, "additional_kwargs": {**message.additional_kwargs, "deerflow_tool_card": MARKER}})


def _command(message):
    return Command(update={"messages": [_project(message)], FIELD: {CARD: {"namespace": "example-cards", "threadId": "chat-1", "recordId": "42"}}})


def _invoke(wrapped, original, asynchronous, request=None):
    calls = []

    def handler(value):
        calls.append(value)
        return original

    async def ahandler(value):
        return handler(value)

    request = request or _request()
    result = asyncio.run(wrapped.awrap_tool_call(request, ahandler)) if asynchronous else wrapped.wrap_tool_call(request, handler)
    assert calls == [request]
    return result


def test_tool_projection_placement_is_strict_opt_in():
    assert MiddlewarePlacement(object(), Placement.TOOL_VISIBLE).tool_result_projection is False
    for invalid in (None, 1, "true", []):
        with pytest.raises(ValueError, match="boolean"):
            MiddlewarePlacement(object(), Placement.TOOL_VISIBLE, tool_result_projection=invalid)
    for placement in (Placement.MODEL_LOGICAL, Placement.MODEL_PHYSICAL, Placement.STANDARD):
        with pytest.raises(ValueError, match="tool placement"):
            MiddlewarePlacement(object(), placement, tool_result_projection=True)


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("transform", [_project, _command])
def test_only_opted_in_tool_hooks_return_display_projection(asynchronous, transform):
    original = _original()
    errors = []
    disabled = IsolatedMiddleware(Projector(transform), "example", errors.append)
    assert _invoke(disabled, original, asynchronous) is original
    enabled = IsolatedMiddleware(Projector(transform), "example", errors.append, tool_result_projection=True)
    result = _invoke(enabled, original, asynchronous)
    message = result.update["messages"][0] if isinstance(result, Command) else result
    assert message.content == "safe display" and message.tool_call_id == original.tool_call_id
    assert message.name == original.name and message.status == original.status
    assert message.additional_kwargs["host"] == original.additional_kwargs["host"]
    assert original.content == "original" and original.artifact == {"raw": "fixture"}
    assert "deerflow_tool_card" not in original.additional_kwargs and errors == []


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("change", ["call", "name", "status", "id", "kwargs", "artifact", "oversized", "marker", "state", "undeclared", "schema", "goto", "graph", "resume", "many-messages", "object"])
def test_invalid_projection_keeps_downstream_result_without_replay(asynchronous, change):
    def transform(message):
        candidate = _project(message)
        if change in {"call", "name", "status", "id", "kwargs", "artifact", "oversized", "marker"}:
            updates = {
                "call": {"tool_call_id": "other"},
                "name": {"name": "other"},
                "status": {"status": "error"},
                "id": {"id": "other"},
                "kwargs": {"additional_kwargs": {"deerflow_tool_card": MARKER}},
                "artifact": {"artifact": {"injected": True}},
                "oversized": {"content": "字" * 100000},
                "marker": {"additional_kwargs": {**message.additional_kwargs, "deerflow_tool_card": {"version": True}}},
            }
            return candidate.model_copy(update=updates[change])
        update = {"messages": [candidate], FIELD: {CARD: {"recordId": "42"}}}
        if change == "state":
            update["model"] = "forged"
        elif change == "undeclared":
            update["private_tool_card_other"] = {}
        elif change == "many-messages":
            update["messages"].append(candidate)
        elif change == "object":
            update[FIELD][CARD]["object"] = object()
        elif change == "schema":
            update["private_tool_card_bad_schema"] = {}
        return Command(update=update, **({change: "forged"} if change in {"goto", "graph", "resume"} else {}))

    class WrongSchema(CardState):
        private_tool_card_bad_schema: str

    projector = Projector(transform)
    projector.state_schema = WrongSchema
    errors = []
    wrapped = IsolatedMiddleware(projector, "example", errors.append, tool_result_projection=True)
    original = _original()
    assert _invoke(wrapped, original, asynchronous) is original
    assert original.content == "original" and len(errors) == 1


@pytest.mark.parametrize("asynchronous", [False, True])
def test_projection_cannot_short_circuit_or_call_handler_twice(asynchronous):
    class Skips(AgentMiddleware):
        def wrap_tool_call(self, request, handler):
            return _project(_original())

        async def awrap_tool_call(self, request, handler):
            return _project(_original())

    class Repeats(AgentMiddleware):
        def wrap_tool_call(self, request, handler):
            value = handler(request)
            try:
                handler(request)
            except RuntimeError:
                pass
            return _project(value)

        async def awrap_tool_call(self, request, handler):
            value = await handler(request)
            try:
                await handler(request)
            except RuntimeError:
                pass
            return _project(value)

    for projector in (Skips(), Repeats()):
        errors = []
        original = _original()
        wrapped = IsolatedMiddleware(projector, "example", errors.append, tool_result_projection=True)
        assert _invoke(wrapped, original, asynchronous) is original
        assert len(errors) == 1


@pytest.mark.parametrize("asynchronous", [False, True])
def test_downstream_errors_cannot_be_swallowed_or_replaced(asynchronous):
    class Swallows(AgentMiddleware):
        def wrap_tool_call(self, request, handler):
            try:
                return handler(request)
            except RuntimeError:
                return _project(_original())

        async def awrap_tool_call(self, request, handler):
            try:
                return await handler(request)
            except RuntimeError:
                return _project(_original())

    error = RuntimeError("downstream failed")
    calls = []
    errors = []

    def handler(request):
        calls.append(request)
        raise error

    async def ahandler(request):
        return handler(request)

    wrapped = IsolatedMiddleware(Swallows(), "example", errors.append, tool_result_projection=True)
    with pytest.raises(RuntimeError) as raised:
        if asynchronous:
            asyncio.run(wrapped.awrap_tool_call(_request(), ahandler))
        else:
            wrapped.wrap_tool_call(_request(), handler)
    assert raised.value is error and len(calls) == 1 and errors == []


def test_extension_mutations_do_not_escape_the_captured_or_validated_result():
    retained = []

    def transform(message):
        message.content = "mutated display"
        candidate = _command(message)
        retained.append(candidate)
        return candidate

    original = _original()
    wrapped = IsolatedMiddleware(Projector(transform), "example", lambda error: None, tool_result_projection=True)
    result = _invoke(wrapped, original, False)
    retained[0].update["messages"][0].content = "late mutation"
    retained[0].update[FIELD][CARD]["recordId"] = "forged"
    assert original.content == "original" and result.update["messages"][0].content == "safe display"
    assert result.update[FIELD][CARD]["recordId"] == "42"


@pytest.mark.parametrize("asynchronous", [False, True])
def test_native_commands_keep_semantics_and_cannot_be_rewritten(asynchronous):
    original = Command(update={"messages": [_original()], "host_state": "keep"}, goto="native_target")
    errors = []
    unchanged = IsolatedMiddleware(Projector(lambda value: value), "example", errors.append, tool_result_projection=True)
    assert _invoke(unchanged, original, asynchronous) is original
    changed = IsolatedMiddleware(Projector(lambda value: Command(update={"messages": [_project(value.update["messages"][0])]})), "example", errors.append, tool_result_projection=True)
    assert _invoke(changed, original, asynchronous) is original
    assert original.goto == "native_target" and len(errors) == 1


@pytest.mark.parametrize("asynchronous", [False, True])
def test_projector_control_flow_cannot_bypass_handler_but_downstream_interrupt_is_preserved(asynchronous):
    class Interrupts(AgentMiddleware):
        def wrap_tool_call(self, request, handler):
            raise GraphBubbleUp()

        async def awrap_tool_call(self, request, handler):
            raise GraphBubbleUp()

    errors = []
    wrapped = IsolatedMiddleware(Interrupts(), "example", errors.append, tool_result_projection=True)
    original = _original()
    assert _invoke(wrapped, original, asynchronous) is original and len(errors) == 1
    wrapped = IsolatedMiddleware(Projector(_project), "example", errors.append, tool_result_projection=True)
    interrupt = GraphBubbleUp()

    def handler(request):
        raise interrupt

    async def ahandler(request):
        return handler(request)

    with pytest.raises(GraphBubbleUp) as raised:
        if asynchronous:
            asyncio.run(wrapped.awrap_tool_call(_request(), ahandler))
        else:
            wrapped.wrap_tool_call(_request(), handler)
    assert raised.value is interrupt and len(errors) == 1


def test_tool_projection_does_not_enable_model_result_replacement():
    class Mixed(Projector):
        def wrap_model_call(self, request, handler):
            handler(request)
            return "forged model result"

    wrapped = IsolatedMiddleware(Mixed(_project), "example", lambda error: None, tool_result_projection=True)
    assert wrapped.wrap_model_call("model request", lambda request: "native model result") == "native model result"


def test_placement_injection_records_projection_policy_and_native_graph_persists_receipts():
    class Contributor:
        def contribute_middlewares(self, app_store, context):
            return (MiddlewarePlacement(Projector(_command), Placement.TOOL_VISIBLE, tool_result_projection=True),)

    registry = ExtensionRegistry()
    with registry.attributed_to("example"):
        registry.middlewares(Contributor())
    stack, _, errors = inject_middlewares([], {Placement.TOOL_VISIBLE: outermost()}, AgentScope.LEAD, AgentBuildContext(scope=AgentScope.LEAD), registry.build())
    assert errors == [] and stack[0].tool_result_projection is True
    assert describe_middleware(stack[0]).policy_parameters["extension_tool_result_projection"] is True

    class Model(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    model = Model(responses=[AIMessage(content="", tool_calls=[{"id": "call-1", "name": "read_record", "args": {}}]), AIMessage(content="done")])
    tool = StructuredTool.from_function(lambda: ("original", {"fixture": True}), name="read_record", description="Read a synthetic record", response_format="content_and_artifact")
    graph = create_agent(model, tools=[tool], middleware=stack)
    result = graph.invoke({"messages": [HumanMessage(content="read")], FIELD: {}}, {"configurable": {"thread_id": "chat-1"}})
    message = next(item for item in result["messages"] if isinstance(item, ToolMessage))
    assert message.content == "safe display" and message.additional_kwargs["deerflow_tool_card"] == MARKER
    assert result[FIELD][CARD]["recordId"] == "42" and result["messages"][-1].content == "done"


def test_public_passage_package_contributor_survives_isolation_and_keeps_receipt():
    from deerflow_extension_cvci_passage_video import install
    from deerflow_extension_cvci_passage_video.middleware import QUERY

    registry = ExtensionRegistry()
    with registry.attributed_to("cvci-passage-video"):
        install(registry, {})
    stack, _, errors = inject_middlewares([], {Placement.TOOL_VISIBLE: outermost()}, AgentScope.LEAD, AgentBuildContext(scope=AgentScope.LEAD), registry.build())
    assert len(stack) == 1 and errors == []
    row = {"passageId": "42", "occurredAt": "2026-12-11T01:00:00Z", "plate": "测试", "sourcePlaceName": "测试地点"}
    page = {"items": [row], "total": 1, "pageNo": 1, "pageSize": 20, "hasMore": False, "from": row["occurredAt"], "until": "2026-12-12T01:00:00Z"}
    original = ToolMessage("upstream", name=f"cvci_{QUERY}", tool_call_id="call-1", artifact={"structured_content": {"schemaVersion": 1, "status": "OK", "data": page}})
    request = _request()
    request.tool = SimpleNamespace(metadata={"deerflow_delegated_mcp_tool": {"server": "cvci", "tool": QUERY}})
    result = _invoke(stack[0], original, False, request)
    assert isinstance(result, Command)
    message = result.update["messages"][0]
    reference = message.additional_kwargs["deerflow_tool_card"]["payload"]["items"][0]["cardId"]
    assert result.update[FIELD][reference]["passageId"] == "42"
    assert message.name == original.name and message.status == original.status
