"""Open a passage image with the current CVCI session and a chat receipt."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Annotated, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from langchain_core.tools import ToolException
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError, field_validator

from app.gateway.auth.cvci import prepare_cvci_ticket_provider
from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
from app.gateway.authz import require_permission
from app.gateway.deps import get_current_user, get_thread_store
from app.gateway.services import build_thread_checkpoint_state_accessor
from deerflow.agents.cvci_passage_images import CVCI_PASSAGE_IMAGES_CHANNEL, MAX_PASSAGE_IMAGE_BYTES, PassageImageReceipt, PassageImageType, PassageStorageType
from deerflow.agents.cvci_permit_originals import CanonicalUuid
from deerflow.config.extensions_config import get_extensions_config
from deerflow.mcp.headers import illegal_header_value_reason
from deerflow.mcp.trusted_auth import CVCI_SERVER, cvci_httpx_client_factory, cvci_oidc_enabled, require_trusted_cvci_server
from deerflow.utils.thread_id import ThreadId

router = APIRouter(prefix="/api/threads/{thread_id}/passage-images", tags=["cvci-passage-images"])

_NO_STORE = {"Cache-Control": "private, no-store"}
_PREVIEW_HEADERS = {
    **_NO_STORE,
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "sandbox; default-src 'none'",
}
_UPSTREAM_TIMEOUT = 12.0
_MAX_LINK_RESPONSE_BYTES = 64 * 1024
_LINK_MEDIA_TYPE = "application/json"
_IMAGE_SIGNATURES = {"image/jpeg": b"\xff\xd8\xff", "image/png": b"\x89PNG\r\n\x1a\n"}
_UPSTREAM_ERRORS = {
    401: (403, "session_unavailable", "Sign in through CVCI to view this image."),
    403: (403, "access_denied", "You no longer have access to this image."),
    404: (404, "missing", "This passage image is no longer available."),
    409: (409, "changed", "This passage image has changed. Query the passage again."),
    504: (504, "timeout", "CVCI did not return the image in time. Try again."),
}


class _LinkedPassageImage(BaseModel):
    """URL used by an authenticated browser to request a remote attachment."""

    model_config = ConfigDict(strict=True, extra="forbid")

    storageType: Literal["LINK"]
    url: Annotated[str, StringConstraints(min_length=1, max_length=4096)]

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        if "\\" in value or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("Invalid passage image URL")
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            raise ValueError("Invalid passage image origin")
        if parsed.port == 0:
            raise ValueError("Invalid passage image port")
        return value


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, detail={"code": f"cvci_passage_image_{code}", "message": message}, headers=_NO_STORE)


def _unavailable() -> HTTPException:
    return _error(502, "unavailable", "CVCI could not load the passage image. Try again.")


def _not_found() -> HTTPException:
    return _error(404, "not_found", "This passage image is unavailable in this chat.")


def _image_url(passage_id: str, image_type: PassageImageType) -> httpx.URL:
    server = get_extensions_config().get_enabled_mcp_servers().get(CVCI_SERVER)
    if server is None or not require_trusted_cvci_server(CVCI_SERVER, server):
        raise _unavailable()
    base = httpx.URL(server.url)
    return base.copy_with(path=f"{base.path.rstrip('/')}/passage-images/{passage_id}/{image_type}")


async def _bounded_body(upstream: httpx.Response, limit: int) -> bytes:
    length = upstream.headers.get("Content-Length")
    expected = int(length) if length is not None else None
    if expected is not None and not 0 < expected <= limit:
        raise _unavailable()
    body = bytearray()
    async for chunk in upstream.aiter_raw():
        if len(body) + len(chunk) > limit:
            raise _unavailable()
        body.extend(chunk)
    if not body or (expected is not None and len(body) != expected):
        raise _unavailable()
    return bytes(body)


async def _read_image(request: Request, owner: str, passage_id: str, image_type: PassageImageType, storage_type: PassageStorageType) -> Response:
    try:
        async with asyncio.timeout(_UPSTREAM_TIMEOUT):
            provider = prepare_cvci_ticket_provider(request, owner)
            ticket = await provider() if provider is not None else None
            if not ticket or illegal_header_value_reason(ticket):
                raise _error(*_UPSTREAM_ERRORS[401])
            url = await asyncio.to_thread(_image_url, passage_id, image_type)
            client = await asyncio.to_thread(cvci_httpx_client_factory, timeout=_UPSTREAM_TIMEOUT)
            accept = _LINK_MEDIA_TYPE if storage_type == "LINK" else "image/jpeg, image/png"
            async with client, client.stream("GET", url, headers={"Authorization": f"Bearer {ticket}", "Accept": accept, "Accept-Encoding": "identity"}) as upstream:
                if upstream.status_code in _UPSTREAM_ERRORS:
                    raise _error(*_UPSTREAM_ERRORS[upstream.status_code])
                if upstream.status_code != 200 or upstream.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise _unavailable()
                media_type = upstream.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                if media_type == _LINK_MEDIA_TYPE and storage_type == "LINK":
                    payload = _LinkedPassageImage.model_validate_json(await _bounded_body(upstream, _MAX_LINK_RESPONSE_BYTES))
                    return JSONResponse(payload.model_dump(), headers=_PREVIEW_HEADERS)
                if media_type in _IMAGE_SIGNATURES and storage_type == "LOCAL":
                    content = await _bounded_body(upstream, MAX_PASSAGE_IMAGE_BYTES)
                    if not content.startswith(_IMAGE_SIGNATURES[media_type]):
                        raise _unavailable()
                    return Response(content, media_type=media_type, headers={**_PREVIEW_HEADERS, "Content-Disposition": "inline"})
                if media_type == _LINK_MEDIA_TYPE or media_type in _IMAGE_SIGNATURES:
                    raise _error(*_UPSTREAM_ERRORS[409])
                raise _unavailable()
    except ToolException:
        raise _error(*_UPSTREAM_ERRORS[401]) from None
    except (TimeoutError, httpx.TimeoutException):
        raise _error(*_UPSTREAM_ERRORS[504]) from None
    except (httpx.HTTPError, OSError, ValueError):
        raise _unavailable() from None


@router.get("/{card_id}/{image_type}")
@require_permission("threads", "read", owner_check=True, require_existing=True)
async def read_cvci_passage_image(thread_id: ThreadId, card_id: CanonicalUuid, image_type: PassageImageType, request: Request) -> Response:
    """Reauthorize one available image in the card's original, owned chat."""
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
    receipts = values.get(CVCI_PASSAGE_IMAGES_CHANNEL) if isinstance(values, Mapping) else None
    entry = receipts.get(card_id) if isinstance(receipts, Mapping) else None
    if not isinstance(entry, Mapping) or entry.get("threadId") != thread_id:
        raise _not_found()
    try:
        receipt = PassageImageReceipt.model_validate(entry)
    except ValidationError:
        raise _not_found() from None

    image = next((slot for slot in receipt.images if slot.imageType == image_type), None)
    if image is None:
        raise _error(*_UPSTREAM_ERRORS[404])
    return await _read_image(request, owner, receipt.passageId, image_type, image.storageType)
