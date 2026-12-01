"""Convert trusted CVCI passage metadata into a scoped chat card."""

from collections.abc import Awaitable, Callable, Mapping
from uuid import uuid4

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from pydantic import ValidationError

from deerflow.agents.cvci_passage_images import (
    CVCI_PASSAGE_IMAGES_CHANNEL,
    CVCI_PASSAGE_IMAGES_MARKER,
    CVCI_PASSAGE_IMAGES_TOOL,
    CVCI_PASSAGE_IMAGES_TRUST_TAG,
    PassageImages,
)
from deerflow.mcp.trusted_auth import has_cvci_ticket_provider


class CvciPassageImagesMiddleware(AgentMiddleware):
    """Accept cards only from an authenticated deployment-owned CVCI tool call."""

    def wrap_tool_call(self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], ToolMessage | Command]) -> ToolMessage | Command:
        return self._capture(request, handler(request))

    async def awrap_tool_call(self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]]) -> ToolMessage | Command:
        return self._capture(request, await handler(request))

    @staticmethod
    def _capture(request: ToolCallRequest, result: ToolMessage | Command) -> ToolMessage | Command:
        if not isinstance(result, ToolMessage):
            return result
        if (getattr(request.tool, "metadata", None) or {}).get(CVCI_PASSAGE_IMAGES_TRUST_TAG) is not True:
            if CVCI_PASSAGE_IMAGES_MARKER in result.additional_kwargs:
                kwargs = {key: value for key, value in result.additional_kwargs.items() if key != CVCI_PASSAGE_IMAGES_MARKER}
                return result.model_copy(update={"additional_kwargs": kwargs})
            return result

        unavailable = result.model_copy(
            update={"content": "CVCI 过车图片暂时无法读取。", "status": "error", "artifact": None, "additional_kwargs": {}},
        )
        thread_id = request.runtime.config.get("configurable", {}).get("thread_id")
        if result.status != "success" or not has_cvci_ticket_provider() or not isinstance(thread_id, str) or not thread_id:
            return unavailable
        payload = result.artifact.get("structured_content") if isinstance(result.artifact, Mapping) else None
        if not isinstance(payload, Mapping) or type(payload.get("schemaVersion")) is not int or payload["schemaVersion"] != 1:
            return unavailable
        if payload.get("status") == "NO_RESULTS":
            return result.model_copy(update={"content": "该过车记录暂无可查看的抓拍图片。", "artifact": None, "additional_kwargs": {}})
        if payload.get("status") != "OK":
            return unavailable
        try:
            passage = PassageImages.model_validate(payload.get("data"))
        except ValidationError:
            return unavailable
        if request.tool_call["args"].get("passageId") != passage.passageId:
            return unavailable

        card_id = str(uuid4())
        marker = {"version": 1, "cardId": card_id, **passage.model_dump(exclude={"passageId"})}
        message = result.model_copy(
            update={
                "name": CVCI_PASSAGE_IMAGES_TOOL,
                "content": "已添加过车抓拍图片卡片，可在对话中切换查看。",
                "additional_kwargs": {CVCI_PASSAGE_IMAGES_MARKER: marker},
                "artifact": None,
            }
        )
        return Command(
            update={
                "messages": [message],
                CVCI_PASSAGE_IMAGES_CHANNEL: {card_id: {"threadId": thread_id, **passage.model_dump()}},
            }
        )
