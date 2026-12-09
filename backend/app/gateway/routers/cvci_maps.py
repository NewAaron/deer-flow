"""Read an owner-scoped CVCI trajectory card using the current browser session."""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal

from deerflow_extension_api.auth import ExtensionPrincipal
from deerflow_extension_api.host_capabilities import HostCapabilityError
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
from app.gateway.authz import require_permission
from app.gateway.deps import get_current_user, get_thread_store
from app.gateway.services import build_thread_checkpoint_state_accessor
from app.gateway.session_mcp_reader import cvci_map_mcp_reader_scope
from deerflow.agents.cvci_maps import CVCI_MAP_READ_TOOL, CVCI_MAPS_CHANNEL, answer_maps_enabled, cvci_maps_enabled
from deerflow.mcp.trusted_auth import CVCI_SERVER
from deerflow.utils.thread_id import ThreadId

router = APIRouter(prefix="/api/threads/{thread_id}/maps", tags=["cvci-maps"])

_NO_STORE = {"Cache-Control": "private, no-store"}
_Uuid = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")]
_Timestamp = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$")]
_Count = Annotated[int, Field(ge=0, le=20_000)]


class _MapQuery(BaseModel):
    model_config = ConfigDict(strict=True)

    vehicleId: _Uuid
    start: _Timestamp = Field(alias="from")
    until: _Timestamp
    queryAt: _Timestamp
    evidenceDigest: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    pointLimit: Annotated[int, Field(ge=0, le=200)] | None = None


class _Point(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)

    longitude: Annotated[float, Field(ge=-180, le=180)]
    latitude: Annotated[float, Field(ge=-90, le=90)]
    eventTime: _Timestamp
    speedKmh: float | None = None
    startsSegment: bool


class _Trajectory(BaseModel):
    model_config = ConfigDict(strict=True)

    plateNumber: Annotated[str, StringConstraints(max_length=128)]
    start: _Timestamp = Field(alias="from")
    until: _Timestamp
    queryAt: _Timestamp
    coordinateSystem: Literal["WGS84"]
    rawPointCount: _Count
    validPointCount: _Count
    segmentCount: _Count
    pointsTruncated: bool
    points: Annotated[list[_Point], Field(max_length=20_000)]


def _map_error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message}, headers=_NO_STORE)


def _map_not_found() -> HTTPException:
    return _map_error(404, "cvci_map_not_found", "This trajectory map is unavailable in this chat.")


def _bad_trajectory() -> HTTPException:
    return _map_error(502, "cvci_map_unavailable", "CVCI returned invalid trajectory data. Try again.")


def _browser_key() -> str | None:
    key_file = os.environ.get("DEER_FLOW_CVCI_MAP_BROWSER_KEY_FILE")
    if not key_file:
        return None
    try:
        with Path(key_file).open("rb") as source:
            value = source.read(129)
    except OSError:
        return None
    if len(value) > 128 or re.fullmatch(rb"[0-9a-fA-F]{32}", value.strip()) is None:
        return None
    return value.strip().decode("ascii")


def _validated_trajectory(result: Mapping[str, Any], query: _MapQuery) -> _Trajectory:
    payload = result.get("structuredContent")
    if not isinstance(payload, Mapping) or type(payload.get("schemaVersion")) is not int or payload["schemaVersion"] != 1:
        raise _bad_trajectory()
    if result.get("isError") is True or payload.get("status") != "OK":
        error = payload.get("error")
        code = error.get("code") if isinstance(error, Mapping) else None
        if code == "EVIDENCE_CHANGED":
            raise _map_error(409, "cvci_map_evidence_changed", "The original trajectory changed. Query it again to refresh the map.")
        if code in ("ACCESS_DENIED", "NOT_FOUND"):
            raise _map_error(403, "cvci_map_access_denied", "You no longer have access to this trajectory.")
        if code in ("AUTH_REQUIRED", "AUTH_INVALID"):
            raise _map_error(403, "cvci_map_session_unavailable", "Sign in through CVCI to reopen this trajectory map.")
        raise _bad_trajectory()
    try:
        trajectory = _Trajectory.model_validate(payload.get("data"))
    except ValidationError:
        raise _bad_trajectory() from None
    point_limit = trajectory.rawPointCount if query.pointLimit is None else query.pointLimit
    if (
        (trajectory.start, trajectory.until, trajectory.queryAt) != (query.start, query.until, query.queryAt)
        or not 0 <= trajectory.segmentCount <= trajectory.validPointCount <= trajectory.rawPointCount
        or len(trajectory.points) > min(trajectory.validPointCount, point_limit)
        or trajectory.pointsTruncated != (trajectory.rawPointCount > point_limit)
        or (not trajectory.pointsTruncated and len(trajectory.points) != trajectory.validPointCount)
    ):
        raise _bad_trajectory()
    return trajectory


