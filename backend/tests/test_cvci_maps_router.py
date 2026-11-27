"""Exercise the HTTP map boundary without exposing source or session credentials."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from app.gateway.app import create_app
from app.gateway.routers import cvci_maps
from deerflow.agents.cvci_maps import CVCI_MAP_READ_TOOL, CVCI_MAPS_CHANNEL

OWNER = "test-owner"
CHAT = "test-chat"
MAP_ID = "caebce7d-9b7a-4a05-b6e2-096ae4b529b0"
URL = f"/api/threads/{CHAT}/maps/{MAP_ID}"
KEY = "1" * 32
QUERY = {
    "vehicleId": "c75f7747-1760-4616-ac05-6b4b45baf2cb",
    "from": "2026-11-26T02:00:00Z",
    "until": "2026-11-26T02:01:00Z",
    "queryAt": "2026-11-26T03:00:00Z",
    "evidenceDigest": "a" * 64,
    "pointLimit": 20,
}


@pytest.fixture
def route(monkeypatch, tmp_path):
    app = FastAPI()
    app.include_router(cvci_maps.router)
    auth = SimpleNamespace(is_authenticated=True, has_permission=lambda *_: True, user=SimpleNamespace(id=OWNER))
    thread_store = SimpleNamespace(check_access=AsyncMock(return_value=True), get=AsyncMock(return_value={"user_id": OWNER}))
    app.state.thread_store = thread_store
    app.state.auth_source = "session"

    @app.middleware("http")
    async def request_auth(request: Request, call_next):
        request.state.auth = auth
        request.state.auth_source = app.state.auth_source
        return await call_next(request)

    value = {CVCI_MAPS_CHANNEL: {MAP_ID: {**QUERY, "threadId": CHAT, "other": "not sent to MCP"}}}
    accessor = SimpleNamespace(aget=AsyncMock(return_value=SimpleNamespace(values=value)))
    build_accessor = AsyncMock(return_value=(accessor, {"configurable": {"thread_id": CHAT}}))
    monkeypatch.setattr(cvci_maps, "build_thread_checkpoint_state_accessor", build_accessor)
    monkeypatch.setattr(cvci_maps, "get_current_user", AsyncMock(return_value=OWNER))
    monkeypatch.setenv("DEER_FLOW_CVCI_MAP_ENABLED", "1")
    monkeypatch.setenv("DEER_FLOW_CVCI_OIDC_ENABLED", "1")
    key_file = tmp_path / "synthetic-browser-key"
    key_file.write_bytes(f"{KEY}\n".encode())
    monkeypatch.setenv("DEER_FLOW_CVCI_MAP_BROWSER_KEY_FILE", str(key_file))
    data = {
        "plateNumber": "",
        "from": QUERY["from"],
        "until": QUERY["until"],
        "queryAt": QUERY["queryAt"],
        "coordinateSystem": "WGS84",
        "rawPointCount": 224,
        "validPointCount": 222,
        "segmentCount": 2,
        "pointsTruncated": True,
        "points": [
            {"longitude": 119.6, "latitude": 29.1, "eventTime": QUERY["from"], "speedKmh": 2.0, "startsSegment": True, "privateMetadata": "not returned"},
            {"longitude": 119.61, "latitude": 29.11, "eventTime": "2026-11-26T02:00:05Z", "speedKmh": None, "startsSegment": False},
        ],
        "source": "not returned",
    }
    reader = SimpleNamespace(call=AsyncMock(return_value={"structuredContent": {"schemaVersion": 1, "status": "OK", "data": data}}))

    @contextmanager
    def scope(request, principal):
        assert request.state.auth_source == "session"
        assert principal.user_id == OWNER
        yield reader

    monkeypatch.setattr(cvci_maps, "cvci_map_mcp_reader_scope", scope)
    return SimpleNamespace(app=app, value=value, accessor=build_accessor, thread_store=thread_store, reader=reader, data=data)


async def _get(route, url=URL):
    async with AsyncClient(transport=ASGITransport(app=route.app), base_url="http://fixture") as client:
        return await client.get(url)


def test_gateway_mounts_cvci_map_route():
    assert any(route.path == "/api/threads/{thread_id}/maps/{map_id}" for route in create_app().routes)


@pytest.mark.asyncio
async def test_map_uses_only_the_bound_checkpoint_query_and_projects_public_data(route):
    response = await _get(route, f"{URL}?vehicleId=other-vehicle&pointLimit=200")
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "private, no-store"
    body = response.json()
    assert body["schemaVersion"] == 1
    assert body["segmentCount"] == 2 and body["pointsTruncated"] is True
    assert body["config"]["browserKey"] == KEY
    assert body["config"]["securityProxyPath"] == "/_AMapService"
    assert body["points"][0]["startsSegment"] is True
    assert body["points"][1]["speedKmh"] is None
    assert "source" not in body and "privateMetadata" not in body["points"][0]
    assert "evidenceDigest" not in body
    route.reader.call.assert_awaited_once_with("cvci", CVCI_MAP_READ_TOOL, QUERY)
    route.thread_store.check_access.assert_awaited_once_with(CHAT, OWNER, require_existing=True)
    route.thread_store.get.assert_awaited_once_with(CHAT, user_id=OWNER)


@pytest.mark.asyncio
async def test_full_map_preserves_hundreds_of_points(route):
    route.value[CVCI_MAPS_CHANNEL][MAP_ID].pop("pointLimit")
    route.data["pointsTruncated"] = False
    route.data["points"] += [route.data["points"][-1]] * 220
    response = await _get(route)
    assert response.status_code == 200
    assert len(response.json()["points"]) == 222
    route.reader.call.assert_awaited_once_with("cvci", CVCI_MAP_READ_TOOL, {key: value for key, value in QUERY.items() if key != "pointLimit"})


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["pat", "internal", None])
async def test_map_denies_requests_outside_browser_session(route, source):
    route.app.state.auth_source = source
    response = await _get(route)
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "cvci_map_session_unavailable"
    route.accessor.assert_not_awaited()
    route.reader.call.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["invalid_id", "foreign_chat", "shared_thread", "missing_thread", "foreign_receipt", "missing_receipt"])
async def test_map_refuses_unowned_and_invalid_receipts_before_mcp(route, failure):
    url = URL
    if failure == "invalid_id":
        url = f"/api/threads/{CHAT}/maps/not-a-uuid"
    elif failure in ("foreign_chat", "missing_thread"):
        route.thread_store.check_access.return_value = False
    elif failure == "shared_thread":
        route.thread_store.get.return_value = {"user_id": None}
    elif failure == "foreign_receipt":
        route.value[CVCI_MAPS_CHANNEL][MAP_ID]["threadId"] = "foreign-chat"
    else:
        route.value[CVCI_MAPS_CHANNEL].clear()
    response = await _get(route, url)
    assert response.status_code == (422 if failure == "invalid_id" else 404)
    route.reader.call.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("upstream", "status", "code"),
    [("EVIDENCE_CHANGED", 409, "cvci_map_evidence_changed"), ("ACCESS_DENIED", 403, "cvci_map_access_denied"), ("INVALID", 502, "cvci_map_unavailable")],
)
async def test_map_reauthorizes_each_read_and_sanitizes_upstream_errors(route, upstream, status, code):
    assert (await _get(route)).status_code == 200
    route.reader.call.return_value = {
        "isError": True,
        "structuredContent": {"schemaVersion": 1, "status": "ERROR", "error": {"code": upstream, "message": "sensitive upstream error fixture"}},
    }
    response = await _get(route)
    assert response.status_code == status
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.json()["detail"]["code"] == code
    assert "sensitive" not in response.text
    assert route.reader.call.await_count == 2


@pytest.mark.asyncio
async def test_map_rejects_unbound_result_and_missing_key(route, monkeypatch):
    route.data["until"] = "2026-11-26T02:01:01Z"
    assert (await _get(route)).status_code == 502
    monkeypatch.delenv("DEER_FLOW_CVCI_MAP_BROWSER_KEY_FILE")
    assert (await _get(route)).status_code == 503
    route.reader.call.assert_awaited_once()
