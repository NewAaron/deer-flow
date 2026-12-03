"""Convert trusted CVCI passage metadata into a scoped chat card."""

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from pydantic import ValidationError

from deerflow.agents.cvci_passage_images import (
    CVCI_CHECKPOINT_IMAGES_FILTER_TRUST_TAG,
    CVCI_CHECKPOINT_PASSAGES_TOOL,
    CVCI_PASSAGE_IMAGES_CHANNEL,
    CVCI_PASSAGE_IMAGES_MARKER,
    CVCI_PASSAGE_IMAGES_TOOL,
    CVCI_PASSAGE_IMAGES_TRUST_TAG,
    PassageImages,
)
from deerflow.agents.middlewares.message_utils import is_genuine_user_message
from deerflow.agents.middlewares.tool_receipt import TOOL_RECEIPT_KEY, is_valid_receipt
from deerflow.mcp.trusted_auth import has_cvci_ticket_provider

_IMAGE_NAMES = (CVCI_PASSAGE_IMAGES_TOOL, f"cvci_{CVCI_PASSAGE_IMAGES_TOOL}")
_LIST_NAMES = (CVCI_CHECKPOINT_PASSAGES_TOOL, f"cvci_{CVCI_CHECKPOINT_PASSAGES_TOOL}")
_QUERY_FIELDS = {"checkpointId", "from", "until", "archive", "hasImages", "pageNo", "pageSize"}
_PHOTO_WORDS = r"(?:抓拍图片|抓拍照片|抓拍图|抓拍|近景图|车牌照|图片|照片)"
_SINGLE_REFERENCE = re.compile(
    rf"(?:那|现在|请|麻烦|帮我|给我|再|查看一下|查看下|看一下|看下|看看|查看|打开|显示|看){{0,6}}"
    rf"(?:这条(?:过车记录|过车|记录)的?(?:三张|3张)?{_PHOTO_WORDS}"
    rf"(?:(?:就是|是)(?:前面|上面|刚才)(?:选中的|选择的)?(?:序号|第)1(?:条)?)?"
    rf"|(?:前面|上面|刚才)(?:选中的|选择的)?(?:序号|第)1(?:条)?(?:过车记录|过车|记录)?的?{_PHOTO_WORDS})"
)
_BATCH_REFERENCE = re.compile(
    rf"(?:那|那么|这批(?:过车记录|记录)?(?:里|中)?|刚才(?:那批|查到的)(?:过车记录|记录)?(?:里|中)?)"
    rf"(?:请|帮我|看一下|查一下){{0,3}}(?:哪几条|哪些)(?:过车记录|过车|记录)?有{_PHOTO_WORDS}"
)
_PAGE_REFERENCE = re.compile(
    r"(?:那|请|帮我|按|改成|就|继续){0,5}每页(?P<size>[1-9][0-9]{0,2})条(?:记录)?"
    r"(?:(?:先)?(?:看|显示|查)?第(?P<page>[1-9][0-9]{0,8})页|(?:看|显示|查)?(?P<next>下一页))?"
)


@dataclass(frozen=True)
class _PassagePage:
    query: dict[str, str | bool]
    ids: frozenset[str]
    total: int
    page_no: int
    page_size: int
    turn: int

    @property
    def scope(self) -> dict[str, str | bool]:
        return {key: value for key, value in self.query.items() if key != "hasImages"}


def _read_scope(query: Mapping) -> dict[str, str | bool] | None:
    checkpoint = query.get("checkpointId")
    if not isinstance(checkpoint, str) or len(checkpoint) != 36 or query.keys() - _QUERY_FIELDS:
        return None
    try:
        if str(UUID(checkpoint)) != checkpoint.lower():
            return None
        scope: dict[str, str | bool] = {"checkpointId": checkpoint}
        bounds = []
        for key in ("from", "until"):
            value = query.get(key)
            if value is None:
                continue
            if not isinstance(value, str) or len(value) > 64:
                return None
            parsed = datetime.fromisoformat(value)
            if parsed.utcoffset() is None:
                return None
            scope[key] = value
            bounds.append(parsed)
        if len(bounds) == 2 and bounds[0] >= bounds[1]:
            return None
    except ValueError:
        return None
    for key in ("archive", "hasImages"):
        value = query.get(key)
        if not isinstance(value, bool) and value is not None:
            return None
        if value is not None:
            scope[key] = value
    return scope


