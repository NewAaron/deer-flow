from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from langchain.agents import create_agent
from langchain.agents.middleware.types import ModelResponse
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import StructuredTool

from deerflow.agents.cvci_passage_images import (
    CVCI_CHECKPOINT_IMAGES_FILTER_TRUST_TAG,
    CVCI_CHECKPOINT_PASSAGES_TOOL,
    CVCI_PASSAGE_IMAGES_CHANNEL,
    CVCI_PASSAGE_IMAGES_MARKER,
    CVCI_PASSAGE_IMAGES_TOOL,
    CVCI_PASSAGE_IMAGES_TRUST_TAG,
)
from deerflow.agents.middlewares.cvci_passage_images_middleware import CvciPassageImagesMiddleware
from deerflow.agents.middlewares.tool_receipt import TOOL_RECEIPT_KEY, make_tool_receipt
from deerflow.agents.thread_state import ThreadState
from deerflow.mcp.trusted_auth import trusted_mcp_ticket_scope

CHECKPOINT_ID = "7d8d6139-d724-4c69-a6e3-b8f921914d16"
DIFFERENT_CHECKPOINT = "2714729d-e4ef-453f-8011-440a074c9cf9"
IMAGE_TOOL = f"cvci_{CVCI_PASSAGE_IMAGES_TOOL}"
LIST_TOOL = f"cvci_{CVCI_CHECKPOINT_PASSAGES_TOOL}"
WHOLE_BATCH = {"checkpointId": CHECKPOINT_ID, "from": "2026-09-01T00:00:00+08:00", "until": "2026-12-01T00:00:00+08:00"}
EXACT_SECOND = {**WHOLE_BATCH, "from": "2026-10-08T07:31:26+08:00", "until": "2026-10-08T07:31:27+08:00"}
PHOTO_REFERENCE = "再查看一下这条过车记录的照片，就是前面选中的序号 1。"
BATCH_REFERENCE = "那哪几条过车记录有抓拍？"


async def _ticket():
    return "temporary-test-ticket"


def _tool(name, trust_tag):
    return StructuredTool.from_function(lambda: "fixture", name=name, description="Fixture", metadata={trust_tag: True} if trust_tag else {})


def _query_messages(query, ids, *, total=None, page_no=1, page_size=20):
    name = LIST_TOOL
    args = {**query, "pageNo": page_no, "pageSize": page_size}
    call_id = f"list-{query['checkpointId']}-{query.get('from')}-{query.get('hasImages')}-{page_no}"
    call = {"name": name, "id": call_id, "args": args, "type": "tool_call"}
    artifact = {
        "structured_content": {
            "schemaVersion": 1,
            "status": "OK",
            "query": args,
            "data": {
                "total": len(ids) if total is None else total,
                "pageNo": page_no,
                "pageSize": page_size,
                "items": [{"checkpointId": query["checkpointId"], "id": record_id} for record_id in ids],
            },
        }
    }
    result = ToolMessage(content="CVCI query succeeded", name=name, tool_call_id=call_id, artifact=artifact)
    result.additional_kwargs[TOOL_RECEIPT_KEY] = make_tool_receipt(call, result)
    return [AIMessage(content="", tool_calls=[call]), result]


def _history():
    return [
        HumanMessage(content="先按卡口查询这一批过车"),
        *_query_messages(WHOLE_BATCH, ["12", "2", "3"]),
        AIMessage(content="这一批有 3 条。"),
        HumanMessage(content="选中序号 1 的这一条"),
        *_query_messages(EXACT_SECOND, ["2"]),
        AIMessage(content="错误的历史回答：这个卡口无设备，所以没照片。"),
    ]


def _request(content, *, history=None, tools=None):
    if history is None:
        history = _history()
    if tools is None:
        tools = [_tool(IMAGE_TOOL, CVCI_PASSAGE_IMAGES_TRUST_TAG), _tool(LIST_TOOL, CVCI_CHECKPOINT_IMAGES_FILTER_TRUST_TAG)]
    return SimpleNamespace(state={"messages": [*history, HumanMessage(content=content)]}, tools=tools, messages=[])


def _only_call(response):
    (message,) = response.result
    (call,) = message.tool_calls
    return call


@pytest.mark.parametrize("content", [PHOTO_REFERENCE, "这条过车记录的照片", [{"type": "text", "text": PHOTO_REFERENCE}]])
def test_passage_followup_uses_confirmed_record_id_instead_of_ordinal_or_prior_answer(content):
    handler = MagicMock()
    with trusted_mcp_ticket_scope(_ticket):
        call = _only_call(CvciPassageImagesMiddleware().wrap_model_call(_request(content), handler))
    assert call["name"] == IMAGE_TOOL
    assert call["args"] == {"passageId": "2"}
    handler.assert_not_called()


@pytest.mark.asyncio
async def test_passage_followup_recovers_the_prior_batch_instead_of_the_single_record():
    handler = AsyncMock()
    with trusted_mcp_ticket_scope(_ticket):
        call = _only_call(await CvciPassageImagesMiddleware().awrap_model_call(_request(BATCH_REFERENCE), handler))
    assert call["name"] == LIST_TOOL
    assert call["args"] == {**WHOLE_BATCH, "hasImages": True, "pageNo": 1, "pageSize": 20}
    handler.assert_not_awaited()


def test_passage_followup_keeps_history_filter_on_pagination():
    scope = {**WHOLE_BATCH, "archive": True, "hasImages": True}
    history = [*_history(), HumanMessage(content=BATCH_REFERENCE), *_query_messages(scope, ["12", "2", "3"])]
    with trusted_mcp_ticket_scope(_ticket):
        call = _only_call(CvciPassageImagesMiddleware().wrap_model_call(_request("每页 1 条", history=history), MagicMock()))
    assert call["name"] == LIST_TOOL
    assert call["args"] == {**scope, "pageNo": 1, "pageSize": 1}


