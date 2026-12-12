"""Viewer-bound passage playback; only an explicit browser action receives a URL."""

import asyncio
import json
from collections.abc import Mapping
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from langchain_core.tools import ToolException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.gateway.auth.cvci import prepare_cvci_ticket_provider
from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
from app.gateway.authz import require_permission
from app.gateway.deps import get_current_user, get_thread_store
from app.gateway.services import build_thread_checkpoint_state_accessor
from deerflow.agents.cvci_permit_originals import CanonicalUuid
from deerflow.config.extensions_config import get_extensions_config
from deerflow.mcp.headers import illegal_header_value_reason
from deerflow.mcp.trusted_auth import CVCI_SERVER, cvci_httpx_client_factory, cvci_oidc_enabled, require_trusted_cvci_server
from deerflow.utils.thread_id import ThreadId

router = APIRouter(prefix="/api/threads/{thread_id}", tags=["cvci-passage-video"])
_NO_STORE = {"Cache-Control": "private, no-store"}
_ERRORS = frozenset(
    {
        "ICC_RECORDING_NOT_FOUND",
        "ICC_CAPTURE_SOURCE_MISSING",
        "ICC_SOURCE_CHANGED",
        "ICC_VIDEO_DEVICE_NOT_FOUND",
        "ICC_VIDEO_DEVICE_AMBIGUOUS",
        "ICC_VIDEO_CHANNEL_NOT_FOUND",
        "ICC_VIDEO_CHANNEL_AMBIGUOUS",
        "ICC_SETTINGS_REQUIRED",
        "ICC_AUTH_FAILED",
        "ICC_REQUEST_FAILED",
        "ICC_RESPONSE_INVALID",
        "AUTH_INVALID",
        "AUTH_REQUIRED",
        "ACCESS_DENIED",
        "IDENTITY_MISMATCH",
        "NOT_FOUND",
        "UPSTREAM_TIMEOUT",
        "ICC_DOWNLOAD_RANGE_INVALID",
        "ICC_DOWNLOAD_CHANGED",
        "ICC_DOWNLOAD_TOO_LARGE",
        "ICC_DOWNLOAD_INVALID",
        "ICC_DOWNLOAD_FAILED",
    }
)


def _error(status, code):
    return HTTPException(status, detail={"code": code}, headers=_NO_STORE)


def _time(value):
    if not isinstance(value, str) or len(value) > 64 or datetime.fromisoformat(value).tzinfo is None:
        raise ValueError("Invalid playback time")
    return value


def _session(data, passage_id):
    if not isinstance(data, dict) or data.get("passageId") != passage_id:
        raise ValueError("Invalid playback session")
    result = {"passageId": passage_id}
    for key in ("captureTime", "startTime", "endTime", "expiresAt"):
        result[key] = _time(data.get(key))
    for key in ("channelCode", "channelName"):
        value = data.get(key)
        if not isinstance(value, str) or len(value) > 512:
            raise ValueError("Invalid channel metadata")
        result[key] = value
    segments = data.get("segments")
    missing = data.get("missingRanges")
    if not isinstance(segments, list) or not 1 <= len(segments) <= 80 or not isinstance(missing, list) or len(missing) > 81:
        raise ValueError("Invalid recording segments")
    result["segments"] = []
    for segment in segments:
        if not isinstance(segment, dict):
            raise ValueError("Invalid segment")
        link = segment.get("playbackUrl")
        if not isinstance(link, str) or len(link) > 4096 or any(c.isspace() or ord(c) < 32 or c in "\\#" for c in link):
            raise ValueError("Invalid playback URL")
        source = urlsplit(link)
        parameters = parse_qs(source.query, keep_blank_values=True)
        if (
            source.scheme not in ("http", "https")
            or not source.hostname
            or source.username is not None
            or source.password is not None
            or not source.path.startswith("/vod/device/")
            or set(parameters) != {"token"}
            or len(parameters["token"]) != 1
            or not parameters["token"][0]
        ):
            raise ValueError("Invalid playback URL")
        source.port
        duration = segment.get("durationSeconds")
        if type(duration) is not int or not 0 < duration <= 40:
            raise ValueError("Invalid segment duration")
        result["segments"].append({"playbackUrl": link, "startTime": _time(segment.get("startTime")), "endTime": _time(segment.get("endTime")), "durationSeconds": duration})
    result["missingRanges"] = [{"startTime": _time(value["startTime"]), "endTime": _time(value["endTime"])} for value in missing]
    result["message"] = "部分时间没有录像，播放已有片段" if missing else "已找到完整的前后20秒录像"
    return result


