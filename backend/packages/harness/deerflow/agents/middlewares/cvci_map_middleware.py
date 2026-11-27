"""Record the evidence reference after a trusted CVCI trajectory read."""

from collections.abc import Awaitable, Callable

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from deerflow.agents.cvci_maps import CVCI_MAP_SOURCES_CHANNEL, CVCI_TRAJECTORY_TRUST_TAG, read_trajectory_reference
from deerflow.mcp.trusted_auth import has_cvci_ticket_provider


class CvciMapMiddleware(AgentMiddleware):
    def wrap_tool_call(self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], ToolMessage | Command]) -> ToolMessage | Command:
        return self._capture(request, handler(request))

    async def awrap_tool_call(self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]]) -> ToolMessage | Command:
        return self._capture(request, await handler(request))

    @staticmethod
    def _capture(request: ToolCallRequest, result: ToolMessage | Command) -> ToolMessage | Command:
        if not isinstance(result, ToolMessage) or result.status != "success" or not has_cvci_ticket_provider():
            return result
        if (getattr(request.tool, "metadata", None) or {}).get(CVCI_TRAJECTORY_TRUST_TAG) is not True:
            return result
        thread_id = request.runtime.config.get("configurable", {}).get("thread_id")
        turn = next((item for item in reversed(request.state.get("messages", [])) if isinstance(item, HumanMessage) and item.id), None)
        if not thread_id or turn is None:
            return result
        reference = read_trajectory_reference(result.artifact, thread_id=thread_id, turn_id=turn.id)
        if reference is None:
            return result
        source_id, source = reference
        return Command(update={"messages": [result], CVCI_MAP_SOURCES_CHANNEL: {source_id: source}})
