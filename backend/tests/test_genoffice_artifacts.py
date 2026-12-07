"""Regression tests for delivery and reuse of GenOffice conversation files."""

import asyncio
import io
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Annotated
from zipfile import ZipFile

import httpx
import pytest
from _router_auth_helpers import make_authed_test_app
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from langchain_mcp_adapters.interceptors import MCPToolCallRequest
from langchain_mcp_adapters.tools import convert_mcp_tool_to_langchain_tool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command
from mcp.types import CallToolResult, TextContent, Tool
from typing_extensions import TypedDict

from app.gateway import genoffice_artifacts as artifacts
from app.gateway.routers import artifacts as download_router
from deerflow.config.paths import Paths
from deerflow.persistence.thread_meta.memory import MemoryThreadMetaStore


def _xlsx(value):
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as package:
        package.writestr("[Content_Types].xml", "<Types/>")
        package.writestr("xl/workbook.xml", value)
    return buffer.getvalue()


def _request(tool, args, *, user="owner", thread="thread", server="genoffice"):
    runtime = SimpleNamespace(context={"thread_id": thread, "user_id": user}, config={}, tool_call_id="call-1")
    return MCPToolCallRequest(name=tool, args=args, server_name=server, runtime=runtime)


@pytest.fixture
def env(monkeypatch, tmp_path):
    paths = Paths(base_dir=tmp_path)
    monkeypatch.setattr(artifacts, "get_paths", lambda: paths)
    monkeypatch.setenv("GENOFFICE_MCP_AUTHORIZATION", "Bearer fixture")
    return paths