def _trajectory_response(result: Mapping[str, Any], query: _MapQuery, browser_key: str) -> JSONResponse:
    trajectory = _validated_trajectory(result, query)
    return JSONResponse(
        {
            "schemaVersion": 1,
            **trajectory.model_dump(by_alias=True),
            "config": {
                "available": True,
                "provider": "AMAP",
                "browserKey": browser_key,
                "securityProxyPath": "/_AMapService",
                "validatedBounds": [118, 27, 123, 31.5],
            },
        },
        headers=_NO_STORE,
    )


@router.get("/{map_id}")
@require_permission("threads", "read", owner_check=True, require_existing=True)
async def read_cvci_map(thread_id: ThreadId, map_id: _Uuid, request: Request) -> JSONResponse:
    if not cvci_maps_enabled() and not answer_maps_enabled():
        raise _map_not_found()
    if getattr(request.state, "auth_source", None) != AUTH_SOURCE_SESSION or not (owner := await get_current_user(request)):
        raise _map_error(403, "cvci_map_session_unavailable", "Sign in through CVCI to reopen this trajectory map.")
    # The generic thread permission also accepts legacy shared rows. A CVCI
    # evidence receipt must belong to the current owner and its original chat.
    thread = await get_thread_store(request).get(thread_id, user_id=owner)
    if not thread or thread.get("user_id") != owner:
        raise _map_not_found()
    accessor, config = await build_thread_checkpoint_state_accessor(request, thread_id=thread_id, fail_closed=True)
    snapshot = await accessor.aget(config)
    values = getattr(snapshot, "values", None)
    maps = values.get(CVCI_MAPS_CHANNEL) if isinstance(values, Mapping) else None
    entry = maps.get(map_id) if isinstance(maps, Mapping) else None
    if not isinstance(entry, Mapping) or entry.get("threadId") != thread_id:
        raise _map_not_found()
    if entry.get("version") == 2:
        if not answer_maps_enabled():
            raise _map_not_found()
        from app.gateway.routers.answer_map import answer_map_response

        return await answer_map_response(request, owner, thread_id, map_id, entry, values.get("messages", []))
    if not cvci_maps_enabled():
        raise _map_not_found()
    try:
        query = _MapQuery.model_validate(entry)
    except ValidationError:
        raise _map_not_found() from None

    key = await asyncio.to_thread(_browser_key)
    if key is None:
        raise _map_error(503, "cvci_map_configuration_unavailable", "The AMap browser key is unavailable.")
    try:
        with cvci_map_mcp_reader_scope(request, ExtensionPrincipal(owner)) as reader:
            if reader is None:
                raise _map_error(403, "cvci_map_session_unavailable", "Sign in through CVCI to reopen this trajectory map.")
            result = await reader.call(CVCI_SERVER, CVCI_MAP_READ_TOOL, query.model_dump(by_alias=True, exclude_none=True))
    except HostCapabilityError as exc:
        if exc.code == "mcp_read_session_unavailable":
            raise _map_error(403, "cvci_map_session_unavailable", "Sign in through CVCI to reopen this trajectory map.") from None
        if exc.code == "mcp_read_timeout":
            raise _map_error(504, "cvci_map_timeout", "CVCI did not return the trajectory in time. Try again.") from None
        raise _map_error(502, "cvci_map_unavailable", "CVCI could not load the trajectory. Try again.") from None
    return await asyncio.to_thread(_trajectory_response, result, query, key)
