"""Passage cards authorize explicit playback separately from model queries."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from deerflow_extension_cvci_passage_video.middleware import MARKER, QUERY, RECEIPTS, PassageVideoCards
from fastapi import FastAPI, HTTPException, Request
from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool

from app.gateway.routers import cvci_passage_video as video
from app.gateway.services import normalize_input, strip_server_owned_state_metadata
from deerflow.config.extensions_config import ExtensionsConfig
from deerflow.mcp.tools import _RawServerDiscovery, _wrap_discovered_server_tools
from deerflow.mcp.trusted_auth import cvci_httpx_client_factory
from deerflow.runtime.serialization import serialize_channel_values


@pytest.mark.parametrize("server,domain,pinned", [("cvci", "deployment", True), ("other", "deployment", True), ("cvci", "personal", True), ("cvci", "deployment", False)])
def test_only_deployment_owned_authenticated_tools_get_card_provenance(server, domain, pinned):
    key = "deerflow_delegated_mcp_tool"
    tool = StructuredTool.from_function(lambda: "fixture", name=f"{server}_{QUERY}", description="fixture", metadata={key: {"server": "cvci", "tool": QUERY}})
    connection = {"transport": "streamable_http", "url": "http://fixture.invalid/mcp"}
    if pinned:
        connection["httpx_client_factory"] = cvci_httpx_client_factory
    wrapped = _wrap_discovered_server_tools(
        ExtensionsConfig(), server, connection, _RawServerDiscovery([tool], []), tool_name_prefix=True, session_init_timeout=None, pool=None, binding=None, ownership_domain=domain, connection_scope=domain
    )
    metadata = wrapped.tools[0].metadata
    if server == "cvci" and domain == "deployment" and pinned:
        assert metadata[key] == {"server": "cvci", "tool": QUERY}
    else:
        assert key not in metadata


def test_external_callers_cannot_forge_card_receipts_or_message_markers():
    forged = ToolMessage("fixture", tool_call_id="test", additional_kwargs={MARKER: {"version": 1}})
    for clean in (normalize_input, strip_server_owned_state_metadata):
        with pytest.raises(HTTPException):
            clean({RECEIPTS: {}})
        with pytest.raises(HTTPException):
            clean({"private_tool_card_custom": {}})
        assert MARKER not in clean({"messages": [forged]})["messages"][0].additional_kwargs


CARD = "1a48c583-fc66-419a-99c1-7de189e47927"
CHAT = "passage-test"
OWNER = "owner"
BASE = "http://cvci-mcp:48083/mcp"
TIME = "2026-12-11T01:00:00Z"


def test_trusted_query_creates_private_receipts_without_urls():
    metadata = {"deerflow_delegated_mcp_tool": {"server": "cvci", "tool": QUERY}}
    request = SimpleNamespace(tool=SimpleNamespace(metadata=metadata), tool_call={"args": {}}, runtime=SimpleNamespace(config={"configurable": {"thread_id": CHAT}}))
    row = {"passageId": "9223372036854775807", "occurredAt": TIME, "plate": "测试车", "sourcePlaceName": "测试地点"}
    page = {"items": [row], "total": 1, "pageNo": 1, "pageSize": 20, "hasMore": False, "from": TIME, "until": "2026-12-12T01:00:00Z"}
    result = ToolMessage("untrusted upstream text https://example.invalid/?token=secret", tool_call_id="call", artifact={"structured_content": {"schemaVersion": 1, "status": "OK", "data": page}})
    update = PassageVideoCards.capture(request, result).update
    message = update["messages"][0]
    assert "token=" not in str(update) and "secret" not in str(update)
    marker = message.additional_kwargs[MARKER]
    card = marker["payload"]["items"][0]["cardId"]
    assert update[RECEIPTS][card] == {"namespace": "cvci-passage-video", "threadId": CHAT, "passageId": row["passageId"]}
    assert RECEIPTS not in serialize_channel_values(update)
    metadata.clear()
    assert MARKER not in PassageVideoCards.capture(request, message).additional_kwargs
    metadata["deerflow_delegated_mcp_tool"] = {"server": "cvci", "tool": QUERY}
    page["items"][0]["playbackUrl"] = "http://example.invalid/?token=secret"
    invalid = PassageVideoCards.capture(request, result)
    assert MARKER not in invalid.additional_kwargs and invalid.artifact is None
    assert "无效" in invalid.content


@pytest.mark.asyncio
async def test_click_rechecks_receipt_viewer_owner_and_authorization(monkeypatch):
    app = FastAPI()
    app.include_router(video.router)
    store = SimpleNamespace(check_access=AsyncMock(return_value=True), get=AsyncMock(return_value={"user_id": OWNER}))
    app.state.thread_store = store
    auth = SimpleNamespace(is_authenticated=True, has_permission=lambda *_: True, user=SimpleNamespace(id=OWNER))

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        request.state.auth, request.state.auth_source = auth, "session"
        return await call_next(request)

    state = {RECEIPTS: {CARD: {"namespace": "cvci-passage-video", "threadId": CHAT, "passageId": "42"}}}
    accessor = SimpleNamespace(aget=AsyncMock(return_value=SimpleNamespace(values=state)))
    monkeypatch.setattr(video, "build_thread_checkpoint_state_accessor", AsyncMock(return_value=(accessor, {})))
    monkeypatch.setattr(video, "get_current_user", AsyncMock(return_value=OWNER))
    monkeypatch.setenv("DEER_FLOW_CVCI_OIDC_ENABLED", "1")
    monkeypatch.setenv("DEER_FLOW_CVCI_MCP_URL", BASE)
    server = SimpleNamespace(url=BASE, type="http", oauth=None, user_auth=None, headers_from_context=None, task_toolsets=None, model_extra=None)
    monkeypatch.setattr(video, "get_extensions_config", lambda: SimpleNamespace(get_enabled_mcp_servers=lambda: {"cvci": server}))
    acquire = AsyncMock(return_value="fixture-ticket")
    monkeypatch.setattr(video, "prepare_cvci_ticket_provider", lambda *_: acquire)
    status = 200
    session = {
        "passageId": "42",
        "captureTime": TIME,
        "startTime": TIME,
        "endTime": TIME,
        "expiresAt": TIME,
        "channelCode": "video-channel",
        "channelName": "视频设备",
        "segments": [{"startTime": TIME, "endTime": TIME, "durationSeconds": 40, "playbackUrl": "http://media.invalid/vod/device/fixture.m3u8?token=fixture"}],
        "missingRanges": [],
    }

    def upstream(request):
        assert str(request.url) == f"{BASE}/passage-video/42"
        assert request.method == "POST" and request.headers["Authorization"] == "Bearer fixture-ticket"
        return httpx.Response(status, json=session if status == 200 else {"code": "ACCESS_DENIED", "message": "must never leak"})

    monkeypatch.setattr(video, "cvci_httpx_client_factory", lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(upstream)))
    url = f"/api/threads/{CHAT}/passage-videos/{CARD}"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as client:
        assert (await client.post(url)).status_code == 403
        headers = {"X-Deerflow-Plugin-Viewer": OWNER}
        first = await client.post(url, headers=headers)
        assert first.status_code == 200 and first.headers["cache-control"] == "private, no-store"
        assert first.json()["segments"][0]["durationSeconds"] == 40
        status = 403
        denied = await client.post(url, headers=headers)
        assert denied.status_code == 403 and "must never leak" not in denied.text
        state[RECEIPTS][CARD]["threadId"] = "other-thread"
        assert (await client.post(url, headers=headers)).status_code == 404
        state[RECEIPTS][CARD]["threadId"] = CHAT
        store.get.return_value = {"user_id": "another-user"}
        assert (await client.post(url, headers=headers)).status_code == 404
        assert acquire.await_count == 2
