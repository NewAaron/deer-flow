"""Build an owner-scoped map receipt from the visible answer and trusted query results."""

import hashlib
import json
import math
import re
from collections.abc import Mapping
from uuid import NAMESPACE_URL, uuid5

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from deerflow.agents.cvci_maps import CVCI_MAP_MARKER, CVCI_MAPS_CHANNEL, _is_uuid
from deerflow.utils.llm_text import extract_response_text, strip_think_blocks

CANDIDATES = "cvci_answer_map_sources"
ARCHIVE_READ = "cvci_get_archive_map_geometry"
POSITION = "cvci_get_vehicle_position"
ARCHIVE = "cvci_get_archive_facts"
TRAJECTORY = "cvci_get_vehicle_trajectory"
TRUST = "deerflow_cvci_map_source"
SYSTEMS = {"WGS84", "GCJ02"}
SPATIAL = {"SITE": "spatial", "DISPOSAL": "spatial", "DEVICE": "device-location", "ENTERPRISE": "parking", "CHECKPOINT": "basic", "REGION": "basic", "ROUTE": "basic"}
FIELDS = {"geometry": ("geometry",), "rawFenceCoordinates": ("rawFenceCoordinates",), "location": ("longitude", "latitude", "pointCoordinateSystem"), "parkingLocation": ("parkingLongitude", "parkingLatitude", "parkingCoordinateSystem")}
NUM = r"[-+]?(?:\d{1,3}(?:\.\d+)?|\.\d+)"
LON = r"(?:经度|longitude|lon|lng)"
LAT = r"(?:纬度|latitude|lat)"
SEP = r"\s*[:：=]?\s*"
JOIN = r"[\s,，、;；/()（）]*"
PAIR = re.compile(rf"(?:{LON}{SEP}(?P<x>{NUM}){JOIN}{LAT}{SEP}(?P<y>{NUM})|{LAT}{SEP}(?P<b>{NUM}){JOIN}{LON}{SEP}(?P<a>{NUM}))", re.I)
DIRECTIONS = re.compile(rf"(?P<v>{NUM})\s*°?\s*(?P<dir>[NSEW])\b", re.I)
ZH_DIR = re.compile(rf"(东经|西经|北纬|南纬){SEP}({NUM})\s*°?")
DATE_SYS = re.compile(r"(?<![a-z0-9])(WGS\s*[- ]?84|GCJ\s*[- ]?0?2)(?![a-z0-9])", re.I)
TABLE_AXIS_PREFIX = rf"(?:(?:原值|原始)\s*|{DATE_SYS.pattern}\s*)?"
LOCATION = re.compile(r"位置|坐标|经纬|地图|定位|轨迹|路线|围栏|在哪|哪里|location|coordinate|trajectory|polygon|route", re.I)
MAP_REQUEST = re.compile(r"地图|高德|上图|叠加|叠图|同图|同一张图|标在|标到|标出来|绘制|可视化|(?:一起|同时)(?:展示|显示)|\bmap\b", re.I)
TRACK = re.compile(r"轨迹|\b(?:trajectory|gps track)\b", re.I)
OTHER_MAP_LAYER = re.compile(r"路线|线路|围栏|边界|多边形|卡口|出入口|位置点|坐标点|标记点|[和与及、]点位|\b(?:route|fence|boundary|polygon|checkpoint|marker|point of interest)\b", re.I)
FULL_TRACK = re.compile(r"完整轨迹|完整行车轨迹|全量轨迹|全部点|全程轨迹|\bfull (?:trajectory|track)\b", re.I)
TRACK_SAMPLE = re.compile(r"采样|抽样|这些点|这几个点|已返回|前\s*\d+\s*个?点|最多\s*\d+\s*个?点|\bsample[ds]?\b", re.I)


def requests_layered_trajectory(question: str) -> bool:
    """Keep compound requests on the answer map instead of the trajectory-only card."""
    return bool(MAP_REQUEST.search(question) and TRACK.search(question) and OTHER_MAP_LAYER.search(question))


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def datum(text):
    names = {re.sub(r"[\s-]", "", m[0]).upper().replace("GCJ2", "GCJ02") for m in DATE_SYS.finditer(text)}
    return names.pop() if len(names) == 1 else None


def pair(x, y):
    if type(x) not in (int, float) or type(y) not in (int, float):
        return None
    return [x, y] if -180 <= x <= 180 and -90 <= y <= 90 and math.isfinite(x) and math.isfinite(y) else None