def test_passage_followup_does_not_reuse_photo_batch_after_another_business_turn():
    history = [
        HumanMessage(content=BATCH_REFERENCE),
        *_query_messages({**WHOLE_BATCH, "hasImages": True}, ["12", "2", "3"]),
        AIMessage(content="这一批有三条过车附带图片。"),
        HumanMessage(content="先查一下今天的项目联单"),
        AIMessage(content="这里是联单列表。"),
    ]
    request = _request("每页 1 条", history=history)
    fallback = ModelResponse(result=[AIMessage(content="Normal pagination response")])
    handler = MagicMock(return_value=fallback)

    with trusted_mcp_ticket_scope(_ticket):
        assert CvciPassageImagesMiddleware().wrap_model_call(request, handler) is fallback
    handler.assert_called_once_with(request)


@pytest.mark.parametrize("case", ["no_ticket", "unexpected_name", "untrusted_tool", "deferred", "new_date", "new_checkpoint", "invalid_size", "missing_receipt", "wrong_receipt", "in_flight", "multiple_rows", "another_batch"])
def test_passage_followup_falls_through_when_reference_is_not_safe(case):
    middleware = CvciPassageImagesMiddleware(deferred_names=frozenset({IMAGE_TOOL}) if case == "deferred" else frozenset())
    request = _request(PHOTO_REFERENCE)
    if case == "unexpected_name":
        request.tools = [_tool(f"other_{CVCI_PASSAGE_IMAGES_TOOL}", CVCI_PASSAGE_IMAGES_TRUST_TAG)]
    elif case == "untrusted_tool":
        request.tools = [_tool(IMAGE_TOOL, None)]
    elif case == "new_date":
        request = _request("查 10 月 9 日这条过车记录的照片")
    elif case == "new_checkpoint":
        request = _request("那五峰坑消纳场口哪几条过车记录有抓拍")
    elif case == "invalid_size":
        history = [HumanMessage(content=BATCH_REFERENCE), *_query_messages({**WHOLE_BATCH, "hasImages": True}, ["12", "2", "3"])]
        request = _request("每页 101 条", history=history)
    elif case in {"missing_receipt", "wrong_receipt"}:
        prior = next(message for message in reversed(request.state["messages"]) if isinstance(message, ToolMessage))
        if case == "missing_receipt":
            prior.additional_kwargs.pop(TOOL_RECEIPT_KEY)
        else:
            prior.additional_kwargs[TOOL_RECEIPT_KEY]["tool_call_id"] = "other-call-id"
    elif case == "in_flight":
        request.state["messages"].append(AIMessage(content="", tool_calls=[{"name": IMAGE_TOOL, "id": "prior-call", "args": {"passageId": "2"}}]))
    elif case == "multiple_rows":
        request = _request(PHOTO_REFERENCE, history=[HumanMessage(content="查询过车"), *_query_messages(WHOLE_BATCH, ["2"], total=9, page_size=1)])
    elif case == "another_batch":
        request = _request(BATCH_REFERENCE, history=[HumanMessage(content="查两处卡口"), *_query_messages(WHOLE_BATCH, ["2", "3"]), *_query_messages({"checkpointId": DIFFERENT_CHECKPOINT}, ["4", "5"])])

    fallback = ModelResponse(result=[AIMessage(content="Normal model response")])
    handler = MagicMock(return_value=fallback)
    if case == "no_ticket":
        response = middleware.wrap_model_call(request, handler)
    else:
        with trusted_mcp_ticket_scope(_ticket):
            response = middleware.wrap_model_call(request, handler)
    assert response is fallback
    handler.assert_called_once_with(request)


class _CardModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


@pytest.mark.asyncio
async def test_passage_followup_runs_the_normal_tool_node_and_replays_the_existing_card_marker():
    calls = []

    def get_images(passageId: str):
        calls.append(passageId)
        return (
            "Fixture metadata",
            {
                "structured_content": {
                    "schemaVersion": 1,
                    "status": "OK",
                    "data": {
                        "passageId": passageId,
                        "checkpointName": "消纳场口",
                        "occurredAt": "2026-10-08T07:31:26+08:00",
                        "images": [{"imageType": "OVERVIEW", "storageType": "LOCAL"}],
                    },
                }
            },
        )

    graph = create_agent(
        model=_CardModel(responses=[AIMessage(content="请在卡片中查看抓拍图。")]),
        tools=[StructuredTool.from_function(get_images, name=IMAGE_TOOL, description="Fixture", response_format="content_and_artifact", metadata={CVCI_PASSAGE_IMAGES_TRUST_TAG: True})],
        middleware=[CvciPassageImagesMiddleware()],
        state_schema=ThreadState,
    )
    with trusted_mcp_ticket_scope(_ticket):
        result = await graph.ainvoke({"messages": [*_history(), HumanMessage(content=PHOTO_REFERENCE)]}, config={"configurable": {"thread_id": "photo-thread"}})

    assert calls == ["2"]
    (card,) = [message for message in result["messages"] if isinstance(message, ToolMessage) and CVCI_PASSAGE_IMAGES_MARKER in message.additional_kwargs]
    assert card.name == CVCI_PASSAGE_IMAGES_TOOL
    marker = card.additional_kwargs[CVCI_PASSAGE_IMAGES_MARKER]
    assert marker["images"] == [{"imageType": "OVERVIEW", "storageType": "LOCAL"}]
    assert result[CVCI_PASSAGE_IMAGES_CHANNEL][marker["cardId"]]["passageId"] == "2"
