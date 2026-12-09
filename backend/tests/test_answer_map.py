"""Automatic cards pin the selected answer and reauthorize every protected feature."""

import json
from contextlib import contextmanager
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.gateway.routers import answer_map
from deerflow.agents.answer_map import ARCHIVE, CANDIDATES, POSITION, TRAJECTORY, candidates, finalize, text_points
from deerflow.agents.cvci_maps import CVCI_MAP_READ_TOOL, CVCI_MAPS_CHANNEL
from deerflow.runtime.serialization import serialize

ID = "b65d25d7-62cf-4269-b8e9-c0e045a10978"
TRACE = "cc242880-c959-4547-86bc-bb783d46c8df"
TIME = "2026-11-22T12:30:00Z"
G = {"type": "Point", "coordinateSystem": "WGS84", "coordinates": [120.0, 30.0]}


def payload(data):
    return {"status": "OK", "schemaVersion": 1, "traceId": TRACE, "data": data}


def state(body, src=(), question="查询已确认的地点", others=()):
    return {"messages": [HumanMessage(question, id="human"), *others, AIMessage(body, id="answer")], CANDIDATES: {s["id"]: {**s, "threadId": "test-chat", "turnId": "human"} for s in src}}


def envelope(st):
    update = finalize(st, "test-chat")
    msg = update["messages"][0]
    mid = msg.additional_kwargs["cvci_map"]["mapId"]
    return mid, update[CVCI_MAPS_CHANNEL][mid], msg


def archive(name="卡口甲", coord=G):
    data = {"subject": {"kind": "CHECKPOINT", "id": ID}, "sections": [{"key": "basic", "fields": [{"key": "name", "value": name}, {"key": "geometry", "value": coord}, {"key": "url", "value": "hidden"}]}]}
    return candidates(ARCHIVE, payload(data))


def position():
    return {"vehicleId": ID, "queryAt": TIME, "plateNumber": "测试车", "evidenceDigest": "a" * 64, "state": "LAST_KNOWN", "point": {"longitude": 120.0, "latitude": 30.0, "eventTime": "2026-11-21T01:00:00Z", "coordinateSystem": "WGS84"}}