def point_keys(p):
    return [digest([f"{v:.{n}f}" for v in p]) for n in (4, 5, 6, 7)]


def _json_points(text, default_system):
    """Read explicit coordinate fields and Point/MultiPoint from a JSON answer."""
    chunks = re.findall(r"^`{3}(?:json|geojson)?\s*\n(.*?)\n`{3}\s*$", text, re.I | re.S | re.M)
    if not chunks and text.lstrip().startswith(("{", "[")):
        chunks = [text]
    for chunk in chunks:
        try:
            root = json.loads(chunk)
        except (ValueError, RecursionError):
            continue
        stack = [(root, default_system, "")]
        while stack:
            value, crs, label = stack.pop()
            if isinstance(value, list):
                stack.extend((item, crs, label) for item in reversed(value) if isinstance(item, (list, dict)))
                continue
            if not isinstance(value, dict):
                continue
            keys = {key.lower(): val for key, val in value.items()}
            props = value.get("properties")
            name = keys.get("name") or keys.get("名称") or keys.get("label") or (props.get("name") if isinstance(props, dict) else None)
            label = name[:128] if isinstance(name, str) else label
            declared = next((keys[k] for k in ("coordinatesystem", "crs", "坐标系") if k in keys), None)
            if declared is not None:
                crs = datum(declared) if isinstance(declared, str) else None
            if value.get("type") in ("Point", "MultiPoint"):
                ps = [value.get("coordinates")] if value["type"] == "Point" else value.get("coordinates")
                if isinstance(ps, list):
                    for xy in ps:
                        if isinstance(xy, list) and len(xy) in (2, 3) and (p := pair(*xy[:2])):
                            yield p, crs, label
            else:
                x = next((keys[k] for k in ("经度", "longitude", "lng", "lon") if k in keys), None)
                y = next((keys[k] for k in ("纬度", "latitude", "lat") if k in keys), None)
                if p := pair(x, y):
                    yield p, crs, label
                stack.extend((v, crs, label) for k, v in reversed(list(value.items())) if k not in ("properties", "crs") and isinstance(v, (list, dict)))


def text_points(text, default_system=None):
    """Parse paired fields or unambiguous table columns; never pair unrelated numbers."""
    rows, columns, seen = [], None, set()
    doc_system = datum(text) if DATE_SYS.search(text) else default_system
    # Common vertical key/value lists, including two-column Markdown tables. Only
    # join adjacent coordinate-only rows, so unrelated entities cannot be paired.
    axis_only = re.compile(rf"^[\s|*_\x60\-]*(?P<axis>{LON}|{LAT})[\s*_\x60]*[:：=|]\s*(?P<value>{NUM})\s*[°|*_\x60]*\s*$", re.I)
    lines = []
    pending = None
    for line in text.splitlines():
        item = axis_only.fullmatch(line)
        if pending is not None and item and bool(re.fullmatch(LON, item["axis"], re.I)) != bool(re.fullmatch(LON, pending["axis"], re.I)):
            lines.append(f"{pending['axis']} {pending['value']}, {item['axis']} {item['value']}")
            pending = None
        else:
            if pending is not None:
                lines.append(pending[0])
            pending = item
            if not item:
                lines.append(line)
    if pending is not None:
        lines.append(pending[0])
    for row in lines:
        line = row.replace("**", "").replace("\x60", "").strip()
        cells = [s.strip() for s in line.strip("|").split("|")]
        coords = []
        name = ""
        if len(cells) >= 2:
            lng = next((i for i, s in enumerate(cells) if re.fullmatch(TABLE_AXIS_PREFIX + LON + r"(?:\s*[（(].*?[)）])?", s, re.I)), None)
            lat = next((i for i, s in enumerate(cells) if re.fullmatch(TABLE_AXIS_PREFIX + LAT + r"(?:\s*[（(].*?[)）])?", s, re.I)), None)
            if lng is not None and lat is not None:
                label_idx = next((i for i, s in enumerate(cells) if re.fullmatch("名称|地名|标签|地点|地点名称|位置|位置名称|点位|name|label", s, re.I)), None)
                columns = (lng, lat, label_idx, datum(line))
                continue
            if columns:
                a, b, k, header_system = columns
                if max(a, b) < len(cells) and all(re.fullmatch(NUM, cells[i]) for i in (a, b)):
                    coords.append((float(cells[a]), float(cells[b])))
                    name = cells[k][:128] if k is not None and k < len(cells) else ""
        else:
            columns = None
        for m in PAIR.finditer(line):
            prefix = DATE_SYS.sub("", line[: m.start()]).strip(" *#-:：，,（()）")
            if not name and prefix and len(prefix) <= 40 and not any(c in prefix for c in "|，,：:；;") and not re.search(r"经纬|坐标系|^坐标$|提供|回复|如下", prefix):
                name = prefix
            coords.append((float(m["x"] or m["a"]), float(m["y"] or m["b"])))
        zh = list(ZH_DIR.finditer(line))
        for u, v in zip(zh[::2], zh[1::2]):
            if not re.fullmatch(JOIN, line[u.end() : v.start()]):
                continue
            z = {("x" if m[1].endswith("经") else "y"): float(m[2]) * (-1 if m[1] in ("西经", "南纬") else 1) for m in (u, v)}
            if len(z) == 2:
                coords.append((z["x"], z["y"]))
        dirs = list(DIRECTIONS.finditer(line))
        for first, second in zip(dirs[::2], dirs[1::2]):
            if not re.fullmatch(JOIN, line[first.end() : second.start()]):
                continue
            values = {("x" if m["dir"].upper() in "WE" else "y"): float(m["v"]) * (-1 if m["dir"].upper() in "WS" else 1) for m in (first, second)}
            if len(values) == 2:
                coords.append((values["x"], values["y"]))
        # A coordinate system plus an explicitly named coordinate pair defines longitude first.
        for m in re.finditer(rf"(?:经纬度|经纬坐标|lng\s*[,/]\s*lat|longitude\s*[,/]\s*latitude){SEP}[\[(（]?\s*({NUM})\s*[,，]\s*({NUM})", line, re.I):
            coords.append((float(m[1]), float(m[2])))
        system = datum(line) or (columns[3] if columns else None) or doc_system
        for x, y in coords:
            p = pair(x, y)
            if p and (x, y, system, name) not in seen:
                seen.add((x, y, system, name))
                rows.append((p, system, name))
    for p, system, name in _json_points(text, doc_system):
        key = (*p, system, name)
        if key not in seen:
            rows.append((p, system, name))
            seen.add(key)
    # The answer may repeat its table as prose. An unlabeled instance adds no
    # location when the same point is also named. Preserve distinct named places.
    named = {(*p, system) for p, system, name in rows if name}
    unique = {}
    for p, system, name in rows:
        if name or (*p, system) not in named:
            unique.setdefault((*p, system, " ".join(name.split()).casefold()), (p, system, name))
    return list(unique.values())


