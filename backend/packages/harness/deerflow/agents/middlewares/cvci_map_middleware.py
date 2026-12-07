"""Record the evidence reference after a trusted CVCI trajectory read."""

from collections.abc import Awaitable, Callable

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.config import get_config
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from deerflow.agents.answer_map import CANDIDATES, TRUST, candidates, finalize
from deerflow.agents.cvci_maps import CVCI_MAP_SOURCES_CHANNEL, CVCI_TRAJECTORY_TRUST_TAG, answer_maps_enabled, read_trajectory_reference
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
        metadata = getattr(request.tool, "metadata", None) or {}
        if not metadata.get(TRUST) and metadata.get(CVCI_TRAJECTORY_TRUST_TAG) is not True:
            return result
        thread_id = request.runtime.config.get("configurable", {}).get("thread_id")
        turn = next((item for item in reversed(request.state.get("messages", [])) if isinstance(item, HumanMessage) and item.id), None)
        if not thread_id or turn is None:
            return result
        update = {}
        reference = read_trajectory_reference(result.artifact, thread_id=thread_id, turn_id=turn.id) if metadata.get(CVCI_TRAJECTORY_TRUST_TAG) is True else None
        if reference:
            source_id, source = reference
            update[CVCI_MAP_SOURCES_CHANNEL] = {source_id: source}
        if answer_maps_enabled() and metadata.get(TRUST) and isinstance(result.artifact, dict):
            try:
                rows = candidates(metadata[TRUST], result.artifact.get("structured_content"))
            except (AttributeError, KeyError, TypeError, ValueError):
                # The query result is still usable when optional geometry is malformed.
                rows = []
            if rows:
                update[CANDIDATES] = {r["id"]: {**r, "threadId": thread_id, "turnId": turn.id} for r in rows}
        return Command(update={"messages": [result], **update}) if update else result

    def after_agent(self, state, runtime):
        if not answer_maps_enabled():
            return None
        context = runtime.context or {}
        cfg = get_config().get("configurable", {})
        if cfg.get("is_subagent") or cfg.get("channel_name") or cfg.get("non_interactive") or context.get("is_subagent"):
            return None
        return finalize(state, cfg.get("thread_id") or context.get("thread_id"))

    async def aafter_agent(self, state, runtime):
        return self.after_agent(state, runtime)
