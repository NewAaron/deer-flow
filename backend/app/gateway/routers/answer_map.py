"""Resolve the selected geometry against the current owner's original chat and business grants."""

import asyncio
from datetime import datetime

from deerflow_extension_api.auth import ExtensionPrincipal
from deerflow_extension_api.host_capabilities import HostCapabilityError
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from langchain_core.messages import AIMessage

from app.gateway.answer_map_history import archived_answer_matches
from app.gateway.session_mcp_reader import answer_map_reader_scope
from deerflow.agents.answer_map import ARCHIVE, ARCHIVE_READ, POSITION, TRAJECTORY, digest, geometry, pair
from deerflow.agents.cvci_maps import CVCI_MAP_MARKER, CVCI_MAP_READ_TOOL
from deerflow.mcp.trusted_auth import CVCI_SERVER


def _same_time(a, b):
    return isinstance(a, str) and isinstance(b, str) and datetime.fromisoformat(a) == datetime.fromisoformat(b)


def _check_attachment(user, thread, names):
    import stat

    from deerflow.config.paths import get_paths
    from deerflow.uploads.manager import normalize_filename

    paths = get_paths()
    for name in names:
        if not isinstance(name, str) or normalize_filename(name) != name:
            return False
        path = paths.sandbox_uploads_dir(thread, user_id=user) / name
        if path.resolve() != paths.base_dir.resolve() / path.relative_to(paths.base_dir):
            return False
        s = path.lstat()
        if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
            return False
    return True


def _feature(s, g, crs, **attrs):
    return {"id": s["id"], "label": s["label"], "geometry": g, "coordinateSystem": crs, **attrs}


async def _resolve(reader, s):
    from app.gateway.routers.cvci_maps import _map_error, _MapQuery, _trajectory_response

    if s["tool"] == TRAJECTORY:
        q = _MapQuery.model_validate({**s, "evidenceDigest": s["digest"]})
        raw = await reader.call(CVCI_SERVER, CVCI_MAP_READ_TOOL, q.model_dump(by_alias=True, exclude_none=True))
        # Reuse v1 consistency checks, including raw prefix, time and evidence-change handling.
        import json

        data = json.loads(_trajectory_response(raw, q, "").body)
        parts = []
        segment = []
        for point in data["points"]:
            if point["startsSegment"] and segment:
                parts.append(segment)
                segment = []
            segment.append([point["longitude"], point["latitude"]])
        if segment:
            parts.append(segment)
        return [dict(_feature(s, {"type": "Point" if len(p) == 1 else "LineString", "coordinates": p[0] if len(p) == 1 else p}, "WGS84"), id=f"{s['id']}-{i}") for i, p in enumerate(parts)]
    if s["tool"] == POSITION:
        tool, args = POSITION, {"vehicleId": s["vehicleId"], "at": s["queryAt"]}
    elif s["tool"] == ARCHIVE:
        tool, args = ARCHIVE_READ, {"subject": s["subject"], "field": s["field"]}
    else:
        raise ValueError("unknown source")
    reply = await reader.call(CVCI_SERVER, tool, args)
    payload = reply.get("structuredContent", {})
    if payload.get("schemaVersion") != 1 or payload.get("status") not in ("OK", "NO_RESULTS"):
        code = (payload.get("error") or {}).get("code")
        if code in ("ACCESS_DENIED", "AUTH_INVALID", "AUTH_REQUIRED"):
            raise _map_error(403, "cvci_map_access_denied", "Position unavailable.")
        raise _map_error(502, "cvci_map_unavailable", "Position unavailable.")
    data = payload.get("data", {})
    if tool == POSITION:
        p = data.get("point") or {}
        coords = pair(p.get("longitude"), p.get("latitude"))
        if (
            data.get("vehicleId") != s["vehicleId"]
            or not _same_time(data.get("queryAt"), s["queryAt"])
            or data.get("evidenceDigest") != s["digest"]
            or not coords
            or p.get("coordinateSystem") != "WGS84"
            or data.get("state") not in ("RECENT_VALID", "LAST_KNOWN")
        ):
            raise _map_error(409, "cvci_map_evidence_changed", "Position changed.")
        return [_feature(s, {"type": "Point", "coordinates": coords}, "WGS84", eventTime=p["eventTime"], status=data["state"])]
    shape = geometry(s["field"], data.get("values", {}))
    if not shape or data.get("subject") != s["subject"] or digest([data.get("name", "")[:128], *shape]) != s["digest"]:
        raise _map_error(409, "cvci_map_evidence_changed", "Archive geometry changed.")
    g, crs = shape
    caption = {"geometry": "正式位置", "rawFenceCoordinates": "原始围栏", "location": "资料点", "parkingLocation": "停车场资料点"}[s["field"]]
    return [{**_feature(s, g, crs), "label": f"{s['label']} · {caption}"}]


async def answer_map_response(request, owner, thread, map_id, entry, messages):
    from app.gateway.routers.cvci_maps import _NO_STORE, _browser_key, _map_error, _map_not_found

    def stamped(m):
        if isinstance(m, AIMessage):
            return m.id == entry["messageId"] and m.additional_kwargs.get(CVCI_MAP_MARKER) == {"version": 2, "mapId": map_id}
        return isinstance(m, dict) and m.get("type") == "ai" and m.get("id") == entry["messageId"] and (m.get("additional_kwargs") or {}).get(CVCI_MAP_MARKER) == {"version": 2, "mapId": map_id}

    if not any(stamped(m) for m in messages):
        present = any((m.get("id") if isinstance(m, dict) else getattr(m, "id", None)) == entry["messageId"] for m in messages)
        if present or request is None or not await archived_answer_matches(request, owner, thread, entry):
            raise _map_not_found()
    public = []
    checked = {}
    for f in entry["public"]:
        names = tuple(f.get("_attachments", []))
        if names and names not in checked:
            try:
                checked[names] = await asyncio.to_thread(_check_attachment, owner, thread, names)
            except (OSError, ValueError):
                checked[names] = False
        if not names or checked[names]:
            public.append({k: v for k, v in f.items() if k != "_attachments"})
    features = list(public)
    omitted = entry["omitted"] + len(entry["public"]) - len(features)
    errors = []
    if entry["sources"]:
        sem = asyncio.Semaphore(4)

        async def one(s):
            async with sem:
                try:
                    with answer_map_reader_scope(request, ExtensionPrincipal(owner), s["tool"]) as reader:
                        if reader is None:
                            return 403, []
                        return 200, await _resolve(reader, s)
                except HTTPException as e:
                    return e.status_code, []
                except HostCapabilityError as e:
                    return (403 if e.code in ("mcp_read_session_unavailable", "mcp_read_access_denied") else 502), []
                except (KeyError, TypeError, ValueError):
                    return 502, []

        for code, fs in await asyncio.gather(*(one(s) for s in entry["sources"])):
            if code != 200:
                errors.append(code)
                omitted += 1
            else:
                features.extend(fs)
    if errors and not features:
        code = 403 if 403 in errors else 409 if 409 in errors else 502
        raise _map_error(code, "cvci_map_unavailable", "Map data is no longer available.")
    key = await asyncio.to_thread(_browser_key)
    config = {"available": True, "provider": "AMAP", "browserKey": key, "securityProxyPath": "/_AMapService", "validatedBounds": [118, 27, 123, 31.5]} if key else None
    return JSONResponse({"schemaVersion": 2, "features": features, "omittedCount": omitted, "config": config}, headers=_NO_STORE)
