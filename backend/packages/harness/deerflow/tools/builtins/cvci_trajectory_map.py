"""Present a conversation-scoped CVCI trajectory as an in-chat map."""

from datetime import datetime
from typing import Literal
from uuid import uuid4

from langchain.tools import tool
from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.types import Command

from deerflow.agents.answer_map import requests_layered_trajectory
from deerflow.agents.cvci_maps import CVCI_MAP_MARKER, CVCI_MAP_SOURCES_CHANNEL, CVCI_MAPS_CHANNEL, answer_maps_enabled, cvci_maps_enabled
from deerflow.mcp.trusted_auth import has_cvci_ticket_provider
from deerflow.tools.types import Runtime
from deerflow.utils.llm_text import extract_response_text


@tool
def cvci_present_trajectory_map(runtime: Runtime, mode: Literal["returned", "complete"] = "returned", source_id: str | None = None) -> str | Command:
    """Show only a CVCI trajectory in the current chat when the user asks for a trajectory map.

    Use returned for "these points" and complete when the user explicitly wants the full trajectory.
    Use the latest matching CVCI trajectory query, or pass a source_id from a tool result after resolving ambiguity.
    If the tool asks for a trajectory query, first call the CVCI trajectory tool using the confirmed vehicle and time range.
    For requests to overlay other layers, query their data in the same turn and let the answer map display them together.
    """
    thread_id = runtime.config.get("configurable", {}).get("thread_id")
    if not cvci_maps_enabled() or not has_cvci_ticket_provider() or not thread_id or not runtime.tool_call_id:
        return "地图需要当前 CVCI 登录会话。"
    if answer_maps_enabled():
        turn = next((m for m in reversed(runtime.state.get("messages", [])) if isinstance(m, HumanMessage) and not m.additional_kwargs.get("hide_from_ui")), None)
        if turn and requests_layered_trajectory(extract_response_text(turn.content)):
            return "叠加请求由回答中的高德地图统一展示。请在本轮查询所需图层，最终答复列明已查询的车辆、路线、围栏或点位名称。"
    sources = {key: value for key, value in runtime.state.get(CVCI_MAP_SOURCES_CHANNEL, {}).items() if value["threadId"] == thread_id}
    if not sources:
        return "该聊天还没有可引用的 CVCI 轨迹结果。请先查询已确认车辆和时段的轨迹。"

    if source_id is not None:
        source = sources.get(source_id)
        if source is None:
            return "该轨迹引用不在当前聊天内，请先确认车辆和时间范围。"
    else:
        ordered = sorted(sources.items(), key=lambda pair: datetime.fromisoformat(pair[1]["queryAt"]))
        latest = ordered[-1][1]
        candidates = {}
        for key, item in ordered:
            if item["turnId"] == latest["turnId"]:
                candidates[item["vehicleId"], item["from"], item["until"]] = (key, item)
        if len(candidates) > 1:
            labels = [f"{item['plateNumber'] or '未登记车牌'} {item['from']} 至 {item['until']} (source_id={key})" for key, item in candidates.values()]
            return "上一轮有多份轨迹，请让用户选择，或使用用户已明确指定的轨迹引用。\n" + "\n".join(labels)
        source = latest

    reference = {key: source[key] for key in ("threadId", "vehicleId", "from", "until", "queryAt", "evidenceDigest")}
    if mode == "returned":
        if not source["returnedPointCount"]:
            return "这次查询只返回了统计信息。请先获取点位，或在用户要求完整轨迹时使用 complete。"
        reference["pointLimit"] = source["returnedPointCount"]
    map_id = str(uuid4())
    return Command(
        update={
            CVCI_MAPS_CHANNEL: {map_id: reference},
            "messages": [
                ToolMessage(
                    name="cvci_present_trajectory_map",
                    content="已添加高德轨迹地图卡片。地图会按当前权限读取并显示点位。",
                    tool_call_id=runtime.tool_call_id,
                    additional_kwargs={CVCI_MAP_MARKER: {"version": 1, "mapId": map_id}},
                )
            ],
        }
    )
