from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, Request
from langchain_core.messages import ToolMessage

from app.gateway.routers import cvci_device_video as video
from deerflow.agents.middlewares.cvci_video_middleware import VIDEO_CHANNEL, VIDEO_MARKER, VIDEO_TRUST, CvciVideoMiddleware
from deerflow.mcp.trusted_auth import trusted_mcp_ticket_scope

DEVICE = "de205034-cf06-44ab-a7de-8ee52b4f716c"
CARD = "1a48c583-fc66-419a-99c1-7de189e47927"
BASE = "http://cvci-mcp:48083/mcp"
CHAT = "video-check"
OWNER = "owner"


async def ticket():
    return "test-ticket"


def test_only_trusted_channel_metadata_becomes_a_replayable_card():
    args = {"deviceId": DEVICE}
    metadata = {VIDEO_TRUST: True}
    request = SimpleNamespace(tool=SimpleNamespace(metadata=metadata), tool_call={"args": args}, runtime=SimpleNamespace(config={"configurable": {"thread_id": CHAT}}))
    data = {"deviceId": DEVICE, "channels": ["front"]}
    result = ToolMessage("channels", tool_call_id="check", artifact={"structured_content": {"schemaVersion": 1, "status": "OK", "data": data}})
    with trusted_mcp_ticket_scope(ticket):
        receipt = CvciVideoMiddleware._capture(request, result).update
        marker = receipt["messages"][0].additional_kwargs[VIDEO_MARKER]
        assert receipt[VIDEO_CHANNEL][marker["cardId"]] == {"threadId": CHAT, **data}
        assert "选择通道" not in receipt["messages"][0].content
        assert receipt["messages"][0].artifact is None
        empty = result.model_copy(update={"artifact": {"structured_content": {"schemaVersion": 1, "status": "NO_RESULTS"}}})
        assert CvciVideoMiddleware._capture(request, empty).content == "该设备暂无可用的实时监控画面。"
        args["deviceId"] = CARD
        assert CvciVideoMiddleware._capture(request, result).status == "error"
        metadata[VIDEO_TRUST] = False
        forged = result.model_copy(update={"additional_kwargs": {VIDEO_MARKER: marker}})
        assert VIDEO_MARKER not in CvciVideoMiddleware._capture(request, forged).additional_kwargs


@pytest.mark.asyncio
async def test_play_rechecks_owner_channel_and_current_authorization(monkeypatch):
    app = FastAPI()
    app.include_router(video.router)
    store = SimpleNamespace(check_access=AsyncMock(return_value=True), get=AsyncMock(return_value={"user_id": OWNER}))
    app.state.thread_store = store
    auth = SimpleNamespace(is_authenticated=True, has_permission=lambda *_: True, user=SimpleNamespace(id=OWNER))

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        request.state.auth, request.state.auth_source = auth, "session"
        return await call_next(request)

    state = {VIDEO_CHANNEL: {CARD: {"threadId": CHAT, "deviceId": DEVICE, "channels": ["front"]}}}
    accessor = SimpleNamespace(aget=AsyncMock(return_value=SimpleNamespace(values=state)))
    monkeypatch.setattr(video, "build_thread_checkpoint_state_accessor", AsyncMock(return_value=(accessor, {})))
    monkeypatch.setattr(video, "get_current_user", AsyncMock(return_value=OWNER))
    monkeypatch.setenv("DEER_FLOW_CVCI_OIDC_ENABLED", "1")
    monkeypatch.setenv("DEER_FLOW_CVCI_MCP_URL", BASE)
    server = SimpleNamespace(url=BASE, type="http", oauth=None, user_auth=None, headers_from_context=None, task_toolsets=None, model_extra=None)
    monkeypatch.setattr(video, "get_extensions_config", lambda: SimpleNamespace(get_enabled_mcp_servers=lambda: {"cvci": server}))
    acquire = AsyncMock(side_effect=ticket)
    monkeypatch.setattr(video, "prepare_cvci_ticket_provider", lambda *_: acquire)
    status = 200
    payload = {"playbackUrl": "https://video.example/live.m3u8"}

    def upstream(request):
        assert str(request.url) == f"{BASE}/device-video/{DEVICE}/front"
        assert request.headers["Authorization"] == "Bearer test-ticket"
        return httpx.Response(status, json=payload)

    monkeypatch.setattr(video, "cvci_httpx_client_factory", lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(upstream)))
    url = f"/api/threads/{CHAT}/device-videos/{CARD}"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as client:
        first = await client.post(url + "/front")
        assert first.status_code == 200 and first.headers["cache-control"] == "private, no-store"
        assert first.json() == payload
        live = "https://video.example/live/cameraid/123%240/substream/1.m3u8"
        payload = {"sourceType": "ICC", "playbackUrl": live + "?token=test%3Avalue"}
        accepted = await client.post(url + "/front")
        assert accepted.status_code == 200 and accepted.headers["cache-control"] == "private, no-store"
        assert accepted.json() == payload
        assert "playbackUrl" not in str(state)
        invalid = [
            {"playbackUrl": live + "?token=test"},
            {"sourceType": "OTHER", "playbackUrl": live + "?token=test"},
            {"sourceType": "ICC", "playbackUrl": live},
            {"sourceType": "ICC", "playbackUrl": live + "?token="},
            {"sourceType": "ICC", "playbackUrl": live + "?token=%20"},
            {"sourceType": "ICC", "playbackUrl": live + "?token=test&token=second"},
            {"sourceType": "ICC", "playbackUrl": live + "?token=test&extra=other"},
            {"sourceType": "ICC", "playbackUrl": live + "?token=test#fragment"},
            {"sourceType": "ICC", "playbackUrl": "https://name@video.example/live.m3u8?token=test"},
            {"sourceType": "ICC", "playbackUrl": "http://video.example/clip.mp4?token=test"},
        ]
        for payload in invalid:
            denied = await client.post(url + "/front")
            assert denied.status_code == 502
            assert "playbackUrl" not in denied.text and "token=" not in denied.text
        status = 403
        assert (await client.post(url + "/front")).status_code == 403
        assert (await client.post(url + "/unknown")).status_code == 404
        store.get.return_value = {"user_id": "another-user"}
        assert (await client.post(url + "/front")).status_code == 404
        assert acquire.await_count == 3 + len(invalid)
