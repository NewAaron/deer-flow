"""Attach a chat receipt to a validated result from the deployment's CVCI MCP."""

from collections.abc import Awaitable, Callable, Mapping
from uuid import uuid4

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from pydantic import ValidationError

from deerflow.agents.cvci_permit_originals import (
    CVCI_PERMIT_ORIGINAL_CHANNEL,
    CVCI_PERMIT_ORIGINAL_MARKER,
    CVCI_PERMIT_ORIGINAL_TOOL,
    CVCI_PERMIT_ORIGINAL_TRUST_TAG,
    PermitOriginal,
)
from deerflow.mcp.trusted_auth import has_cvci_ticket_provider


class CvciPermitOriginalMiddleware(AgentMiddleware):
    def wrap_tool_call(self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], ToolMessage | Command]) -> ToolMessage | Command:
        return self._capture(request, handler(request))

    async def awrap_tool_call(self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]]) -> ToolMessage | Command:
        return self._capture(request, await handler(request))

    @staticmethod
    def _capture(request: ToolCallRequest, result: ToolMessage | Command) -> ToolMessage | Command:
        if not isinstance(result, ToolMessage) or result.status != "success" or not has_cvci_ticket_provider():
            return result
        if (getattr(request.tool, "metadata", None) or {}).get(CVCI_PERMIT_ORIGINAL_TRUST_TAG) is not True:
            return result
        thread_id = request.runtime.config.get("configurable", {}).get("thread_id")
        if not isinstance(thread_id, str) or not thread_id:
            return result
        payload = result.artifact.get("structured_content") if isinstance(result.artifact, Mapping) else None
        if not isinstance(payload, Mapping) or type(payload.get("schemaVersion")) is not int or payload["schemaVersion"] != 1 or payload.get("status") != "OK":
            return result
        invalid = result.model_copy(update={"content": "CVCI 返回的核准原件信息无效，请重新查询。", "status": "error", "artifact": None})
        try:
            original = PermitOriginal.model_validate(payload.get("data"))
        except ValidationError:
            return invalid
        subject = request.tool_call["args"].get("subject")
        if not isinstance(subject, Mapping) or (subject.get("kind"), subject.get("permitKind"), subject.get("id")) != ("PERMIT", original.permitKind, original.permitId):
            return invalid

        document_id = str(uuid4())
        marker = {
            "version": 1,
            "documentId": document_id,
            **original.model_dump(exclude={"permitId", "fileId"}),
            "permitCode": original.permitCode or "",
        }
        message = result.model_copy(
            update={
                "name": CVCI_PERMIT_ORIGINAL_TOOL,
                "content": "已添加核准原件卡片，可在对话中预览或下载。",
                "additional_kwargs": {**result.additional_kwargs, CVCI_PERMIT_ORIGINAL_MARKER: marker},
                "artifact": None,
            }
        )
        return Command(
            update={
                "messages": [message],
                CVCI_PERMIT_ORIGINAL_CHANNEL: {document_id: {"threadId": thread_id, **original.model_dump()}},
            }
        )