@pytest.mark.asyncio
async def test_real_agent_finalizes_only_when_enabled(monkeypatch):
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langgraph.checkpoint.memory import InMemorySaver

    from deerflow.agents.middlewares.cvci_map_middleware import CvciMapMiddleware
    from deerflow.agents.thread_state import ThreadState

    class Model(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    for flag in ("0", "1"):
        monkeypatch.setenv("DEER_FLOW_ANSWER_MAP_ENABLED", flag)
        agent = create_agent(Model(responses=[AIMessage("WGS84 经度 120.1 纬度 30.2")]), tools=[], middleware=[CvciMapMiddleware()], state_schema=ThreadState, checkpointer=InMemorySaver())
        config = {"configurable": {"thread_id": "contract-" + flag}}
        await agent.ainvoke({"messages": [HumanMessage("返回经纬度", id="question")]}, config=config)
        v = (await agent.aget_state(config)).values
        assert ("cvci_map" in v["messages"][-1].additional_kwargs) == (flag == "1")
        if flag == "1":
            ref = v["messages"][-1].additional_kwargs["cvci_map"]["mapId"]
            assert v[CVCI_MAPS_CHANNEL][ref]["public"][0]["geometry"]["coordinates"] == [120.1, 30.2]


def test_coordinate_rows_and_hemispheres():
    assert text_points("WGS84\n- **纬度**：30.2\n- **经度**：120.1")[0][0] == [120.1, 30.2]
    assert text_points("WGS84 西经 73.98°，北纬 40.75°")[0][0] == [-73.98, 40.75]
    assert not text_points("WGS84\n甲经度 120\n乙纬度 30")


def test_public_text_table_and_deterministic_card():
    body = "WGS84\n| 名称 | 纬度 | 经度 |\n|---|---|---|\n|甲|30|120|\n|乙|48.85|2.35|"
    st = state(body)
    mid, e, msg = envelope(st)
    assert [f["geometry"]["coordinates"] for f in e["public"]] == [[120, 30], [2.35, 48.85]]
    assert [f["label"] for f in e["public"]] == ["甲", "乙"]
    assert envelope(st)[0] == mid
    assert finalize({**st, "messages": [st["messages"][0], msg], CVCI_MAPS_CHANNEL: {mid: e}}, "test-chat") is None
    assert serialize({CANDIDATES: {"a": "private"}}, mode="values") == {}


@pytest.mark.parametrize("system", ["WGS84", "GCJ02"])
def test_explicit_datum_prefix_in_table_headers_with_labels(system):
    body = f"| 标签 | {system} 经度 | {system} 纬度 |\n| --- | --- | --- |\n| 甲 | 120.1 | 30.1 |\n| 乙 | 121 | 31 |"
    assert text_points(body) == [([120.1, 30.1], system, "甲"), ([121, 31], system, "乙")]


def test_archive_table_with_raw_value_headers_keeps_two_authorized_sources():
    other_data = {"subject": {"kind": "CHECKPOINT", "id": TRACE}, "sections": [{"key": "basic", "fields": [{"key": "name", "value": "乙"}, {"key": "geometry", "value": {**G, "coordinates": [121, 31]}}]}]}
    other = candidates(ARCHIVE, {**payload(other_data), "traceId": ID})
    body = "| 卡口归档 UUID | 名称 | 原值经度 | 原值纬度 |\n|--|--|--|--|\n| a | 甲 | 120 | 30 |\n| b | 乙 | 121 | 31 |\n坐标系 WGS84"
    assert text_points(body) == [([120, 30], "WGS84", "甲"), ([121, 31], "WGS84", "乙")]
    _, record, _ = envelope(state(body, [*archive("甲"), *other]))
    assert len(record["sources"]) == 2 and record["public"] == []
    assert not text_points(body.replace("原值经度", "原值经度误差"))


def test_answer_table_and_summary_share_markers_but_coincident_places_stay_distinct():
    body = (
        "| 地名 | 坐标系 | 经度 | 纬度 |\n|--|--|--|--|\n"
        "| Fixture A | WGS84 | -0.15462 | 51.50378 |\n| Fixture B | WGS84 | 2.33931 | 48.86031 |\n\n"
        "- Fixture A WGS84 经度 -0.15462，纬度 51.50378\n- Fixture B WGS84 经度 2.33931，纬度 48.86031"
    )
    assert [name for _, _, name in text_points(body)] == ["Fixture A", "Fixture B"]
    assert len(text_points(body.replace("地名", "未命名列"))) == 2
    assert len(text_points(body + "\n另一处 WGS84 经度 2.33931，纬度 48.86031")) == 3


def test_structured_answer_preserves_order_datum_and_pair_boundaries():
    data = {
        "coordinateSystem": "WGS84",
        "points": [{"name": "甲", "latitude": 30, "longitude": 120}, {"type": "Feature", "properties": {"name": "乙"}, "geometry": {"type": "Point", "coordinates": [2.35, 48.85]}}, {"longitude": 121}, {"latitude": 31}],
    }
    assert text_points("回答如下\n```json\n" + json.dumps(data) + "\n```") == [([120, 30], "WGS84", "甲"), ([2.35, 48.85], "WGS84", "乙")]
    assert text_points('{"type":"Point","coordinates":[120,30],"crs":"unknown"}', "WGS84") == [([120, 30], None, "")]


def test_ignore_statistics_and_unknown_datum():
    assert finalize(state("返回 20 条，共 2 个档案"), "test-chat") is None
    _, e, _ = envelope(state("经度 120、纬度 30；坐标系未确定"))
    assert not e["public"] and e["omitted"] == 1
    assert text_points("WGS84 经度：200，纬度：30") == []


def test_reject_unselected_hidden_and_intermediate_results():
    src = archive()
    assert finalize(state("符合条件的是两个卡口。", src), "test-chat") is None
    assert finalize(state("<think>经度120 纬度30 WGS84</think>暂无数据", src), "test-chat") is None
    st = state("经度120 纬度30 WGS84", src)
    st["messages"][-1].tool_calls = [{"name": "continuing", "args": {}, "id": "tool", "type": "tool_call"}]
    assert finalize(st, "test-chat") is None
    assert not candidates(ARCHIVE, {"status": "ERROR", "data": {}})


@pytest.mark.asyncio
async def test_bound_archive_partial_denial_and_foreign_answer(monkeypatch):
    st = state("卡口甲：经度120，纬度30 WGS84。\n另一点：经度2.35，纬度48.85 WGS84", archive(), question="另一个公开点 WGS84 经度2.35，纬度48.85")
    mid, e, msg = envelope(st)
    assert len(e["public"]) == 1 and len(e["sources"]) == 1
    protected = e["sources"][0]
    reader = AsyncMock()
    reader.call.return_value = {"structuredContent": payload({"subject": protected["subject"], "name": "卡口甲", "values": {"geometry": G}})}

    @contextmanager
    def scoped(*_):
        yield reader

    monkeypatch.setattr(answer_map, "answer_map_reader_scope", scoped)
    result = await answer_map.answer_map_response(None, "test-owner", "test-chat", mid, e, [msg])
    data = json.loads(result.body)
    assert len(data["features"]) == 2 and data["omittedCount"] == 0
    reader.call.assert_awaited_once_with("cvci", "cvci_get_archive_map_geometry", {"subject": protected["subject"], "field": "geometry"})
    assert "hidden" not in str(data)
    reader.call.return_value = {"structuredContent": {"schemaVersion": 1, "status": "ERROR", "error": {"code": "ACCESS_DENIED"}}}
    data = json.loads((await answer_map.answer_map_response(None, "test-owner", "test-chat", mid, e, [msg])).body)
    assert len(data["features"]) == 1 and data["omittedCount"] == 1 and "卡口甲" not in str(data)
    with pytest.raises(Exception) as ex:
        await answer_map.answer_map_response(None, "test-owner", "test-chat", mid, e, [AIMessage("旧回复", id="other")])
    assert ex.value.status_code == 404


@pytest.mark.asyncio
async def test_position_uses_frozen_time_and_actual_observation():
    raw = position()
    src = candidates(POSITION, payload(raw))[0]
    reader = AsyncMock()
    reader.call.return_value = {"structuredContent": payload(raw)}
    (f,) = await answer_map._resolve(reader, src)
    reader.call.assert_awaited_once_with("cvci", POSITION, {"vehicleId": ID, "at": TIME})
    assert f["status"] == "LAST_KNOWN" and f["eventTime"] == raw["point"]["eventTime"]
    reader.call.return_value = {"structuredContent": payload({**raw, "evidenceDigest": "b" * 64})}
    with pytest.raises(Exception) as err:
        await answer_map._resolve(reader, src)
    assert err.value.status_code == 409


def test_archive_source_does_not_trust_free_text_in_later_turn():
    st = state("WGS84 经度120 纬度30", archive())
    for v in st[CANDIDATES].values():
        v["turnId"] = "old-human"
    assert finalize(st, "test-chat") is None


def test_unrelated_answer_after_known_business_point_keeps_public_location_and_label():
    st = state("伦敦 WGS84 经度 -0.1278，纬度 51.5074", archive())
    for s in st[CANDIDATES].values():
        s["turnId"] = "old"
    _, e, _ = envelope(st)
    assert len(e["public"]) == 1 and e["public"][0]["label"] == "伦敦"
    assert not e["sources"]


def test_attachment_answer_keeps_owner_reference_and_page():
    t = ToolMessage(json.dumps({"status": "ok", "filename": "sample.pdf", "pages": [{"page": 2, "text": "WGS84 经度120 纬度30"}]}), name="cvci_read_attachment", tool_call_id="r")
    _, e, _ = envelope(state("WGS84 经度120 纬度30", others=[t]))
    assert e["public"][0]["_attachments"] == ["sample.pdf"]
    assert "第 2 页" in e["public"][0]["label"]


def test_trajectory_does_not_expand_statistics_or_emit_beside_manual_v1():
    d = {**position(), "state": "READY", "from": "2026-11-22T11:30:00Z", "until": TIME, "returnedPointCount": 3}
    assert not candidates(TRAJECTORY, payload({**d, "returnedPointCount": 0}))
    src = candidates(TRAJECTORY, payload(d))
    _, e, _ = envelope(state("测试车本段轨迹已返回三个点。", src))
    assert e["sources"][0]["pointLimit"] == 3
    msg = ToolMessage("已展示", tool_call_id="manual", additional_kwargs={"cvci_map": {"version": 1, "mapId": ID}})
    assert finalize(state("测试车的轨迹", src, others=[msg]), "test-chat") is None


@pytest.mark.asyncio
async def test_requested_layers_share_one_map_and_keep_full_trajectory_observations(monkeypatch):
    start = "2026-11-22T11:30:00Z"
    other_time = "2026-11-22T11:31:00Z"
    points = [
        {"longitude": 120.0, "latitude": 30.0, "eventTime": start, "speedKmh": 4.5, "startsSegment": True},
        {"longitude": 120.1, "latitude": 30.1, "eventTime": other_time, "speedKmh": None, "startsSegment": True},
    ]
    trajectory = {**position(), "state": "READY", "from": start, "until": TIME, "returnedPointCount": 1, "points": points[:1]}
    shapes = {
        "ROUTE": ("获准甲线", "basic", {**G, "type": "LineString", "coordinates": [[120, 30], [120.1, 30.1]]}),
        "SITE": ("甲工地", "spatial", {**G, "type": "Polygon", "coordinates": [[[120, 30], [120.1, 30], [120, 30.1], [120, 30]]]}),
        "CHECKPOINT": ("甲卡口", "basic", G),
    }
    sources = candidates(TRAJECTORY, payload(trajectory))
    for (kind, (name, section, shape)), trace in zip(shapes.items(), (ID, TRACE, "46c3f3d4-4742-4f5d-8e6e-ed82457712aa"), strict=True):
        subject = {"kind": kind, "id": ID}
        fields = [{"key": "name", "value": name}, {"key": "geometry", "value": shape}]
        sections = [{"key": section, "fields": fields}] if section == "basic" else [{"key": "basic", "fields": fields[:1]}, {"key": section, "fields": fields[1:]}]
        sources.extend(candidates(ARCHIVE, {**payload({"subject": subject, "sections": sections}), "traceId": trace}))

    body = "已查询测试车的轨迹、获准甲线、甲工地围栏和甲卡口。"
    question = "请在高德地图叠加完整行车轨迹、核准路线、围栏和卡口。"
    mid, record, message = envelope(state(body, sources, question))
    assert len(record["sources"]) == 4
    assert all("pointLimit" not in s for s in record["sources"])
    _, sampled, _ = envelope(state(body, sources, question.replace("完整", "") + "轨迹使用已返回的点。"))
    assert sampled["sources"][0]["pointLimit"] == 1

    async def read(_, tool, args):
        if tool == CVCI_MAP_READ_TOOL:
            assert "pointLimit" not in args
            data = {**trajectory, "coordinateSystem": "WGS84", "rawPointCount": 2, "validPointCount": 2, "segmentCount": 2, "pointsTruncated": False, "points": points}
        else:
            subject = args["subject"]
            name, _, geometry = shapes[subject["kind"]]
            data = {"subject": subject, "name": name, "values": {"geometry": geometry}}
        return {"structuredContent": payload(data)}

    @contextmanager
    def scoped(*_):
        yield AsyncMock(call=read)

    monkeypatch.setattr(answer_map, "answer_map_reader_scope", scoped)
    response = await answer_map.answer_map_response(None, "test-owner", "test-chat", mid, record, [message])
    data = json.loads(response.body)
    assert {feature["kind"] for feature in data["features"]} == {"route", "fence", "point"}
    assert data["omittedCount"] == 0
    (track,) = data["trajectories"]
    assert track["data"]["points"] == points
    assert "evidenceDigest" not in track["data"] and "config" not in track["data"]
