"""Reopen a permit original with the current CVCI session and a chat receipt."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from langchain_core.tools import ToolException
from pydantic import ValidationError

from app.gateway.auth.cvci import prepare_cvci_ticket_provider
from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
from app.gateway.authz import require_permission
from app.gateway.deps import get_current_user, get_thread_store
from app.gateway.services import build_thread_checkpoint_state_accessor
from deerflow.agents.cvci_permit_originals import CVCI_PERMIT_ORIGINAL_CHANNEL, CanonicalUuid, PermitOriginalReceipt
from deerflow.config.extensions_config import get_extensions_config
from deerflow.mcp.headers import illegal_header_value_reason
from deerflow.mcp.trusted_auth import CVCI_SERVER, cvci_httpx_client_factory, cvci_oidc_enabled, require_trusted_cvci_server
from deerflow.utils.thread_id import ThreadId

router = APIRouter(prefix="/api/threads/{thread_id}/permit-originals", tags=["cvci-permit-originals"])

_NO_STORE = {"Cache-Control": "private, no-store"}
_UPSTREAM_TIMEOUT = 12.0
_UPSTREAM_ERRORS = {
    401: (403, "session_unavailable", "Sign in through CVCI to reopen this original."),
    403: (403, "access_denied", "You no longer have access to this original."),
    404: (409, "changed", "This original is no longer available. Query the permit again."),
    409: (409, "changed", "This original is no longer available. Query the permit again."),
    504: (504, "timeout", "CVCI did not return the original in time. Try again."),
}


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, detail={"code": f"cvci_permit_original_{code}", "message": message}, headers=_NO_STORE)


def _unavailable() -> HTTPException:
    return _error(502, "unavailable", "CVCI could not load the original. Try again.")


def _not_found() -> HTTPException:
    return _error(404, "not_found", "This original is unavailable in this chat.")


def _original_url(receipt: PermitOriginalReceipt) -> httpx.URL:
    server = get_extensions_config().get_enabled_mcp_servers().get(CVCI_SERVER)
    if server is None or not require_trusted_cvci_server(CVCI_SERVER, server):
        raise _unavailable()
    base = httpx.URL(server.url)
    path = f"{base.path.rstrip('/')}/permit-originals/{receipt.permitKind}/{receipt.permitId}/{receipt.fileId}"
    return base.copy_with(path=path)


async def _read_original(request: Request, owner: str, receipt: PermitOriginalReceipt) -> bytes:
    try:
        async with asyncio.timeout(_UPSTREAM_TIMEOUT):
            provider = prepare_cvci_ticket_provider(request, owner)
            ticket = await provider() if provider is not None else None
            if not ticket or illegal_header_value_reason(ticket):
                raise _error(*_UPSTREAM_ERRORS[401])
            url = await asyncio.to_thread(_original_url, receipt)
            client = await asyncio.to_thread(cvci_httpx_client_factory, timeout=_UPSTREAM_TIMEOUT)
            async with client, client.stream("GET", url, headers={"Authorization": f"Bearer {ticket}", "Accept": receipt.mediaType, "Accept-Encoding": "identity"}) as upstream:
                if upstream.status_code in _UPSTREAM_ERRORS:
                    raise _error(*_UPSTREAM_ERRORS[upstream.status_code])
                media_type = upstream.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                content_length = upstream.headers.get("content-length")
                if upstream.status_code != 200 or media_type != receipt.mediaType or upstream.headers.get("content-encoding", "identity").lower() != "identity" or (content_length is not None and content_length != str(receipt.sizeBytes)):
                    raise _unavailable()
                body = bytearray()
                async for chunk in upstream.aiter_raw():
                    if len(body) + len(chunk) > receipt.sizeBytes:
                        raise _unavailable()
                    body.extend(chunk)
                if len(body) != receipt.sizeBytes:
                    raise _unavailable()
                return bytes(body)
    except ToolException:
        raise _error(*_UPSTREAM_ERRORS[401]) from None
    except (TimeoutError, httpx.TimeoutException):
        raise _error(*_UPSTREAM_ERRORS[504]) from None
    except (httpx.HTTPError, OSError, ValueError):
        raise _unavailable() from None


@router.get("/{document_id}")
@require_permission("threads", "read", owner_check=True, require_existing=True)
async def read_cvci_permit_original(thread_id: ThreadId, document_id: CanonicalUuid, request: Request, download: bool = False) -> Response:
    if not cvci_oidc_enabled():
        raise _not_found()
    if getattr(request.state, "auth_source", None) != AUTH_SOURCE_SESSION or not (owner := await get_current_user(request)):
        raise _error(*_UPSTREAM_ERRORS[401])
    thread = await get_thread_store(request).get(thread_id, user_id=owner)
    if not thread or thread.get("user_id") != owner:
        raise _not_found()

    accessor, config = await build_thread_checkpoint_state_accessor(request, thread_id=thread_id, fail_closed=True)
    snapshot = await accessor.aget(config)
    values = getattr(snapshot, "values", None)
    originals = values.get(CVCI_PERMIT_ORIGINAL_CHANNEL) if isinstance(values, Mapping) else None
    entry = originals.get(document_id) if isinstance(originals, Mapping) else None
    if not isinstance(entry, Mapping) or entry.get("threadId") != thread_id:
        raise _not_found()
    try:
        receipt = PermitOriginalReceipt.model_validate(entry)
    except ValidationError:
        raise _not_found() from None

    content = await _read_original(request, owner, receipt)
    disposition = "attachment" if download else "inline"
    return Response(
        content,
        media_type=receipt.mediaType,
        headers={
            **_NO_STORE,
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(receipt.filename, safe='')}",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'",
        },
    )