@pytest.mark.asyncio
async def test_saves_before_session_closes_and_modifies_original_without_overwriting(monkeypatch, env):
    state = {"active": False, "uploaded": None}
    output_url = "http://genoffice:3093/files/0123456789abcdef/report.xlsx"

    def route(request):
        assert request.headers["Authorization"] == "Bearer fixture"
        if request.method == "PUT":
            state["uploaded"] = request.content
            return httpx.Response(201, json={"url": "http://genoffice:3093/files/fedcba9876543210/original.xlsx"})
        assert state["active"], "the file disappears when the remote session closes"
        return httpx.Response(200, content=_xlsx("<edited/>" if state["uploaded"] else "<original/>"))

    class Session:
        def __init__(self, *_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def initialize(self):
            pass

        async def call_tool(self, name, arguments, **_):
            if name == "sheet_apply":
                assert arguments["file"].endswith("/fedcba9876543210/original.xlsx")
            return CallToolResult(content=[TextContent(type="text", text=json.dumps({"output_url": output_url}))])

    @asynccontextmanager
    async def transport(*_, **__):
        state["active"] = True
        try:
            yield None, None, None
        finally:
            state["active"] = False

    client = httpx.AsyncClient
    monkeypatch.setattr(artifacts.httpx, "AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(route), **kwargs))
    monkeypatch.setattr(artifacts, "streamable_http_client", transport)
    monkeypatch.setattr(artifacts, "ClientSession", Session)
    interceptor = artifacts.build_interceptor()

    first = await interceptor(_request("create_xlsx", {}), None)
    original = first.update["artifacts"][0]
    original_file = env.resolve_virtual_path("thread", original, user_id="owner")
    before = original_file.read_bytes()
    second = await interceptor(_request("sheet_apply", {"file": f"sandbox:{original}"}), None)
    revised_file = env.resolve_virtual_path("thread", second.update["artifacts"][0], user_id="owner")
    assert isinstance(second, Command)
    assert state["uploaded"] == before == original_file.read_bytes()
    assert revised_file != original_file
    with ZipFile(revised_file) as package:
        assert package.read("xl/workbook.xml") == b"<edited/>"
    assert not env.resolve_virtual_path("thread", original, user_id="someone-else").exists()


@pytest.mark.asyncio
async def test_command_publishes_to_normal_artifact_list(monkeypatch, env):
    async def produce(request, root, authorization):
        assert request.name == "create_xlsx"
        assert authorization == "Bearer fixture"
        return artifacts._persist(root, "xlsx", _xlsx("<workbook/>"))

    class State(TypedDict):
        messages: Annotated[list, add_messages]
        artifacts: list[str]

    monkeypatch.setattr(artifacts, "_call_genoffice", produce)
    tool = convert_mcp_tool_to_langchain_tool(
        None,
        Tool(name="create_xlsx", description="Create a workbook", inputSchema={"type": "object"}),
        connection={"transport": "http", "url": "http://genoffice:3093/mcp"},
        server_name="genoffice",
        tool_name_prefix=True,
        tool_interceptors=[artifacts.build_interceptor()],
    )
    graph = StateGraph(State, context_schema=dict)
    graph.add_node("tools", ToolNode([tool]))
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    answer = await graph.compile().ainvoke(
        {"messages": [AIMessage(content="", tool_calls=[{"name": tool.name, "id": "call-1", "args": {}}])]},
        context={"user_id": "owner", "thread_id": "thread"},
    )
    assert len(answer["artifacts"]) == 1
    assert isinstance(answer["messages"][-1], ToolMessage)
    assert answer["messages"][-1].tool_call_id == "call-1"
    assert env.resolve_virtual_path("thread", answer["artifacts"][0], user_id="owner").is_file()


@pytest.mark.asyncio
async def test_blocks_cloud_tools_and_leaves_other_providers_unchanged(env):
    interceptor = artifacts.build_interceptor()

    async def handler(request):
        return request.server_name

    denied = await interceptor(_request("search", {}), handler)
    assert denied.isError
    assert await interceptor(_request("search", {}, server="cvci-entities"), handler) == "cvci-entities"
    denied = await interceptor(_request("create_xlsx", {}, user="default"), handler)
    assert denied.isError


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["unauthorized", "timeout"])
async def test_failed_download_does_not_publish_a_file(monkeypatch, env, failure):
    def unavailable(request):
        if failure == "timeout":
            raise httpx.ReadTimeout("upstream timeout", request=request)
        return httpx.Response(401)

    async def generate(request, root, authorization):
        response = CallToolResult(content=[TextContent(type="text", text='{"output_url":"http://genoffice:3093/files/0123456789abcdef/report.xlsx"}')])
        async with httpx.AsyncClient(base_url="http://genoffice:3093", transport=httpx.MockTransport(unavailable)) as client:
            return await artifacts._download(client, response)

    monkeypatch.setattr(artifacts, "_call_genoffice", generate)
    result = await artifacts.build_interceptor()(_request("create_xlsx", {}), None)
    assert result.isError
    assert not env.sandbox_outputs_dir("thread", user_id="owner").exists()


def test_file_paths_and_invalid_outputs(env):
    root = env.sandbox_outputs_dir("thread", user_id="owner")
    for value in ("https://example.com/sample.xlsx", "/mnt/user-data/outputs/../sample.xlsx"):
        with pytest.raises(ValueError):
            artifacts._read_source(root, value)
    for value in ("http://genoffice:3093/mcp", "http://unrelated:3093/files/0123456789abcdef/report.xlsx"):
        with pytest.raises(ValueError):
            artifacts._object_path(value)
    with pytest.raises(ValueError):
        artifacts._persist(root, "pdf", b"not-a-pdf")
    assert not list(root.iterdir())


def test_download_uses_native_thread_ownership(monkeypatch, env):
    monkeypatch.setattr("deerflow.config.paths._paths", env)
    root = env.sandbox_outputs_dir("thread", user_id="owner")
    document = _xlsx("<owner-data/>")
    path = artifacts._persist(root, "xlsx", document)
    thread_store = MemoryThreadMetaStore(InMemoryStore())
    asyncio.run(thread_store.create("thread", user_id="owner"))
    route = f"/api/threads/thread/artifacts/{path.lstrip('/')}?download=true"
    for reader, expected in (("owner", 200), ("other-user", 404)):
        user = SimpleNamespace(id=reader, system_role="user")
        app = make_authed_test_app(user_factory=lambda: user, bind_current_user=True)
        app.state.thread_store = thread_store
        app.include_router(download_router.router)
        with TestClient(app) as client:
            response = client.get(route)
        assert response.status_code == expected
        if expected == 200:
            assert response.content == document
            assert response.headers["content-disposition"].startswith("attachment")