def _read_passage_page(message: ToolMessage, turn: int) -> _PassagePage | None:
    if message.name not in _LIST_NAMES or message.status != "success":
        return None
    receipt = message.additional_kwargs.get(TOOL_RECEIPT_KEY)
    if not is_valid_receipt(receipt) or receipt["tool_name"] != message.name or receipt["tool_call_id"] != message.tool_call_id or receipt["status"] != "success":
        return None
    payload = message.artifact.get("structured_content") if isinstance(message.artifact, Mapping) else None
    if not isinstance(payload, Mapping) or type(payload.get("schemaVersion")) is not int or payload["schemaVersion"] != 1 or payload.get("status") != "OK":
        return None
    data, query = payload.get("data"), payload.get("query")
    if not isinstance(data, Mapping) or not isinstance(query, Mapping) or (scope := _read_scope(query)) is None:
        return None
    total, page_no, size, items = data.get("total"), data.get("pageNo"), data.get("pageSize"), data.get("items")
    if type(total) is not int or type(page_no) is not int or type(size) is not int or not 1 <= page_no <= 2**31 - 1 or not 1 <= size <= 100 or not isinstance(items, list) or not 0 < len(items) <= min(total - (page_no - 1) * size, size):
        return None
    ids = set()
    for item in items:
        record_id = item.get("id") if isinstance(item, Mapping) else None
        if not isinstance(record_id, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", record_id) or int(record_id) > 2**63 - 1 or record_id in ids:
            return None
        if item.get("checkpointId") != scope["checkpointId"]:
            return None
        ids.add(record_id)
    return _PassagePage(scope, frozenset(ids), total, page_no, size, turn)


def _short_user_text(message: HumanMessage) -> str:
    content = message.content
    if isinstance(content, list) and all(isinstance(block, Mapping) and block.get("type") == "text" and isinstance(block.get("text"), str) for block in content):
        content = "".join(block["text"] for block in content)
    return re.sub(r"[\s，。！？、,:：;；!?.,「」“”]+", "", content) if isinstance(content, str) and len(content) <= 200 else ""


def _in_same_batch(candidate: _PassagePage, other: _PassagePage) -> bool:
    if candidate.scope == other.scope:
        return True
    return other.total == 1 and other.ids <= candidate.ids and other.query["checkpointId"] == candidate.query["checkpointId"]


class CvciPassageImagesMiddleware(AgentMiddleware):
    """Accept cards only from an authenticated deployment-owned CVCI tool call."""

    def __init__(self, *, deferred_names: frozenset[str] = frozenset()) -> None:
        super().__init__()
        self._deferred_names = deferred_names

    def _lookup_followup(self, request: ModelRequest) -> ModelResponse | None:
        if not has_cvci_ticket_provider():
            return None
        messages = request.state.get("messages")
        if not isinstance(messages, list):
            return None
        turn = next((index for index in range(len(messages) - 1, -1, -1) if is_genuine_user_message(messages[index])), None)
        if turn is None or any(isinstance(message, AIMessage) for message in messages[turn + 1 :]):
            return None
        text = _short_user_text(messages[turn])
        single = _SINGLE_REFERENCE.fullmatch(text)
        batch = _BATCH_REFERENCE.fullmatch(text)
        pagination = _PAGE_REFERENCE.fullmatch(text)
        if not (single or batch or pagination):
            return None
        names, trust_tag = (_IMAGE_NAMES, CVCI_PASSAGE_IMAGES_TRUST_TAG) if single else (_LIST_NAMES, CVCI_CHECKPOINT_IMAGES_FILTER_TRUST_TAG)
        tool_name = next(
            (tool.name for tool in request.tools if getattr(tool, "name", None) in names and tool.name not in self._deferred_names and (tool.metadata or {}).get(trust_tag) is True),
            None,
        )
        if tool_name is None:
            return None

        pages = []
        past_turn = -1
        for index, message in enumerate(messages[:turn]):
            if is_genuine_user_message(message):
                past_turn = index
            if past_turn >= 0 and isinstance(message, ToolMessage) and (page := _read_passage_page(message, past_turn)) is not None:
                pages.append(page)
        if not pages:
            return None

        if single:
            page = pages[-1]
            if page.total != 1 or any(prior.turn == page.turn and (prior.query["checkpointId"] != page.query["checkpointId"] or (prior.total == 1 and prior.ids != page.ids)) for prior in pages[:-1]):
                return None
            args = {"passageId": next(iter(page.ids))}
        else:
            if pagination:
                index = next((i for i in reversed(range(len(pages))) if pages[i].query.get("hasImages") is True), None)
            else:
                index = next((i for i in reversed(range(len(pages))) if pages[i].total > 1), None)
            if index is None:
                return None
            page = pages[index]
            if pagination and page.turn != past_turn:
                return None
            if page.query.get("hasImages") is False or any(not _in_same_batch(page, other) for i, other in enumerate(pages) if i > index or (other.turn == page.turn and i != index)):
                return None
            size, page_no = page.page_size, 1
            if pagination:
                size = int(pagination["size"])
                if size > 100:
                    return None
                if pagination["page"]:
                    page_no = int(pagination["page"])
                elif pagination["next"]:
                    if size != page.page_size or page.page_no * size >= page.total:
                        return None
                    page_no = page.page_no + 1
            args = {**page.scope, "hasImages": True, "pageNo": page_no, "pageSize": size}
        call = {"id": f"call_{uuid4().hex}", "name": tool_name, "args": args, "type": "tool_call"}
        return ModelResponse(result=[AIMessage(content="", tool_calls=[call])])

    def wrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]) -> ModelResponse:
        return self._lookup_followup(request) or handler(request)

    async def awrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]) -> ModelResponse:
        return self._lookup_followup(request) or await handler(request)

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
