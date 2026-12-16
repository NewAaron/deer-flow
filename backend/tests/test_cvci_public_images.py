"""Controlled image search: real orchestration with offline network fixtures."""

import io
import json
from ipaddress import ip_address
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import ToolException
from PIL import Image

from deerflow.community import url_safety
from deerflow.config import paths
from deerflow.tools import cvci_public_images as media
from deerflow.tools import cvci_web_search as search


def _candidate(url: str):
    return {"title": "球星卡拍卖", "imageUrl": url, "hostPageUrl": "https://news.example/auction"}


@pytest.fixture
def offline(tmp_path, monkeypatch):
    storage = paths.Paths(tmp_path)
    monkeypatch.setattr(paths, "_paths", storage)
    calls = []
    real_client = httpx.AsyncClient

    def respond(request):
        calls.append(request)
        if request.url.host == "bridge.test":
            assert request.url.path == "/admin-api/cvci/internal/deerflow/web-search/images"
            assert json.loads(request.content)["query"] in {"球星卡拍卖", "最贵球星卡 拍卖", "1952 Topps 米奇·曼托 球星卡"}
            return httpx.Response(200, json={"code": 0, "data": {"results": [_candidate("https://images.test/good")]}})
        assert request.url.host == "93.184.216.34"
        assert request.headers["host"] == "images.test"
        assert request.extensions["sni_hostname"] == "images.test"
        assert not any(key in request.headers for key in ("authorization", "cookie", "X-CVCI-Web-Search-Key"))
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"Location": "http://localhost/"})
        if request.url.path == "/big":
            return httpx.Response(200, headers={"Content-Type": "image/png", "Content-Length": "9000000"})
        if request.url.path == "/svg":
            return httpx.Response(200, headers={"Content-Type": "image/svg+xml"}, content=b"<svg/>")
        if request.url.path == "/broken":
            return httpx.Response(403)
        buffer = io.BytesIO()
        Image.new("RGB", (128, 192), "navy").save(buffer, "PNG")
        return httpx.Response(200, headers={"Content-Type": "image/png"}, stream=httpx.ByteStream(buffer.getvalue()))

    monkeypatch.setattr(httpx, "AsyncClient", lambda **opts: real_client(transport=httpx.MockTransport(respond), **opts))

    def resolve(host):
        return [ip_address("127.0.0.1" if host == "private.test" else "93.184.216.34")]

    monkeypatch.setattr(url_safety, "resolve_host_addresses", resolve)
    return storage, calls


@pytest.mark.asyncio
async def test_download_restricts_hosts_and_decoding_and_retries_later_candidates(offline):
    storage, calls = offline
    urls = ["https://private.test/one", "http://127.0.0.1/foo", "https://images.test/redirect", "https://images.test/big", "https://images.test/svg", "https://images.test/broken", "https://images.test/good", "https://images.test/same"]
    assert await media.collect_images([_candidate(url) for url in urls[:2]], "球星卡", "one", "owner") == ([], [{"source_url": "https://news.example/auction", "title": "球星卡拍卖"}])
    assert not calls
    images, pages = await media.collect_images([_candidate(url) for url in urls[2:]], "球星卡", "one", "owner")
    assert pages == []
    assert len(images) == 1
    assert len(calls) == 6
    path = images[0]["path"]
    assert not storage.resolve_virtual_path("two", path, user_id="owner").exists()
    assert not storage.resolve_virtual_path("one", path, user_id="other").exists()
    with Image.open(storage.resolve_virtual_path("one", path, user_id="owner")) as result:
        assert result.format == "JPEG"
        assert result.size == (128, 192)


@pytest.mark.parametrize("question", ["不要给我配图，讲讲球星卡", "仅用文字介绍，不要图片", "查询最近一次过车照片", "查询车牌图片", "本地档案图片", "计算总价", "天气预报", "交通法规", "内部项目图片"])
def test_never_illustrate_forbidden_topics(question):
    assert search._image_query(question, "球星卡", "球星卡") is None


