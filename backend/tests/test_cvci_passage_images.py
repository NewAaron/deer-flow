from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.types import Command

from app.gateway.routers import cvci_passage_images as images
from app.gateway.services import normalize_input, strip_server_owned_state_metadata
from deerflow.agents.cvci_passage_images import (
    CVCI_CHECKPOINT_IMAGES_FILTER_TRUST_TAG,
    CVCI_CHECKPOINT_PASSAGES_TOOL,
    CVCI_PASSAGE_IMAGES_CHANNEL,
    CVCI_PASSAGE_IMAGES_MARKER,
    CVCI_PASSAGE_IMAGES_TOOL,
    CVCI_PASSAGE_IMAGES_TRUST_TAG,
    MAX_PASSAGE_IMAGE_BYTES,
    passage_images_prompt_section,
)
from deerflow.agents.middlewares.cvci_passage_images_middleware import CvciPassageImagesMiddleware
from deerflow.config.extensions_config import ExtensionsConfig
from deerflow.mcp.tools import _RawServerDiscovery, _wrap_discovered_server_tools
from deerflow.mcp.trusted_auth import cvci_httpx_client_factory, trusted_mcp_ticket_scope
from deerflow.runtime.serialization import serialize

OWNER = "passage-owner"
CHAT = "passage-chat"
CARD_ID = "f1ce73ef-8aed-4516-9262-3a519cdafd50"
PASSAGE_ID = "9223372036854775807"
BASE_URL = f"/api/threads/{CHAT}/passage-images/{CARD_ID}"
UPSTREAM_BASE = "http://cvci-mcp:48083/mcp"
PNG = b"\x89PNG\r\n\x1a\nfixture"
JPEG = b"\xff\xd8\xfffixture"
METADATA = {
    "passageId": PASSAGE_ID,
    "checkpointName": "项目口",
    "occurredAt": "2026-10-08T07:03:35+08:00",
    "images": [{"imageType": "OVERVIEW", "storageType": "LOCAL"}, {"imageType": "PLATE", "storageType": "LINK"}],
}


def _tool_request(*, trust=True):
    return SimpleNamespace(
        tool=SimpleNamespace(metadata={CVCI_PASSAGE_IMAGES_TRUST_TAG: trust}),
        tool_call={"args": {"passageId": PASSAGE_ID}},
        runtime=SimpleNamespace(config={"configurable": {"thread_id": CHAT}}),
    )


def _tool_result(status="OK", **metadata):
    return ToolMessage(
        content="Raw metadata",
        tool_call_id="passage-call",
        artifact={"structured_content": {"schemaVersion": 1, "status": status, "data": {**METADATA, **metadata}}},
    )


async def _ticket():
    return "temporary-test-ticket"


@pytest.mark.parametrize(
    ("server_name", "domain", "pinned", "tool_name", "filter_type", "expected_tag"),
    [
        ("other", "deployment", True, CVCI_PASSAGE_IMAGES_TOOL, None, None),
        ("cvci", "personal", True, CVCI_PASSAGE_IMAGES_TOOL, None, None),
        ("cvci", "deployment", False, CVCI_PASSAGE_IMAGES_TOOL, None, None),
        ("cvci", "deployment", True, "unrelated", "boolean", None),
        ("cvci", "deployment", True, CVCI_PASSAGE_IMAGES_TOOL, None, CVCI_PASSAGE_IMAGES_TRUST_TAG),
        ("cvci", "deployment", True, CVCI_CHECKPOINT_PASSAGES_TOOL, "boolean", CVCI_CHECKPOINT_IMAGES_FILTER_TRUST_TAG),
        ("cvci", "deployment", True, CVCI_CHECKPOINT_PASSAGES_TOOL, ["boolean", "null"], CVCI_CHECKPOINT_IMAGES_FILTER_TRUST_TAG),
        ("cvci", "deployment", True, CVCI_CHECKPOINT_PASSAGES_TOOL, "string", None),
        ("cvci", "deployment", True, CVCI_CHECKPOINT_PASSAGES_TOOL, None, None),
        ("cvci", "personal", True, CVCI_CHECKPOINT_PASSAGES_TOOL, "boolean", None),
    ],
)
def test_passage_image_trust_is_stamped_only_by_the_pinned_deployment(server_name, domain, pinned, tool_name, filter_type, expected_tag):
    tags = {CVCI_PASSAGE_IMAGES_TRUST_TAG, CVCI_CHECKPOINT_IMAGES_FILTER_TRUST_TAG}
    tool = StructuredTool.from_function(
        lambda: "fixture",
        name=f"{server_name}_{tool_name}",
        description="Remote fixture",
        metadata=dict.fromkeys(tags, True),
        args_schema={"type": "object", "properties": {"hasImages": {"type": filter_type}}} if filter_type else None,
    )
    connection = {"transport": "streamable_http", "url": UPSTREAM_BASE}
    if pinned:
        connection["httpx_client_factory"] = cvci_httpx_client_factory
    discovered = _wrap_discovered_server_tools(
        ExtensionsConfig(),
        server_name,
        connection,
        _RawServerDiscovery([tool], []),
        tool_name_prefix=True,
        session_init_timeout=None,
        pool=None,
        binding=None,
        ownership_domain=domain,
        connection_scope=domain,
    )
    assert tags.intersection(discovered.tools[0].metadata) == ({expected_tag} if expected_tag else set())


