"""Authenticated passage downloads stay outside tools and return bounded files."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request

from app.gateway.routers import cvci_passage_video as video

CARD = "1a48c583-fc66-419a-99c1-7de189e47927"
BASE = "http://cvci-mcp:48083/mcp"
URL = f"/api/threads/download-test/passage-video-downloads/{CARD}"
SELECTION = {"segmentIndex": 0, "expectedStartTime": "2026-12-11T05:40:42Z", "expectedEndTime": "2026-12-11T05:41:22Z"}
HEADERS = {"X-Deerflow-Plugin-Viewer": "owner"}
MP4 = b"\x00\x00\x00\x0cftypmp42"


class Chunks(httpx.AsyncByteStream):
    def __init__(self, *chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


@pytest.fixture
def download_route(monkeypatch):
    app = FastAPI()
    app.include_router(video.router)
    store = SimpleNamespace(check_access=AsyncMock(return_value=True), get=AsyncMock(return_value={"user_id": "owner"}))
    app.state.thread_store = store
    app.state.auth_source = "session"
    auth = SimpleNamespace(is_authenticated=True, has_permission=lambda *_: True, user=SimpleNamespace(id="owner"))

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        request.state.auth, request.state.auth_source = auth, app.state.auth_source
        return await call_next(request)

    receipts = {CARD: {"namespace": "cvci-passage-video", "threadId": "download-test", "passageId": "42"}}
    accessor = SimpleNamespace(aget=AsyncMock(return_value=SimpleNamespace(values={"private_tool_card_receipts": receipts})))
    monkeypatch.setattr(video, "build_thread_checkpoint_state_accessor", AsyncMock(return_value=(accessor, {})))
    monkeypatch.setattr(video, "get_current_user", AsyncMock(return_value="owner"))
    monkeypatch.setenv("DEER_FLOW_CVCI_OIDC_ENABLED", "1")
    monkeypatch.setenv("DEER_FLOW_CVCI_MCP_URL", BASE)
    server = SimpleNamespace(url=BASE, type="http", oauth=None, user_auth=None, headers_from_context=None, task_toolsets=None, model_extra=None)
    monkeypatch.setattr(video, "get_extensions_config", lambda: SimpleNamespace(get_enabled_mcp_servers=lambda: {"cvci": server}))
    acquire = AsyncMock(return_value="fixture-ticket")
    monkeypatch.setattr(video, "prepare_cvci_ticket_provider", lambda *_: acquire)
    fixture = SimpleNamespace(app=app, store=store, acquire=acquire, receipts=receipts, status=200, body=MP4, headers={"Content-Type": "video/mp4", "Content-Length": str(len(MP4))}, observed=[])

    def upstream(request):
        fixture.observed.append(request)
        assert str(request.url) == f"{BASE}/passage-video/42/download"
        assert request.headers["Authorization"] == "Bearer fixture-ticket"
        assert json.loads(request.content) == SELECTION
        return httpx.Response(fixture.status, headers=fixture.headers, stream=Chunks(fixture.body))

    monkeypatch.setattr(video, "cvci_httpx_client_factory", lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(upstream)))
    return fixture


@pytest.mark.asyncio
async def test_mp4_requires_current_viewer_thread_receipt_and_session(download_route):
    f = download_route
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://fixture") as client:
        assert (await client.post(URL, json=SELECTION)).status_code == 403
        result = await client.post(URL, json=SELECTION, headers=HEADERS)
        assert result.status_code == 200 and result.content == MP4
        assert result.headers["content-type"] == "video/mp4" and result.headers["cache-control"] == "private, no-store"
        assert result.headers["content-disposition"] == 'attachment; filename="passage-42-segment-1.mp4"'
        f.receipts[CARD]["threadId"] = "another-thread"
        assert (await client.post(URL, json=SELECTION, headers=HEADERS)).status_code == 404
        f.receipts[CARD]["threadId"] = "download-test"
        f.store.get.return_value = {"user_id": "another-user"}
        assert (await client.post(URL, json=SELECTION, headers=HEADERS)).status_code == 404
        f.store.get.return_value = {"user_id": "owner"}
        f.app.state.auth_source = "external"
        assert (await client.post(URL, json=SELECTION, headers=HEADERS)).status_code == 403
    assert f.acquire.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status,code", [(200, "ICC_DOWNLOAD_INVALID"), (403, "ACCESS_DENIED"), (409, "ICC_DOWNLOAD_CHANGED"), (413, "ICC_DOWNLOAD_TOO_LARGE"), (504, "UPSTREAM_TIMEOUT")])
async def test_json_errors_are_never_saved_as_mp4(download_route, status, code):
    f = download_route
    f.status = status
    f.body = json.dumps({"code": code, "message": "http://private.invalid/?token=secret"}).encode()
    f.headers = {"Content-Type": "application/json"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://fixture") as client:
        result = await client.post(URL, json=SELECTION, headers=HEADERS)
    assert result.status_code == (502 if status == 200 else status)
    assert result.json()["detail"]["code"] == code
    assert "secret" not in result.text and "content-disposition" not in result.headers


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [{"segmentIndex": -1}, {"segmentIndex": 0.5}, {"expectedStartTime": "2026-12-11T05:40:42"}, {"expectedEndTime": "2026-12-11T05:42:22Z"}, {"url": "https://example.invalid"}])
async def test_invalid_selection_is_rejected_without_contacting_mcp(download_route, changes):
    f = download_route
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://fixture") as client:
        assert (await client.post(URL, json={**SELECTION, **changes}, headers=HEADERS)).status_code == 422
    assert not f.observed


@pytest.mark.asyncio
async def test_declared_oversize_and_truncated_files_are_rejected(download_route):
    f = download_route
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=f.app), base_url="http://fixture") as client:
        f.headers["Content-Length"] = str(64 * 1024 * 1024 + 1)
        result = await client.post(URL, json=SELECTION, headers=HEADERS)
        assert result.status_code == 413
        f.headers["Content-Length"] = str(len(MP4) + 1)
        assert (await client.post(URL, json=SELECTION, headers=HEADERS)).status_code == 502


@pytest.mark.asyncio
async def test_chunked_transfer_limit_is_enforced_before_complete_body():
    reply = httpx.Response(200, stream=Chunks(b"123", b"45"))
    with pytest.raises(HTTPException) as failure:
        await video._read_download_bytes(reply, 4, "ICC_DOWNLOAD_TOO_LARGE")
    assert failure.value.status_code == 413