async def _authorize_passage(thread_id, card_id, request):
    """Resolve a server-owned record reference with the current viewer and thread."""
    if not cvci_oidc_enabled() or getattr(request.state, "auth_source", None) != AUTH_SOURCE_SESSION:
        raise _error(403, "AUTH_REQUIRED")
    owner = await get_current_user(request)
    if not owner or request.headers.get("X-Deerflow-Plugin-Viewer") != owner:
        raise _error(403, "IDENTITY_MISMATCH")
    thread = await get_thread_store(request).get(thread_id, user_id=owner)
    if not thread or thread.get("user_id") != owner:
        raise _error(404, "NOT_FOUND")
    accessor, config = await build_thread_checkpoint_state_accessor(request, thread_id=thread_id, fail_closed=True)
    state = (await accessor.aget(config)).values
    receipts = state.get("private_tool_card_receipts") if isinstance(state, Mapping) else None
    receipt = receipts.get(card_id) if isinstance(receipts, Mapping) else None
    if not isinstance(receipt, Mapping) or receipt.get("threadId") != thread_id or receipt.get("namespace") != "cvci-passage-video":
        raise _error(404, "NOT_FOUND")
    passage_id = receipt.get("passageId")
    if not isinstance(passage_id, str) or not passage_id.isascii() or not passage_id.isdecimal() or not 0 < int(passage_id) <= 2**63 - 1:
        raise _error(404, "NOT_FOUND")
    server = get_extensions_config().get_enabled_mcp_servers().get(CVCI_SERVER)
    if server is None or not require_trusted_cvci_server(CVCI_SERVER, server):
        raise _error(503, "ICC_SETTINGS_REQUIRED")
    return owner, passage_id, server


@router.post("/passage-videos/{card_id}")
@require_permission("threads", "read", owner_check=True, require_existing=True)
async def open_passage(thread_id: ThreadId, card_id: CanonicalUuid, request: Request):
    owner, passage_id, server = await _authorize_passage(thread_id, card_id, request)
    try:
        async with asyncio.timeout(55):
            provider = prepare_cvci_ticket_provider(request, owner)
            ticket = await provider() if provider else None
            if not ticket or illegal_header_value_reason(ticket):
                raise _error(403, "AUTH_REQUIRED")
            base = httpx.URL(server.url)
            url = base.copy_with(path=f"{base.path.rstrip('/')}/passage-video/{passage_id}")
            async with cvci_httpx_client_factory(timeout=50) as client:
                reply = await client.post(url, headers={"Authorization": f"Bearer {ticket}"}, follow_redirects=False)
            if len(reply.content) > 128 * 1024:
                raise _error(502, "ICC_RESPONSE_INVALID")
            if reply.status_code != 200:
                code = reply.json().get("code") if "json" in reply.headers.get("content-type", "") else None
                fallback = (
                    "ACCESS_DENIED" if reply.status_code == 403 else "AUTH_REQUIRED" if reply.status_code == 401 else "NOT_FOUND" if reply.status_code == 404 else "UPSTREAM_TIMEOUT" if reply.status_code == 504 else "ICC_REQUEST_FAILED"
                )
                raise _error(reply.status_code if reply.status_code in (401, 403, 404, 422, 504) else 502, code if code in _ERRORS else fallback)
            return JSONResponse(_session(reply.json(), passage_id), headers=_NO_STORE)
    except ToolException:
        raise _error(403, "AUTH_REQUIRED") from None
    except (TimeoutError, httpx.TimeoutException):
        raise _error(504, "UPSTREAM_TIMEOUT") from None
    except (httpx.HTTPError, ValueError, AttributeError, KeyError, TypeError):
        raise _error(502, "ICC_RESPONSE_INVALID") from None


