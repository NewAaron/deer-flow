from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.types import Command

from app.gateway.routers import cvci_permit_originals as originals
from app.gateway.services import normalize_input, strip_server_owned_state_metadata
from deerflow.agents.cvci_maps import CVCI_TRAJECTORY_TOOL, CVCI_TRAJECTORY_TRUST_TAG
from deerflow.agents.cvci_permit_originals import (
    CVCI_PERMIT_ORIGINAL_CHANNEL,
    CVCI_PERMIT_ORIGINAL_MARKER,
    CVCI_PERMIT_ORIGINAL_TOOL,
    CVCI_PERMIT_ORIGINAL_TRUST_TAG,
    MAX_PERMIT_ORIGINAL_BYTES,
)
from deerflow.agents.middlewares.cvci_permit_original_middleware import CvciPermitOriginalMiddleware
from deerflow.config.extensions_config import ExtensionsConfig
from deerflow.mcp.tools import _RawServerDiscovery, _wrap_discovered_server_tools
from deerflow.mcp.trusted_auth import cvci_httpx_client_factory, trusted_mcp_ticket_scope
from deerflow.runtime.serialization import serialize

OWNER = "permit-owner"
CHAT = "permit-chat"
DOCUMENT_ID = "f1ce73ef-8aed-4516-9262-3a519cdafd50"
PERMIT_ID = "d1867b27-b03d-41f7-948e-02387b809456"
FILE_ID = "5354ead9-9ebf-462f-9383-824b6ca1085a"
BINARY = b"%PDF-1.7\nfixture\x00\x01"
URL = f"/api/threads/{CHAT}/permit-originals/{DOCUMENT_ID}"
METADATA = {"permitKind": "TRANSPORT", "permitId": PERMIT_ID, "permitCode": "清运0123", "fileId": FILE_ID, "filename": "核准原件.pdf", "mediaType": "application/pdf", "sizeBytes": len(BINARY)}


def _tool_request():
    return SimpleNamespace(
        tool=SimpleNamespace(metadata={CVCI_PERMIT_ORIGINAL_TRUST_TAG: True}),
        tool_call={"args": {"subject": {"kind": "PERMIT", "permitKind": METADATA["permitKind"], "id": PERMIT_ID}}},
        runtime=SimpleNamespace(config={"configurable": {"thread_id": CHAT}}),
    )


def _tool_result(status="OK", **metadata):
    return ToolMessage(content="Original metadata", tool_call_id="permit-call", artifact={"structured_content": {"schemaVersion": 1, "status": status, "data": {**METADATA, **metadata}}})


async def _ticket():
    return "temporary-test-ticket"


@pytest.mark.parametrize(
    ("server_name", "domain", "pinned", "tool_name", "recognized"),
    [
        ("other", "deployment", False, CVCI_PERMIT_ORIGINAL_TOOL, None),
        ("cvci", "personal", True, CVCI_PERMIT_ORIGINAL_TOOL, None),
        ("cvci", "deployment", False, CVCI_PERMIT_ORIGINAL_TOOL, None),
        ("cvci", "deployment", True, "unrelated", None),
        ("cvci", "deployment", True, CVCI_PERMIT_ORIGINAL_TOOL, CVCI_PERMIT_ORIGINAL_TRUST_TAG),
        ("cvci", "deployment", True, CVCI_TRAJECTORY_TOOL, CVCI_TRAJECTORY_TRUST_TAG),
    ],
)
def test_discovery_strips_remote_trust_annotations_before_host_stamping(server_name, domain, pinned, tool_name, recognized):
    tags = {CVCI_PERMIT_ORIGINAL_TRUST_TAG, CVCI_TRAJECTORY_TRUST_TAG}
    tool = StructuredTool.from_function(lambda: "fixture", name=f"{server_name}_{tool_name}", description="Remote fixture", metadata=dict.fromkeys(tags, True))
    connection = {"transport": "streamable_http", "url": "http://fixture/mcp"}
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
    assert tags.intersection(discovered.tools[0].metadata) == ({recognized} if recognized else set())