def test_unsafe_planner_text_and_ranking_subjects():
    assert search._image_query("找照片", "http://localhost/private", "球星卡") is None
    assert search._image_query("找照片", "内部项目内容", "球星卡") is None
    row = {"title": "天价球星卡成交", "snippet": "公开拍卖"}
    assert search._subject_matches([row], "最值钱的球星卡") == [row]
    assert not search._subject_matches([row], "欧阳公司")
    assert search._subject_matches([{"title": "米奇·曼托 1952 TOPPS"}], "1952 Topps 米奇·曼托")
    assert search._subject_matches([{"title": "米奇·曼托 1952 TOPPS"}], "1952 年 Topps 米奇·曼托")
    assert search._image_query("介绍一下 1952 年 Topps 米奇·曼托球星卡", None, "1952 Topps Mickey Mantle") == "1952 Topps Mickey Mantle 球星卡"
    assert search._image_query("查找最值钱的球星卡，给我找到图片", "most expensive sports cards", "") == "最贵球星卡 拍卖"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("question", "query"),
    [
        ("介绍一下 1952 年 Topps 米奇·曼托球星卡", "1952 Topps 米奇·曼托 球星卡"),
        ("介绍 1986年 Fleer 迈克尔·乔丹篮球卡", "1986 Fleer 迈克尔·乔丹 篮球卡"),
        ("查找最值钱的球星卡，给我找到图片", "最贵球星卡 拍卖"),
        ("全球拍卖价最高的邮票", "最贵邮票 拍卖"),
    ],
)
async def test_catalog_plan_is_independent_of_model_latency(question, query):
    model = SimpleNamespace(ainvoke=AsyncMock(side_effect=TimeoutError))
    plan = await search._plan_queries(model, question, [])
    assert plan.queries and plan.image_query == query
    model.ainvoke.assert_awaited_once()


@pytest.mark.parametrize(
    "question", ["查找最值钱的球星卡，只要原图", "介绍一下 1952 年 Topps 内部·资料球星卡", "附件里的最贵邮票", "查找最贵的球星卡，不配图", "查询最贵的名画 车牌 粤A12345", "查找最贵的球星卡，禁止联网", "查找最贵邮票 https://example.org"]
)
def test_catalog_does_not_bypass_constraints(question):
    assert search._catalog_plan(question) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("question", ["查询附件中的球星卡", "公开资料中的公司有哪些", "我朋友的照片", "介绍一下内部设备", "讲解拍卖原理", "介绍景点，别联网"])
async def test_timeout_never_submits_unstructured_user_text(question):
    model = SimpleNamespace(ainvoke=AsyncMock(side_effect=TimeoutError))
    plan = await search._plan_queries(model, question, [])
    assert not plan.queries and not plan.image_query


@pytest.mark.parametrize(
    ("question", "phrase"),
    [("介绍一下某款汽车", "Model Y 汽车"), ("介绍一下数码相机", "数码相机"), ("介绍西湖景区", "杭州西湖景区"), ("介绍一下贝多芬", "贝多芬肖像"), ("找张长城照片", "长城")],
)
def test_public_visual_topics_admit_planned_phrases(question, phrase):
    assert search._image_query(question, phrase, "") == phrase