class DownloadSelection(BaseModel):
    """Expected times assert the displayed segment; they never choose a recording."""

    model_config = ConfigDict(strict=True, extra="forbid")
    segmentIndex: int = Field(ge=0, lt=80)
    expectedStartTime: str = Field(max_length=64)
    expectedEndTime: str = Field(max_length=64)

    @model_validator(mode="after")
    def validate_window(self):
        start = datetime.fromisoformat(_time(self.expectedStartTime))
        end = datetime.fromisoformat(_time(self.expectedEndTime))
        if not 0 < (end - start).total_seconds() <= 40:
            raise ValueError("Invalid download window")
        return self


async def _read_download_bytes(reply, limit, error_code):
    declared = reply.headers.get("content-length")
    if declared is not None and not 0 <= int(declared) <= limit:
        raise _error(413 if error_code == "ICC_DOWNLOAD_TOO_LARGE" else 502, error_code)
    content = bytearray()
    async for chunk in reply.aiter_raw():
        if len(content) + len(chunk) > limit:
            raise _error(413 if error_code == "ICC_DOWNLOAD_TOO_LARGE" else 502, error_code)
        content.extend(chunk)
    if declared is not None and len(content) != int(declared):
        raise _error(502, "ICC_DOWNLOAD_INVALID")
    return bytes(content)


@router.post("/passage-video-downloads/{card_id}")
@require_permission("threads", "read", owner_check=True, require_existing=True)
async def download_passage(thread_id: ThreadId, card_id: CanonicalUuid, selection: DownloadSelection, request: Request):
    """Return a bounded MP4 only to an authenticated click, outside model state."""
    owner, passage_id, server = await _authorize_passage(thread_id, card_id, request)
    try:
        async with asyncio.timeout(175):
            provider = prepare_cvci_ticket_provider(request, owner)
            ticket = await provider() if provider else None
            if not ticket or illegal_header_value_reason(ticket):
                raise _error(403, "AUTH_REQUIRED")
            base = httpx.URL(server.url)
            url = base.copy_with(path=f"{base.path.rstrip('/')}/passage-video/{passage_id}/download")
            async with (
                cvci_httpx_client_factory(timeout=170) as client,
                client.stream(
                    "POST",
                    url,
                    json=selection.model_dump(),
                    headers={"Authorization": f"Bearer {ticket}", "Accept": "video/mp4", "Accept-Encoding": "identity"},
                    follow_redirects=False,
                ) as reply,
            ):
                media_type = reply.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if reply.status_code != 200 or media_type == "application/json":
                    raw = await _read_download_bytes(reply, 128 * 1024, "ICC_DOWNLOAD_INVALID")
                    try:
                        code = json.loads(raw).get("code")
                    except (ValueError, AttributeError):
                        code = None
                    fallback = {401: "AUTH_REQUIRED", 403: "ACCESS_DENIED", 404: "NOT_FOUND", 504: "UPSTREAM_TIMEOUT"}.get(reply.status_code, "ICC_DOWNLOAD_FAILED")
                    status = reply.status_code if reply.status_code in (400, 401, 403, 404, 409, 413, 422, 504) else 502
                    raise _error(status, code if isinstance(code, str) and code in _ERRORS else fallback)
                if media_type != "video/mp4" or reply.headers.get("content-encoding", "identity").lower() != "identity":
                    raise _error(502, "ICC_DOWNLOAD_INVALID")
                content = await _read_download_bytes(reply, 64 * 1024 * 1024, "ICC_DOWNLOAD_TOO_LARGE")
                if not content:
                    raise _error(502, "ICC_DOWNLOAD_INVALID")
        return Response(
            content,
            media_type="video/mp4",
            headers={
                **_NO_STORE,
                "X-Content-Type-Options": "nosniff",
                "Content-Disposition": f'attachment; filename="passage-{passage_id}-segment-{selection.segmentIndex + 1}.mp4"',
            },
        )
    except ToolException:
        raise _error(403, "AUTH_REQUIRED") from None
    except (TimeoutError, httpx.TimeoutException):
        raise _error(504, "UPSTREAM_TIMEOUT") from None
    except (httpx.HTTPError, ValueError, AttributeError, TypeError):
        raise _error(502, "ICC_DOWNLOAD_INVALID") from None