def test_card_is_captured_from_trusted_scoped_tool_and_public_state_has_no_file_id():
    middleware = CvciPermitOriginalMiddleware()
    request = _tool_request()
    result = _tool_result()
    assert middleware._capture(request, result) is result
    with trusted_mcp_ticket_scope(_ticket):
        command = middleware._capture(request, result)
        request.tool.metadata = {}
        assert middleware._capture(request, result) is result

    assert isinstance(command, Command)
    message = command.update["messages"][0]
    reference = message.additional_kwargs[CVCI_PERMIT_ORIGINAL_MARKER]
    assert message.name == CVCI_PERMIT_ORIGINAL_TOOL
    assert message.tool_call_id == "permit-call"
    assert message.artifact is None
    assert reference == {
        "version": 1,
        "documentId": reference["documentId"],
        "permitKind": "TRANSPORT",
        "permitCode": "清运0123",
        "filename": "核准原件.pdf",
        "mediaType": "application/pdf",
        "sizeBytes": len(BINARY),
    }
    assert command.update[CVCI_PERMIT_ORIGINAL_CHANNEL][reference["documentId"]] == {"threadId": CHAT, **METADATA}
    public = serialize(command.update, mode="values")
    assert CVCI_PERMIT_ORIGINAL_CHANNEL not in public
    assert public["messages"][0]["additional_kwargs"][CVCI_PERMIT_ORIGINAL_MARKER] == reference
    assert CVCI_PERMIT_ORIGINAL_CHANNEL not in serialize({"tools": command.update}, mode="updates")["tools"]


@pytest.mark.parametrize("changes", [{"fileId": "fake"}, {"permitKind": "DISPOSAL"}, {"filename": "../permit.pdf"}, {"mediaType": "text/html"}, {"sizeBytes": MAX_PERMIT_ORIGINAL_BYTES + 1}])
def test_malformed_or_unrelated_results_do_not_authorize_an_original(changes):
    with trusted_mcp_ticket_scope(_ticket):
        result = CvciPermitOriginalMiddleware._capture(_tool_request(), _tool_result(**changes))
    assert isinstance(result, ToolMessage)
    assert result.status == "error"
    assert result.artifact is None
    assert CVCI_PERMIT_ORIGINAL_MARKER not in result.additional_kwargs


def test_missing_original_and_user_supplied_receipts_cannot_make_card():
    missing = _tool_result(status="NO_RESULTS")
    with trusted_mcp_ticket_scope(_ticket):
        assert CvciPermitOriginalMiddleware._capture(_tool_request(), missing) is missing
    forged = ToolMessage(content="fake", tool_call_id="fake", additional_kwargs={CVCI_PERMIT_ORIGINAL_MARKER: {"version": 1, "documentId": DOCUMENT_ID}})
    assert CVCI_PERMIT_ORIGINAL_MARKER not in normalize_input({"messages": [forged]})["messages"][0].additional_kwargs
    for clean in (normalize_input, strip_server_owned_state_metadata):
        with pytest.raises(HTTPException):
            clean({CVCI_PERMIT_ORIGINAL_CHANNEL: {}})


@pytest.fixture
def route(monkeypatch):
    app = FastAPI()
    app.include_router(originals.router)
    app.state.auth_source = "session"
    app.state.thread_store = SimpleNamespace(check_access=AsyncMock(return_value=True), get=AsyncMock(return_value={"user_id": OWNER}))
    auth = SimpleNamespace(is_authenticated=True, has_permission=lambda *_: True, user=SimpleNamespace(id=OWNER))

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        request.state.auth = auth
        request.state.auth_source = app.state.auth_source
        return await call_next(request)

    entry = {"threadId": CHAT, **METADATA}
    values = {CVCI_PERMIT_ORIGINAL_CHANNEL: {DOCUMENT_ID: entry}}
    accessor = SimpleNamespace(aget=AsyncMock(return_value=SimpleNamespace(values=values)))
    monkeypatch.setattr(originals, "build_thread_checkpoint_state_accessor", AsyncMock(return_value=(accessor, {})))
    monkeypatch.setattr(originals, "get_current_user", AsyncMock(return_value=OWNER))
    monkeypatch.setenv("DEER_FLOW_CVCI_OIDC_ENABLED", "1")
    monkeypatch.setenv("DEER_FLOW_CVCI_MCP_URL", "http://cvci-mcp:48083/mcp")
    server = SimpleNamespace(url="http://cvci-mcp:48083/mcp", type="http", oauth=None, user_auth=None, headers_from_context=None, task_toolsets=None, model_extra=None)
    monkeypatch.setattr(originals, "get_extensions_config", lambda: SimpleNamespace(get_enabled_mcp_servers=lambda: {"cvci": server}))
    ticket = AsyncMock(side_effect=_ticket)
    monkeypatch.setattr(originals, "prepare_cvci_ticket_provider", lambda *_: ticket)
    upstream = SimpleNamespace(status=200, media=METADATA["mediaType"], body=BINARY, hits=[])

    def respond(request):
        upstream.hits.append(request)
        return httpx.Response(upstream.status, headers={"Content-Type": upstream.media}, stream=httpx.ByteStream(upstream.body))

    monkeypatch.setattr(originals, "cvci_httpx_client_factory", lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(respond)))
    return SimpleNamespace(app=app, entry=entry, ticket=ticket, server=server, upstream=upstream)


