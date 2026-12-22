"""Open a channel from a server-issued video card using the viewer's current ticket."""

import asyncio
from collections.abc import Mapping
from urllib.parse import parse_qsl, quote, urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from langchain_core.tools import ToolException

from app.gateway.auth.cvci import prepare_cvci_ticket_provider
from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
from app.gateway.authz import require_permission
from app.gateway.deps import get_current_user, get_thread_store
from app.gateway.services import build_thread_checkpoint_state_accessor
from deerflow.agents.cvci_permit_originals import CanonicalUuid
from deerflow.agents.middlewares.cvci_video_middleware import VIDEO_CHANNEL, ChannelCode, DeviceVideo
from deerflow.config.extensions_config import get_extensions_config
from deerflow.mcp.headers import illegal_header_value_reason
from deerflow.mcp.trusted_auth import CVCI_SERVER, cvci_httpx_client_factory, cvci_oidc_enabled, require_trusted_cvci_server
from deerflow.utils.thread_id import ThreadId

router = APIRouter(prefix="/api/threads/{thread_id}/device-videos", tags=["cvci-device-video"])


def _playback_source(payload: Mapping) -> dict[str, str]:
    """Accept a temporary HLS ticket only from the trusted CVCI ICC playback service."""
    link = payload.get("playbackUrl")
    if not isinstance(link, str) or len(link) > 4096 or any(c.isspace() or ord(c) < 32 or c in "\\#" for c in link):
        raise ValueError("invalid video source")
    source = urlsplit(link)
    if source.scheme not in ("http", "https") or not source.hostname or source.username is not None or source.password is not None or source.port == 0:
        raise ValueError("invalid video source")
    if payload.get("sourceType") == "ICC":
        params = parse_qsl(source.query, keep_blank_values=True, strict_parsing=True, max_num_fields=1)
        if not source.path.lower().endswith(".m3u8") or not params or params[0][0] != "token" or not params[0][1].strip():
            raise ValueError("invalid ICC video source")
        return {"playbackUrl": link, "sourceType": "ICC"}
    if "?" in link:
        raise ValueError("legacy video source cannot contain a query")
    return {"playbackUrl": link}


@router.post("/{card_id}/{channel}")
@require_permission("threads", "read", owner_check=True, require_existing=True)
async def open_channel(thread_id: ThreadId, card_id: CanonicalUuid, channel: ChannelCode, request: Request):
    """Authorize the channel again on each explicit play action; never save its URL."""
    if not cvci_oidc_enabled() or getattr(request.state, "auth_source", None) != AUTH_SOURCE_SESSION:
        raise HTTPException(403, "请通过 CVCI 登录后播放")
    owner = await get_current_user(request)
    thread = await get_thread_store(request).get(thread_id, user_id=owner) if owner else None
    if not thread or thread.get("user_id") != owner:
        raise HTTPException(404, "监控卡片不可用")
    accessor, config = await build_thread_checkpoint_state_accessor(request, thread_id=thread_id, fail_closed=True)
    state = (await accessor.aget(config)).values
    receipts = state.get(VIDEO_CHANNEL) if isinstance(state, Mapping) else None
    receipt = receipts.get(card_id) if isinstance(receipts, Mapping) else None
    if not isinstance(receipt, Mapping) or receipt.get("threadId") != thread_id:
        raise HTTPException(404, "监控卡片不可用")
    try:
        video = DeviceVideo.model_validate({k: v for k, v in receipt.items() if k != "threadId"})
        if channel not in video.channels or channel in {".", ".."}:
            raise HTTPException(404, "该通道不可用")
        server = get_extensions_config().get_enabled_mcp_servers().get(CVCI_SERVER)
        if server is None or not require_trusted_cvci_server(CVCI_SERVER, server):
            raise HTTPException(503, "监控服务尚未配置")
        async with asyncio.timeout(15):
            provider = prepare_cvci_ticket_provider(request, owner)
            ticket = await provider() if provider else None
            if not ticket or illegal_header_value_reason(ticket):
                raise HTTPException(403, "登录状态已失效")
            base = httpx.URL(server.url)
            url = base.copy_with(path=f"{base.path.rstrip('/')}/device-video/{video.deviceId}/{quote(channel, safe=':')}")
            async with cvci_httpx_client_factory(timeout=12) as client:
                reply = await client.post(url, headers={"Authorization": f"Bearer {ticket}"}, follow_redirects=False)
            if reply.status_code in (401, 403):
                raise HTTPException(403, "当前账号无权播放此通道")
            if reply.status_code == 404:
                raise HTTPException(404, "视频通道已不可用")
            if reply.status_code != 200 or len(reply.content) > 8192:
                raise HTTPException(502, "获取视频源失败")
            return JSONResponse(_playback_source(reply.json()), headers={"Cache-Control": "private, no-store"})
    except ToolException:
        raise HTTPException(403, "登录状态已失效") from None
    except (httpx.HTTPError, TimeoutError, ValueError, AttributeError):
        raise HTTPException(502, "监控服务暂不可用") from None