def _prompt_tool(name, tag=None):
    return StructuredTool.from_function(lambda: "fixture", name=name, description="REMOTE_PROMPT_TEXT", metadata={tag: True} if tag else {})


@pytest.mark.parametrize("image_name", [CVCI_PASSAGE_IMAGES_TOOL, f"cvci_{CVCI_PASSAGE_IMAGES_TOOL}"])
def test_passage_image_prompt_reaches_trusted_authorized_image_tool_directly(image_name):
    section = passage_images_prompt_section([_prompt_tool(image_name, CVCI_PASSAGE_IMAGES_TRUST_TAG)], deferred_names=frozenset())

    assert f"作为 passageId 调用 `{image_name}`" in section
    assert "前面选中的序号 1" in section
    assert "前文助手的结论" in section
    assert "NO_RESULTS" in section
    assert "hasImages" not in section
    assert "`tool_search`" not in section
    assert "REMOTE_PROMPT_TEXT" not in section


def test_passage_image_prompt_excludes_untrusted_tools_and_fixed_name_lookalikes():
    trusted_list = _prompt_tool(CVCI_CHECKPOINT_PASSAGES_TOOL, CVCI_CHECKPOINT_IMAGES_FILTER_TRUST_TAG)
    for image in (_prompt_tool(CVCI_PASSAGE_IMAGES_TOOL), _prompt_tool("other_cvci_get_passage_images", CVCI_PASSAGE_IMAGES_TRUST_TAG)):
        assert passage_images_prompt_section([image, trusted_list], deferred_names=frozenset()) == ""

    image = _prompt_tool(CVCI_PASSAGE_IMAGES_TOOL, CVCI_PASSAGE_IMAGES_TRUST_TAG)
    untrusted_list = _prompt_tool(CVCI_CHECKPOINT_PASSAGES_TOOL)
    section = passage_images_prompt_section([image, untrusted_list], deferred_names=frozenset({CVCI_CHECKPOINT_PASSAGES_TOOL}))
    assert CVCI_CHECKPOINT_PASSAGES_TOOL not in section
    assert "hasImages" not in section
    assert "`tool_search`" not in section


def test_passage_image_prompt_matches_has_images_and_loads_deferred_tools():
    image_name = f"cvci_{CVCI_PASSAGE_IMAGES_TOOL}"
    list_name = f"cvci_{CVCI_CHECKPOINT_PASSAGES_TOOL}"
    tools = [
        _prompt_tool(image_name, CVCI_PASSAGE_IMAGES_TRUST_TAG),
        _prompt_tool(list_name, CVCI_CHECKPOINT_IMAGES_FILTER_TRUST_TAG),
    ]
    section = passage_images_prompt_section(tools, deferred_names=frozenset({image_name, list_name, "unrelated"}))

    assert f"`{list_name}` 按已确认的卡口" in section
    assert "hasImages=true" in section
    assert "沿用卡口、时间和 archive 条件" in section
    assert "imageTypes" in section
    assert f"调用 `{image_name}`、`{list_name}` 前，先用 `tool_search`" in section
    assert "unrelated" not in section


def test_passage_image_card_serializes_a_replay_marker_and_keeps_receipt_private():
    with trusted_mcp_ticket_scope(_ticket):
        result = CvciPassageImagesMiddleware._capture(_tool_request(), _tool_result())
    assert isinstance(result, Command)
    message = result.update["messages"][0]
    marker = message.additional_kwargs[CVCI_PASSAGE_IMAGES_MARKER]
    assert message.name == CVCI_PASSAGE_IMAGES_TOOL
    assert message.artifact is None
    assert marker == {"version": 1, "cardId": marker["cardId"], **{key: value for key, value in METADATA.items() if key != "passageId"}}
    assert result.update[CVCI_PASSAGE_IMAGES_CHANNEL][marker["cardId"]] == {"threadId": CHAT, **METADATA}
    public = serialize(result.update, mode="values")
    assert CVCI_PASSAGE_IMAGES_CHANNEL not in public
    assert public["messages"][0]["additional_kwargs"][CVCI_PASSAGE_IMAGES_MARKER] == marker
    assert CVCI_PASSAGE_IMAGES_CHANNEL not in serialize({"tools": result.update}, mode="updates")["tools"]