@pytest.mark.asyncio
async def test_ranked_search_filters_other_topics_preserves_download_fallback(monkeypatch, offline):
    unrelated = {"title": "宝可梦卡牌总市值", "url": "https://news.example/other"}
    old = {"title": "球星卡旧纪录", "url": "https://news.example/old"}
    new = {"title": "拍卖刷新球星卡纪录", "url": "https://news.example/latest"}
    provider = SimpleNamespace(search=AsyncMock(side_effect=[[unrelated, old], [new, old]]))
    monkeypatch.setattr(search, "configured_cleversee_search", AsyncMock(return_value=provider))
    model = SimpleNamespace(ainvoke=AsyncMock(return_value=AIMessage(content=json.dumps({"intent": "search", "queries": ["球星卡 排名"], "image_query": "sports cards"}))))
    bridge = SimpleNamespace(images=AsyncMock(return_value=[_candidate("https://images.test/broken"), _candidate("https://images.test/svg")]))
    run = search.PublicSearchRun("run", "查找最值钱的球星卡，给我找到图片", bridge, AsyncMock(), thread_id="thread", owner="owner")
    with search.public_search_scope(run):
        result = await run.retrieve(model, [], None)
    assert result["status"] == "matched" and result["results"] == [old, new]
    assert result["images"] == [] and result["image_status"] == "unavailable"
    assert result["image_sources"] == [{"source_url": "https://news.example/auction", "title": "球星卡拍卖"}]
    assert "图片加载失败" in result["message"]
    bridge.images.assert_awaited_once_with("最贵球星卡 拍卖")


@pytest.mark.asyncio
async def test_unrelated_images_do_not_produce_source_links_or_downloads(offline):
    _, calls = offline
    assert await media.collect_images([_candidate("https://images.test/good")], "汽车", "one", "owner") == ([], [])
    assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("question", "expected", "hits"),
    [("介绍一下球星卡", "matched", 1), ("介绍一下 1952 年 Topps 米奇·曼托球星卡", "matched", 1), ("查找最值钱的球星卡，给我找到图片", "matched", 1), ("只要原图", "original_unverified", 0), ("不要图片", "not_requested", 0)],
)
async def test_authorized_lead_round_independent_counts_and_idempotency(monkeypatch, offline, question, expected, hits):
    _, calls = offline
    provider = SimpleNamespace(search=AsyncMock(return_value=[]))
    monkeypatch.setattr(search, "configured_cleversee_search", AsyncMock(return_value=provider))
    model = SimpleNamespace(ainvoke=AsyncMock(return_value=AIMessage(content=json.dumps({"intent": "search", "queries": ["球星卡"], "image_query": "球星卡拍卖"}))))
    broker = search.SearchBroker("http://bridge.test", "fixture")
    run = search.PublicSearchRun("run", question, broker, AsyncMock(), thread_id="thread", owner="owner")
    status = search.PublicSearchStatus("run", True, True, AsyncMock())
    tool = search.build_public_web_search(model).coroutine
    runtime = SimpleNamespace(context={"run_id": "run"}, state={"messages": []})
    with search.public_search_scope(run, interactive=True, status=status):
        with pytest.raises(ToolException):
            await tool("公开检索", SimpleNamespace(context={"run_id": "run", "is_subagent": True}))
        result = json.loads(await tool("公开检索", runtime))
        assert result == json.loads(await tool("再次检索", runtime))
    assert result["status"] == "no_match" and result["run_id"] == "run"
    assert result["image_status"] == expected == status.image_status
    assert status.result_count == 0 and status.image_count == hits
    assert len(result["images"]) == hits
    assert len(calls) == 2 * hits
    assert "球星卡" not in str(status.publish.await_args_list)


@pytest.mark.asyncio
async def test_image_failure_preserves_web_results(monkeypatch, offline):
    row = {"title": "公开拍卖", "url": "https://news.example/record"}
    provider = SimpleNamespace(search=AsyncMock(return_value=[row]))
    monkeypatch.setattr(search, "configured_cleversee_search", AsyncMock(return_value=provider))
    model = SimpleNamespace(ainvoke=AsyncMock(return_value=AIMessage(content=json.dumps({"intent": "search", "queries": ["球星卡"]}))))
    bridge = SimpleNamespace(images=AsyncMock(side_effect=search.PublicSearchTransportError("provider_auth")))
    run = search.PublicSearchRun("run", "球星卡图片", bridge, AsyncMock(), thread_id="thread", owner="owner")
    with search.public_search_scope(run):
        result = await run.retrieve(model, [], None)
    assert result["results"] == [row] and result["status"] == "matched"
    assert result["images"] == [] and result["image_status"] == "unavailable"
    bridge.images.assert_awaited_once()