async def _get(route, url=URL):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=route.app), base_url="http://fixture") as client:
        return await client.get(url)


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "mime", "body"), [("TRANSPORT", "application/pdf", BINARY), ("DISPOSAL", "image/png", b"\x89PNG\r\n\x1a\nfixture"), ("DISPOSAL", "image/jpeg", b"\xff\xd8\xfffixture")])
async def test_preview_and_download_are_independently_reauthorized_and_preserve_bytes(route, kind, mime, body):
    route.entry.update(permitKind=kind, mediaType=mime, sizeBytes=len(body))
    route.upstream.media = mime
    route.upstream.body = body
    for disposition, url in [("inline", URL), ("attachment", f"{URL}?download=true&fileId=other")]:
        result = await _get(route, url)
        assert result.status_code == 200
        assert result.content == body
        assert result.headers["Content-Type"] == mime
        assert result.headers["Content-Disposition"].startswith(f"{disposition}; filename*=UTF-8''")
        assert result.headers["Cache-Control"] == "private, no-store"
        assert result.headers["X-Content-Type-Options"] == "nosniff"
    assert route.ticket.await_count == 2
    for request in route.upstream.hits:
        assert str(request.url) == f"http://cvci-mcp:48083/mcp/permit-originals/{kind}/{PERMIT_ID}/{FILE_ID}"
        assert request.headers["Authorization"] == "Bearer temporary-test-ticket"


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["wrong_receipt", "wrong_owner", "shared_chat", "external_session", "untrusted_mcp"])
async def test_refusal_never_reaches_binary_endpoint(route, scenario):
    expected = 404
    if scenario == "wrong_receipt":
        route.entry["threadId"] = "other-chat"
    elif scenario == "wrong_owner":
        route.app.state.thread_store.get.return_value = {"user_id": "other-user"}
    elif scenario == "shared_chat":
        route.app.state.thread_store.get.return_value = {"user_id": None}
    elif scenario == "external_session":
        route.app.state.auth_source = "pat"
        expected = 403
    else:
        route.server.url = "http://different-host:48083/mcp"
        expected = 502
    assert (await _get(route)).status_code == expected
    assert route.upstream.hits == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("upstream", "browser", "code"), [(401, 403, "session_unavailable"), (403, 403, "access_denied"), (404, 409, "changed"), (302, 502, "unavailable"), (504, 504, "timeout")])
async def test_refetch_after_revocation_or_replacement_is_not_served_from_cache(route, upstream, browser, code):
    assert (await _get(route)).status_code == 200
    route.upstream.status = upstream
    response = await _get(route)
    assert response.status_code == browser
    assert response.json()["detail"]["code"] == f"cvci_permit_original_{code}"
    assert response.headers["Cache-Control"] == "private, no-store"
    assert route.ticket.await_count == 2


@pytest.mark.asyncio
async def test_rejects_mismatched_type_and_byte_length(route):
    route.upstream.media = "text/html"
    assert (await _get(route)).status_code == 502
    route.upstream.media = METADATA["mediaType"]
    for body in (BINARY[:-1], BINARY + b"x"):
        route.upstream.body = body
        assert (await _get(route)).status_code == 502
