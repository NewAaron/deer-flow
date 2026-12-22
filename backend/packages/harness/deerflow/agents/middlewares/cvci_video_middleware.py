"""Bind a device preview to the trusted tool response in its original chat."""

from collections.abc import Mapping
from typing import Annotated
from uuid import uuid4

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from deerflow.agents.cvci_permit_originals import CanonicalUuid
from deerflow.mcp.trusted_auth import has_cvci_ticket_provider

VIDEO_TOOL = "cvci_preview_device_video"
VIDEO_TRUST = "deerflow_trusted_device_video"
VIDEO_MARKER = "cvci_device_video"
VIDEO_CHANNEL = "cvci_device_video_receipts"
ChannelCode = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_.:-]{1,120}$")]


class DeviceVideo(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    deviceId: CanonicalUuid
    channels: Annotated[list[ChannelCode], Field(min_length=1)]


class CvciVideoMiddleware(AgentMiddleware):
    def wrap_tool_call(self, request, handler):
        return self._capture(request, handler(request))

    async def awrap_tool_call(self, request, handler):
        return self._capture(request, await handler(request))

    @staticmethod
    def _capture(request, result):
        if not isinstance(result, ToolMessage):
            return result
        if (getattr(request.tool, "metadata", None) or {}).get(VIDEO_TRUST) is not True:
            if VIDEO_MARKER in result.additional_kwargs:
                kwargs = dict(result.additional_kwargs)
                kwargs.pop(VIDEO_MARKER)
                return result.model_copy(update={"additional_kwargs": kwargs})
            return result
        rejected = result.model_copy(update={"content": "设备监控查询未成功，请核对权限或重试。", "status": "error", "additional_kwargs": {}, "artifact": None})
        if result.status != "success" or not has_cvci_ticket_provider():
            return rejected
        thread_id = request.runtime.config.get("configurable", {}).get("thread_id")
        payload = result.artifact.get("structured_content") if isinstance(result.artifact, Mapping) else None
        if not thread_id or not isinstance(payload, Mapping) or type(payload.get("schemaVersion")) is not int or payload["schemaVersion"] != 1:
            return rejected
        if payload.get("status") == "NO_RESULTS":
            return result.model_copy(update={"content": "该设备暂无可用的实时监控画面。", "additional_kwargs": {}, "artifact": None})
        if payload.get("status") != "OK":
            return rejected
        try:
            video = DeviceVideo.model_validate(payload.get("data"))
        except ValidationError:
            return result.model_copy(update={"content": "监控通道信息无效，请重新查询。", "status": "error", "artifact": None})
        requested_device = request.tool_call["args"].get("deviceId")
        if not isinstance(requested_device, str) or requested_device.lower() != video.deviceId:
            return result.model_copy(update={"content": "监控设备引用不匹配。", "status": "error", "artifact": None})
        card_id = str(uuid4())
        marker = {"version": 1, "cardId": card_id, **video.model_dump()}
        prompt = "请点击监控卡片播放实时画面。" if len(video.channels) == 1 else "请在监控卡片选择视频并播放实时画面。"
        message = result.model_copy(update={"name": VIDEO_TOOL, "content": prompt, "additional_kwargs": {VIDEO_MARKER: marker}, "artifact": None})
        return Command(update={"messages": [message], VIDEO_CHANNEL: {card_id: {"threadId": thread_id, **video.model_dump()}}})
