import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from langchain_core.tools import ToolException

from deerflow.tools import cvci_web_search as search


@pytest.mark.parametrize(
    ("text", "metadata"),
    [
        ("", {}),
        ("查运输政策", {"files": [{"name": "business.pdf"}]}),
        ("内部人机澄清", {"hide_from_ui": True}),
        ("查车牌 粤A12345 和交通政策", {}),
        ("查车牌 粤A·12345 和交通政策", {}),
        ("查联单编号 202612345 和交通政策", {}),
        ("查 192.168.0.1 的内容", {}),
    ],
)
def test_only_visible_public_query_text_is_admitted(text, metadata):
    assert search.public_search_text(text, metadata) is None


def test_rejected_input_adds_a_scoped_notice_without_enabling_the_tool():
    assert not search.public_search_input_notice()
    with search.public_search_scope(None, rejected_input=True):
        assert "Continue authorized CVCI queries" in search.public_search_input_notice()
        assert not search.public_search_admitted()
    assert not search.public_search_input_notice()


@pytest.mark.asyncio
async def test_public_search_scope_requires_its_own_lead_run_and_bounds_requests():
    broker = SimpleNamespace(search=AsyncMock(return_value=[{"title": "交通政策"}]))
    revalidate = AsyncMock(return_value="ticket")
    tool = search.cvci_public_web_search.coroutine
    runtime = SimpleNamespace(context={"run_id": "run-on"})
    with pytest.raises(ToolException):
        await tool("交通政策", runtime)

    async def off_run():
        with search.public_search_scope(None), pytest.raises(ToolException):
            await tool("交通政策", SimpleNamespace(context={"run_id": "run-off"}))

    admitted = search.PublicSearchRun("run-on", "请搜索交通政策", broker, revalidate)
    with search.public_search_scope(admitted):
        assert search.public_search_admitted()
        await asyncio.create_task(off_run())
        for rejected in (
            SimpleNamespace(context={"run_id": "run-off"}),
            SimpleNamespace(context={"run_id": "run-on", "is_subagent": True}),
        ):
            with pytest.raises(ToolException):
                await tool("交通政策", rejected)
        with pytest.raises(ToolException):
            await tool("联单材料", runtime)
        assert json.loads(await tool("交通政策", runtime))["results"]
        assert json.loads(await tool("交通政策", runtime))["results"]
        with pytest.raises(ToolException, match="两次"):
            await tool("交通政策", runtime)

    assert not search.public_search_admitted()
    assert broker.search.await_count == revalidate.await_count == 2


@pytest.mark.asyncio
async def test_broker_requests_only_the_query_and_normalizes_public_results(monkeypatch):
    requests = []

    def handle(request):
        requests.append(request)
        assert request.headers["X-CVCI-Web-Search-Key"] == "fixture"
        if request.url.path.endswith("/status"):
            assert request.method == "GET"
            return httpx.Response(200, json={"code": 0, "data": {"configured": True}})
        assert request.method == "POST"
        assert json.loads(request.content) == {"query": "公开政策", "authority": "transport"}
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "results": [
                        {"title": "政策原文", "url": "https://www.gov.cn/notice", "snippet": "公开内容"},
                        {"title": "内部", "url": "http://127.0.0.1/secret"},
                    ]
                },
            },
        )

    client_cls = httpx.AsyncClient
    monkeypatch.setattr(search.httpx, "AsyncClient", lambda **options: client_cls(transport=httpx.MockTransport(handle), **options))
    broker = search.SearchBroker("http://cvci-server:48083", "fixture")
    assert await broker.available()
    assert [result["url"] for result in await broker.search("公开政策", "transport")] == ["https://www.gov.cn/notice"]
    assert len(requests) == 2