def extent(g):
    """Bound derived text matching without storing private vertex lists in the receipt."""
    coords = g["coordinates"]
    ps = [coords] if g["type"] == "Point" else coords if g["type"] == "LineString" else (p for ring in coords for p in ring)
    box = None
    for x, y in ps:
        box = [x, y, x, y] if box is None else [min(box[0], x), min(box[1], y), max(box[2], x), max(box[3], y)]
    return box


def geometry(field, values):
    if field in ("location", "parkingLocation"):
        a, b, c = FIELDS[field]
        p = pair(values.get(a), values.get(b))
        return ({"type": "Point", "coordinates": p}, values[c]) if p and values.get(c) in SYSTEMS else None
    g = values.get(field)
    if not isinstance(g, dict) or g.get("coordinateSystem") not in SYSTEMS:
        return None
    kind, coords = g.get("type"), g.get("coordinates")

    def valid(p):
        return isinstance(p, list) and len(p) == 2 and pair(*p) is not None

    def line(ps):
        return isinstance(ps, list) and len(ps) >= 2 and all(valid(p) for p in ps)

    if not ((kind == "Point" and valid(coords)) or (kind == "LineString" and line(coords)) or (kind == "Polygon" and isinstance(coords, list) and coords and all(line(r) and len(r) >= 4 and r[0] == r[-1] for r in coords))):
        return None
    return {"type": kind, "coordinates": coords}, g["coordinateSystem"]