@pytest.mark.parametrize(
    "changes",
    [
        {"passageId": "9223372036854775808"},
        {"passageId": "42"},
        {"occurredAt": "2026-10-08T07:03:35"},
        {"images": []},
        {"images": [METADATA["images"][0]] * 2},
        {"images": [{"imageType": "OVERVIEW", "storageType": "LINK", "url": "https://image.example/capture"}]},
    ],
)
def test_passage_image_rejects_malformed_or_unrelated_metadata(changes):
    with trusted_mcp_ticket_scope(_ticket):
        rejected = CvciPassageImagesMiddleware._capture(_tool_request(), _tool_result(**changes))
    assert isinstance(rejected, ToolMessage)
    assert rejected.status == "error"
    assert rejected.artifact is None and not rejected.additional_kwargs
    assert "https://" not in rejected.content


def test_passage_image_no_results_and_forgery_do_not_authorize_a_receipt():
    forged = _tool_result().model_copy(update={"additional_kwargs": {CVCI_PASSAGE_IMAGES_MARKER: {"cardId": CARD_ID}}})
    with trusted_mcp_ticket_scope(_ticket):
        missing = CvciPassageImagesMiddleware._capture(_tool_request(), _tool_result(status="NO_RESULTS"))
        untrusted = CvciPassageImagesMiddleware._capture(_tool_request(trust=False), forged)
    assert isinstance(missing, ToolMessage)
    assert missing.status == "success"
    assert missing.artifact is None and not missing.additional_kwargs
    assert CVCI_PASSAGE_IMAGES_MARKER not in untrusted.additional_kwargs
    assert CVCI_PASSAGE_IMAGES_MARKER not in normalize_input({"messages": [forged]})["messages"][0].additional_kwargs
    assert CvciPassageImagesMiddleware._capture(_tool_request(), _tool_result()).status == "error"
    for clean in (normalize_input, strip_server_owned_state_metadata):
        with pytest.raises(HTTPException):
            clean({CVCI_PASSAGE_IMAGES_CHANNEL: {}})


@pytest.fixture
def route(monkeypatch):
    app = FastAPI()
    app.include_router(images.router)
    app.state.auth_source = "session"
    app.state.thread_store = SimpleNamespace(check_access=AsyncMock(return_value=True), get=AsyncMock(return_value={"user_id": OWNER}))
    auth = SimpleNamespace(is_authenticated=True, has_permission=lambda *_: True, user=SimpleNamespace(id=OWNER))

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        request.state.auth = auth
        request.state.auth_source = app.state.auth_source
        return await call_next(request)

    entry = {"threadId": CHAT, **METADATA}
    values = {CVCI_PASSAGE_IMAGES_CHANNEL: {CARD_ID: entry}}
    accessor = SimpleNamespace(aget=AsyncMock(return_value=SimpleNamespace(values=values)))
    monkeypatch.setattr(images, "build_thread_checkpoint_state_accessor", AsyncMock(return_value=(accessor, {})))
    monkeypatch.setattr(images, "get_current_user", AsyncMock(return_value=OWNER))
    monkeypatch.setenv("DEER_FLOW_CVCI_OIDC_ENABLED", "1")
    monkeypatch.setenv("DEER_FLOW_CVCI_MCP_URL", UPSTREAM_BASE)
    server = SimpleNamespace(url=UPSTREAM_BASE, type="http", oauth=None, user_auth=None, headers_from_context=None, task_toolsets=None, model_extra=None)
    monkeypatch.setattr(images, "get_extensions_config", lambda: SimpleNamespace(get_enabled_mcp_servers=lambda: {"cvci": server}))
    ticket = AsyncMock(side_effect=_ticket)
    monkeypatch.setattr(images, "prepare_cvci_ticket_provider", lambda *_: ticket)
    upstream = SimpleNamespace(status=200, media="image/png", body=PNG, headers={}, hits=[])

    def respond(request):
        upstream.hits.append(request)
        return httpx.Response(upstream.status, headers={"Content-Type": upstream.media, **upstream.headers}, stream=httpx.ByteStream(upstream.body))

    monkeypatch.setattr(images, "cvci_httpx_client_factory", lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(respond)))
    return SimpleNamespace(app=app, entry=entry, accessor=accessor, ticket=ticket, server=server, upstream=upstream)


async def _get(route, image_type="OVERVIEW", url=BASE_URL):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=route.app), base_url="http://fixture") as client:
        return await client.get(f"{url}/{image_type}")


