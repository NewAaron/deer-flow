"""Project trusted CVCI metadata to cards; keep playback URLs outside agent state."""

import json
from collections.abc import Mapping
from datetime import datetime
from operator import or_
from typing import Annotated, Any
from uuid import uuid4

from langchain.agents import AgentState
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator

NAMESPACE = "cvci-passage-video"
QUERY = "cvci_query_passages"
PREVIEW = "cvci_preview_passage_video"
MARKER = "deerflow_tool_card"
RECEIPTS = "private_tool_card_receipts"


class Passage(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    passageId: Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,18}$")]
    occurredAt: str
    plate: Annotated[str, StringConstraints(max_length=32)] | None
    sourcePlaceName: Annotated[str, StringConstraints(max_length=200)] | None

    @field_validator("passageId")
    @classmethod
    def valid_id(cls, value):
        if int(value) > 2**63 - 1:
            raise ValueError("Passage ID out of range")
        return value

    @field_validator("occurredAt")
    @classmethod
    def valid_time(cls, value):
        if len(value) > 64 or datetime.fromisoformat(value).tzinfo is None:
            raise ValueError("Capture time requires timezone")
        return value


class Page(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", populate_by_name=True)
    items: Annotated[list[Passage], Field(max_length=100)]
    total: Annotated[int, Field(ge=0)]
    pageNo: Annotated[int, Field(ge=1)]
    pageSize: Annotated[int, Field(ge=1, le=100)]
    hasMore: bool
    start: str = Field(alias="from")
    until: str

    @field_validator("start", "until")
    @classmethod
    def valid_time(cls, value):
        return Passage.valid_time(value)


class PassageCardState(AgentState):
    private_tool_card_receipts: Annotated[dict[str, dict[str, Any]], or_]


class PassageVideoCards(AgentMiddleware):
    state_schema = PassageCardState

    def wrap_tool_call(self, request, handler):
        return self.capture(request, handler(request))

    async def awrap_tool_call(self, request, handler):
        return self.capture(request, await handler(request))

    @staticmethod
    def capture(request, result):
        if not isinstance(result, ToolMessage):
            return result
        kwargs = {key: value for key, value in result.additional_kwargs.items() if key != MARKER}
        identity = (getattr(request.tool, "metadata", None) or {}).get("deerflow_delegated_mcp_tool")
        trusted = isinstance(identity, Mapping) and identity.get("server") == "cvci" and identity.get("tool") in (QUERY, PREVIEW)
        if not trusted:
            marker = result.additional_kwargs.get(MARKER)
            if isinstance(marker, Mapping) and marker.get("namespace") == NAMESPACE:
                return result.model_copy(update={"additional_kwargs": {key: value for key, value in result.additional_kwargs.items() if key != MARKER}})
            return result
        if result.status != "success":
            return result.model_copy(update={"artifact": None, "additional_kwargs": kwargs})
        thread = request.runtime.config.get("configurable", {}).get("thread_id")
        envelope = result.artifact.get("structured_content") if isinstance(result.artifact, Mapping) else None
        if not thread or not isinstance(envelope, Mapping) or type(envelope.get("schemaVersion")) is not int or envelope.get("schemaVersion") != 1 or envelope.get("status") not in ("OK", "NO_RESULTS"):
            return result.model_copy(update={"content": "过车记录暂时无法读取，请重试。", "artifact": None, "additional_kwargs": kwargs})
        try:
            tool = identity["tool"]
            raw = envelope.get("data")
            if tool == QUERY:
                page = Page.model_validate(raw)
                records = page.items
                payload = page.model_dump(by_alias=True)
                payload["kind"] = "list"
            else:
                passage = Passage.model_validate(raw)
                if request.tool_call["args"].get("passageId") != passage.passageId:
                    raise ValueError("Mismatched passage")
                records = [passage]
                payload = {"kind": "video", "items": [], "total": 1, "pageNo": 1, "pageSize": 1, "hasMore": False, "from": passage.occurredAt, "until": passage.occurredAt}
        except (ValidationError, ValueError):
            return result.model_copy(update={"content": "过车卡片数据无效，请重新查询。", "artifact": None, "additional_kwargs": kwargs})
        receipts = {}
        items = []
        for passage in records:
            reference = str(uuid4())
            item = {"cardId": reference, **passage.model_dump()}
            items.append(item)
            receipts[reference] = {"namespace": NAMESPACE, "threadId": thread, "passageId": passage.passageId}
        payload["items"] = items
        marker = {"version": 1, "namespace": NAMESPACE, "cardId": str(uuid4()), "payload": payload}
        safe = {key: value for key, value in payload.items() if key != "items"}
        safe["items"] = [record.model_dump() for record in records]
        text = "已查询本地已同步过车记录，可点击查看视频；录像是否存在以点击后的查询为准。\n" + json.dumps(safe, ensure_ascii=False)
        message = result.model_copy(update={"content": text, "artifact": None, "additional_kwargs": {**kwargs, MARKER: marker}})
        return Command(update={"messages": [message], RECEIPTS: receipts})