def candidates(tool, payload):
    if not isinstance(payload, Mapping) or payload.get("status") != "OK" or payload.get("schemaVersion") != 1 or not _is_uuid(payload.get("traceId")):
        return []
    data = payload.get("data")
    if not isinstance(data, dict):
        return []
    sid = payload["traceId"]
    out = []
    if tool == ARCHIVE:
        subject = data.get("subject", {})
        kind = subject.get("kind") if isinstance(subject, dict) else None
        if kind not in SPATIAL or not _is_uuid(subject.get("id")):
            return []
        name = ""
        vals = {}
        for section in data.get("sections", []):
            if not isinstance(section, dict):
                continue
            for f in section.get("fields", []):
                if not isinstance(f, dict):
                    continue
                if section.get("key") == "basic" and f.get("key") == "name" and isinstance(f.get("value"), str):
                    name = f["value"][:128]
                if section.get("key") == SPATIAL[kind] and isinstance(f.get("key"), str):
                    vals[f["key"]] = f.get("value")
        for field in FIELDS:
            shape = geometry(field, vals)
            if not shape:
                continue
            g, crs = shape
            out.append(
                {
                    "id": sid + ":" + field,
                    "tool": tool,
                    "subject": {"kind": kind, "id": subject["id"]},
                    "field": field,
                    "label": name,
                    "digest": digest([name, g, crs]),
                    "keys": point_keys(g["coordinates"]) if g["type"] == "Point" else [],
                    "shape": g["type"],
                    "bounds": extent(g),
                }
            )
    elif tool in (POSITION, TRAJECTORY):
        if not _is_uuid(data.get("vehicleId")) or not re.fullmatch(r"[a-f0-9]{64}", str(data.get("evidenceDigest", ""))) or not isinstance(data.get("queryAt"), str):
            return []
        entry = {"id": sid, "tool": tool, "vehicleId": data["vehicleId"], "queryAt": data["queryAt"], "digest": data["evidenceDigest"], "label": str(data.get("plateNumber") or "")[:128], "keys": []}
        if tool == POSITION:
            p = data.get("point") or {}
            coords = pair(p.get("longitude"), p.get("latitude")) if isinstance(p, dict) else None
            if data.get("state") not in ("RECENT_VALID", "LAST_KNOWN") or not coords or p.get("coordinateSystem") != "WGS84":
                return []
            entry["keys"] = point_keys(coords)
            entry["bounds"] = [*coords, *coords]
        else:
            count = data.get("returnedPointCount")
            if data.get("state") != "READY" or type(count) is not int or not 1 <= count <= 200:
                return []
            ps = [p for row in data.get("points", []) if isinstance(row, dict) and (p := pair(row.get("longitude"), row.get("latitude")))]
            entry["bounds"] = extent({"type": "LineString", "coordinates": ps})
            entry.update({"from": data["from"], "until": data["until"], "pointLimit": count})
        out.append(entry)
    return out


def attachment_points(messages):
    """Recover page and ownership references from actual attachment reads."""
    refs = {}
    for msg in messages:
        if not isinstance(msg, ToolMessage) or msg.name != "cvci_read_attachment" or msg.status != "success":
            continue
        try:
            payload = json.loads(extract_response_text(msg.content))
        except (ValueError, TypeError):
            continue
        if not isinstance(payload, dict) or payload.get("status") not in ("ok", "partial") or not isinstance(payload.get("filename"), str):
            continue
        filename = payload["filename"]
        for page in payload.get("pages", []) or [payload]:
            if not isinstance(page, dict) or not isinstance(page.get("text"), str):
                continue
            for point, sys, label in text_points(page["text"]):
                for key in point_keys(point):
                    refs[key] = (filename, page.get("page"), sys, label)
    return refs