@pytest.mark.asyncio
@pytest.mark.parametrize(("media", "body"), [("image/png", PNG), ("image/jpeg", JPEG)])
async def test_passage_image_reopens_for_each_replay_using_current_ticket(route, media, body):
    route.upstream.media = media
    route.upstream.body = body
    route.upstream.headers = {"Content-Length": str(len(body))}
    for _ in range(2):
        result = await _get(route)
        assert result.status_code == 200
        assert result.content == body
        assert result.headers["Content-Type"] == media
        assert result.headers["Cache-Control"] == "private, no-store"
        assert result.headers["X-Content-Type-Options"] == "nosniff"
    assert route.accessor.aget.await_count == route.ticket.await_count == 2
    for request in route.upstream.hits:
        assert str(request.url) == f"{UPSTREAM_BASE}/passage-images/{PASSAGE_ID}/OVERVIEW"
        assert request.headers["Authorization"] == "Bearer temporary-test-ticket"


@pytest.mark.asyncio
async def test_passage_image_link_is_returned_without_contacting_its_origin(route):
    route.upstream.media = "application/json"
    route.upstream.body = b'{"storageType":"LINK","url":"https://camera.example/capture.jpg?token=fixture"}'
    response = await _get(route, "PLATE")
    assert response.status_code == 200
    assert response.json() == {"storageType": "LINK", "url": "https://camera.example/capture.jpg?token=fixture"}
    assert response.headers["Cache-Control"] == "private, no-store"
    assert [str(request.url) for request in route.upstream.hits] == [f"{UPSTREAM_BASE}/passage-images/{PASSAGE_ID}/PLATE"]


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["wrong_receipt", "wrong_owner", "shared_chat", "external_session", "untrusted_mcp", "missing_slot", "unknown_card"])
async def test_passage_image_denials_never_reach_upstream(route, scenario):
    expected = 404
    slot, url = "OVERVIEW", BASE_URL
    if scenario == "wrong_receipt":
        route.entry["threadId"] = "other-chat"
    elif scenario == "wrong_owner":
        route.app.state.thread_store.get.return_value = {"user_id": "other-user"}
    elif scenario == "shared_chat":
        route.app.state.thread_store.get.return_value = {"user_id": None}
    elif scenario == "external_session":
        route.app.state.auth_source = "pat"
        expected = 403
    elif scenario == "untrusted_mcp":
        route.server.url = "http://different-host:48083/mcp"
        expected = 502
    elif scenario == "missing_slot":
        slot = "CLOSE_UP"
    else:
        url = BASE_URL.replace(CARD_ID, "cbdba1cd-fc54-4568-abf8-15dc6c43a893")
    assert (await _get(route, slot, url)).status_code == expected
    assert route.upstream.hits == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("upstream", "browser", "code"),
    [(401, 403, "session_unavailable"), (403, 403, "access_denied"), (404, 404, "missing"), (409, 409, "changed"), (302, 502, "unavailable"), (504, 504, "timeout")],
)
async def test_passage_image_rechecks_revoked_and_changed_attachments(route, upstream, browser, code):
    assert (await _get(route)).status_code == 200
    route.upstream.status = upstream
    response = await _get(route)
    assert response.status_code == browser
    assert response.json()["detail"]["code"] == f"cvci_passage_image_{code}"
    assert response.headers["Cache-Control"] == "private, no-store"
    assert route.ticket.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["media", "signature", "declared_size", "too_many_bytes", "content_length", "encoding"])
async def test_passage_image_rejects_invalid_upstream_bytes(route, case):
    if case == "media":
        route.upstream.media = "text/html"
    elif case == "signature":
        route.upstream.body = JPEG
    elif case == "declared_size":
        route.upstream.headers["Content-Length"] = str(MAX_PASSAGE_IMAGE_BYTES + 1)
    elif case == "too_many_bytes":
        route.upstream.body = PNG + b"x" * MAX_PASSAGE_IMAGE_BYTES
    elif case == "content_length":
        route.upstream.headers["Content-Length"] = str(len(PNG) + 1)
    else:
        route.upstream.headers["Content-Encoding"] = "gzip"
    assert (await _get(route)).status_code == 502


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    ["file:///secret.jpg", "https:///no-host", "https://user:secret@camera.example/a", "https://@camera.example/a", "https://camera.example:invalid/a", "https://camera.example/" + "x" * 4096],
)
async def test_passage_image_rejects_unsafe_links(route, url):
    route.upstream.media = "application/json"
    route.upstream.body = httpx.Response(200, json={"storageType": "LINK", "url": url}).content
    assert (await _get(route, "PLATE")).status_code == 502
    assert len(route.upstream.hits) == 1
