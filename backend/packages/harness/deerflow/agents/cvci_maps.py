"""Server-owned trajectory references for the CVCI conversation map."""

import os
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

CVCI_MAP_MARKER = "cvci_map"
CVCI_MAP_READ_TOOL = "cvci_get_vehicle_map_points"
CVCI_TRAJECTORY_TOOL = "cvci_get_vehicle_trajectory"
CVCI_TRAJECTORY_TRUST_TAG = "deerflow_cvci_trajectory"
CVCI_MAPS_CHANNEL = "cvci_maps"
CVCI_MAP_SOURCES_CHANNEL = "cvci_map_sources"
CVCI_MAP_PRIVATE_CHANNELS = frozenset({CVCI_MAPS_CHANNEL, CVCI_MAP_SOURCES_CHANNEL, "cvci_answer_map_sources"})

AMAP_DISPLAY_NOTICE = (
    "聊天地图展示一律使用内嵌的高德地图卡片。需要展示地图、轨迹、路线、围栏或点位时，使用当前会话可用的地图能力。"
    "禁止把地图做成 HTML、图片、附件、外部链接、图表或通过其他底图展示，也不要调用 chart-visualization 的 map 生成器。"
    "仅在明确请求单独展示车辆轨迹时使用 cvci_present_trajectory_map。叠加多个图层时，在本轮读取经过授权的每个对象。"
    "最终答复写明地图涉及的实际对象名称和类型，交由高德地图卡片叠加显示。公开点位注明来源和明确的坐标系。"
    "高德地图不可用、缺少数据或坐标系未确认时，直接说明相应原因。"
)

_DIGEST = re.compile(r"[a-f0-9]{64}")


def cvci_maps_enabled() -> bool:
    from deerflow.mcp.trusted_auth import cvci_oidc_enabled

    return cvci_oidc_enabled() and os.environ.get("DEER_FLOW_CVCI_MAP_ENABLED") == "1"


def answer_maps_enabled() -> bool:
    """Allow operators to disable automatic cards independently of manual trajectory maps."""
    return os.environ.get("DEER_FLOW_ANSWER_MAP_ENABLED") == "1"


def _is_uuid(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def read_trajectory_reference(artifact: Any, *, thread_id: str, turn_id: str) -> tuple[str, dict[str, Any]] | None:
    payload = artifact.get("structured_content") if isinstance(artifact, Mapping) else None
    if not isinstance(payload, Mapping) or payload.get("schemaVersion") != 1 or payload.get("status") != "OK":
        return None
    source_id = payload.get("traceId")
    data = payload.get("data")
    if not _is_uuid(source_id) or not isinstance(data, Mapping) or data.get("state") != "READY":
        return None
    if not _is_uuid(data.get("vehicleId")) or data.get("coordinateSystem") != "WGS84":
        return None
    fields = ("from", "until", "queryAt", "plateNumber", "evidenceDigest")
    if any(not isinstance(data.get(field), str) for field in fields):
        return None
    if not _DIGEST.fullmatch(data["evidenceDigest"]):
        return None
    try:
        start, end, observed = (datetime.fromisoformat(data[field]) for field in ("from", "until", "queryAt"))
        if any(value.tzinfo is None for value in (start, end, observed)) or not start < end <= observed:
            return None
    except ValueError:
        return None
    count = data.get("returnedPointCount")
    if type(count) is not int or not 0 <= count <= 200:
        return None
    return source_id, {
        **{field: data[field] for field in fields},
        "vehicleId": data["vehicleId"],
        "threadId": thread_id,
        "turnId": turn_id,
        "returnedPointCount": count,
    }