def finalize(state, thread):
    messages = state.get("messages", [])
    if not thread or not messages or not isinstance(messages[-1], AIMessage):
        return None
    answer = messages[-1]
    turn_index = next((i for i in reversed(range(len(messages) - 1)) if isinstance(messages[i], HumanMessage) and not messages[i].additional_kwargs.get("hide_from_ui")), None)
    if turn_index is None or answer.tool_calls or not answer.id or answer.additional_kwargs.get("hide_from_ui"):
        return None
    turn = messages[turn_index]
    if not turn.id or any(isinstance(m, ToolMessage) and m.additional_kwargs.get(CVCI_MAP_MARKER) for m in messages[turn_index + 1 :]):
        return None
    body = strip_think_blocks(extract_response_text(answer.content))
    if not body.strip():
        return None
    question = strip_think_blocks(extract_response_text(turn.content))
    requested_map = bool(MAP_REQUEST.search(question))
    track_requested = requested_map and bool(TRACK.search(question))
    points = text_points(body, datum(question))
    keys = {key for p, _, _ in points for key in point_keys(p)}
    sources = list(state.get(CANDIDATES, {}).values())
    active = [s for s in sources if s.get("threadId") == thread and s.get("turnId") == turn.id]
    trajectory_count = sum(s["tool"] == TRAJECTORY for s in active)

    # Do not reinterpret protected coordinates copied from this or an earlier tool as public text.
    def business(m):
        return isinstance(m, ToolMessage) and "cvci_" in (m.name or "") and not (m.name or "").endswith(("read_attachment", "export_report"))

    def unindexed_history(m):
        if not business(m):
            return False
        # Historical cards created before automatic receipts have no safe coordinate index.
        if not (m.name or "").endswith((ARCHIVE, POSITION, TRAJECTORY)):
            return False
        art = m.artifact if isinstance(m.artifact, dict) else {}
        payload = art.get("structured_content")
        sid = payload.get("traceId") if isinstance(payload, dict) else None
        return not sid or not any(s["id"].split(":")[0] == sid for s in sources)

    protected = any(business(m) for m in messages[turn_index + 1 :]) or bool(active) or any(unindexed_history(m) for m in messages[:turn_index])
    chosen = []
    for s in active:
        name = s["label"]
        matched = bool(keys.intersection(s["keys"]))
        mentioned = bool(name and name.casefold() in body.casefold())
        if s["tool"] == TRAJECTORY:
            matched = bool((track_requested or (LOCATION.search(body) and TRACK.search(body))) and (mentioned or trajectory_count == 1))
        elif s.get("shape") in ("LineString", "Polygon"):
            matched = mentioned and (requested_map or bool(OTHER_MAP_LAYER.search(body)))
        elif requested_map and mentioned:
            matched = True
        if matched and not mentioned and s["keys"]:
            # Coincident or rounded points can belong to different named entities.
            peers = [o for o in active if o["id"] != s["id"] and keys.intersection(s["keys"]).intersection(o["keys"]) and o["label"] != name]
            if peers:
                matched = False
        if matched:
            chosen.append({k: v for k, v in s.items() if k not in ("keys", "threadId", "turnId", "bounds")})
    public = []
    missing = 0
    attachments = attachment_points(messages)
    current_files = [f.get("filename") for f in (turn.additional_kwargs.get("files") or []) if isinstance(f, dict) and isinstance(f.get("filename"), str)]
    chosen = list({digest({k: v for k, v in s.items() if k != "id"}): s for s in chosen}.values())
    layered = requests_layered_trajectory(question) or any(s["tool"] != TRAJECTORY for s in chosen)
    if requested_map and (FULL_TRACK.search(question) or (layered and not TRACK_SAMPLE.search(question))):
        for s in chosen:
            if s["tool"] == TRAJECTORY:
                # The map reader can retrieve full observations without widening the model-visible query.
                s.pop("pointLimit", None)
    demonstrated = {tuple(p) for p, crs, _ in text_points(question) if crs}
    protected_keys = {k for s in sources for k in s["keys"]}
    for p, crs, name in points:
        pk = point_keys(p)
        file_ref = next((attachments[k] for k in reversed(pk) if k in attachments), None)
        bounded = any(b[0] - 0.00005 <= p[0] <= b[2] + 0.00005 and b[1] - 0.00005 <= p[1] <= b[3] + 0.00005 for s in sources if (b := s.get("bounds")))
        if protected_keys.intersection(pk) or bounded or (protected and tuple(p) not in demonstrated and not file_ref):
            continue
        crs = crs or (file_ref[2] if file_ref else None)
        if not crs:
            missing += 1
            continue
        feature = {"id": "answer-" + str(len(public) + 1), "label": name or "答复坐标 " + str(len(public) + 1), "coordinateSystem": crs, "geometry": {"type": "Point", "coordinates": p}}
        if file_ref:
            filename, page, _, label = file_ref
            feature["label"] = f"{name or label or filename}" + (f" · 第 {page} 页" if type(page) is int else "")
            feature["_attachments"] = [filename]
        elif current_files:
            feature["_attachments"] = current_files
        public.append(feature)
    if not chosen and not public and not missing:
        return None
    map_id = str(uuid5(NAMESPACE_URL, digest([thread, turn.id, answer.id, body, chosen, public, missing])))
    entry = {"version": 2, "answerDigest": digest(body), "threadId": thread, "messageId": answer.id, "sources": chosen, "public": public, "omitted": missing}
    marker = {"version": 2, "mapId": map_id}
    if answer.additional_kwargs.get(CVCI_MAP_MARKER) == marker and state.get(CVCI_MAPS_CHANNEL, {}).get(map_id) == entry:
        return None
    return {CVCI_MAPS_CHANNEL: {map_id: entry}, "messages": [answer.model_copy(update={"additional_kwargs": {**answer.additional_kwargs, CVCI_MAP_MARKER: marker}})]}
