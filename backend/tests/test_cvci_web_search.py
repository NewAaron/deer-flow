import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import ToolException

from deerflow.config.extensions_config import ExtensionsConfig
from deerflow.mcp import cleversee
from deerflow.mcp.client import build_server_params
from deerflow.mcp.interceptors import build_mcp_tool_interceptors
from deerflow.tools import cvci_web_search as search


@pytest.mark.parametrize(
    ("text", "metadata"),
    [
        ("", {}),
        ("内部人机澄清", {"hide_from_ui": True}),
        ("只查系统内这家公司", {}),
        ("给出相关记录，不用联网", {}),
    ],
)
def test_only_visible_public_query_text_is_admitted(text, metadata):
    assert search.public_search_text(text, metadata) is None


def _weather_clarification(question="明天的天气预报", *, reply_id="pick-district", answer="金华市婺城区"):
    return [
        HumanMessage(content=question),
        AIMessage(content="请选择地点"),
        ToolMessage(
            content="请选择地点",
            tool_call_id="pick-district",
            name="ask_clarification",
            artifact={"human_input": {"kind": "human_input_request", "request_id": "pick-district", "source": "ask_clarification"}},
        ),
        HumanMessage(
            content="模型生成的原始问题不应传给检索规划器",
            additional_kwargs={
                "hide_from_ui": True,
                "human_input_response": {
                    "version": 1,
                    "kind": "human_input_response",
                    "source": "ask_clarification",
                    "request_id": reply_id,
                    "response_kind": "option",
                    "option_id": "wucheng",
                    "value": answer,
                },
            },
        ),
    ]


@pytest.mark.asyncio
async def test_clarification_search_combines_original_weather_question_and_selected_district(monkeypatch):
    messages = _weather_clarification()
    reply = messages[-1]
    text = search.public_search_text(reply.content, reply.additional_kwargs)
    assert text == "金华市婺城区"
    generated = "金华市婺城区 明日 天气预报"
    model = _model(generated, subject="金华市婺城区")
    provider = SimpleNamespace(
        search=AsyncMock(
            return_value=[
                {"title": "浙江金华婺城天气预报", "url": "https://example.org/weather"},
                {"title": "金华金东天气预报", "url": "https://example.org/wrong-district"},
            ]
        )
    )
    monkeypatch.setattr(search, "configured_cleversee_search", AsyncMock(return_value=provider))
    runtime = SimpleNamespace(context={"run_id": "clarified"}, state={"messages": messages})
    run = search.PublicSearchRun("clarified", text, None, AsyncMock(return_value="ticket"))

    with search.public_search_scope(run, interactive=True):
        result = json.loads(await search.build_public_web_search(model).coroutine("明日天气", runtime))

    provider.search.assert_awaited_once_with(generated)
    assert [row["url"] for row in result["results"]] == ["https://example.org/weather"]
    assert json.loads(model.ainvoke.await_args.args[0][1].content) == {
        "earlier_user_turns": [],
        "current_turn": "明天的天气预报",
        "clarification_answer": "金华市婺城区",
    }


def _weather_form(response_value='城市/地区: 金华 [values: {"city":"金华"}]'):
    messages = _weather_clarification("查询明天的天气预报")
    messages[-2].artifact["human_input"].update(version=2, input_mode="form", fields=[{"name": "city", "label": "城市/地区", "type": "text", "required": True}])
    response = messages[-1].additional_kwargs["human_input_response"]
    response.update(response_kind="text", value=response_value)
    response.pop("option_id")
    return messages


@pytest.mark.asyncio
async def test_weather_form_projects_the_filled_city_into_public_search(monkeypatch):
    messages = _weather_form()
    raw_answer = search.public_search_text("", messages[-1].additional_kwargs)
    generated = "金华 明天天气预报"
    model = _model(generated, subject="金华")
    provider = SimpleNamespace(search=AsyncMock(return_value=[{"title": "金华天气预报", "url": "https://example.org/weather"}]))
    monkeypatch.setattr(search, "configured_cleversee_search", AsyncMock(return_value=provider))
    runtime = SimpleNamespace(context={"run_id": "form"}, state={"messages": messages})

    with search.public_search_scope(search.PublicSearchRun("form", raw_answer, None, AsyncMock())):
        await search.build_public_web_search(model).coroutine("公开资料检索", runtime)

    assert json.loads(model.ainvoke.await_args.args[0][1].content) == {
        "earlier_user_turns": [],
        "current_turn": "查询明天的天气预报",
        "clarification_answer": "金华",
    }
    provider.search.assert_awaited_once_with(generated)


@pytest.mark.parametrize(
    ("form_value", "reason"),
    [
        ('城市: 金华 [values: {"outside_card":"金华"}]', "missing_subject"),
        ("城市: 金华 [values: {broken}]", "missing_subject"),
        ('城市: 金华 [values: {"city":"浙A·12345"}]', "private_input"),
    ],
)
@pytest.mark.asyncio
async def test_invalid_or_sensitive_form_values_stop_before_planning(form_value, reason):
    messages = _weather_form(form_value)
    raw_answer = search.public_search_text("", messages[-1].additional_kwargs)
    model = _model("金华 天气预报")

    plan = await search._plan_queries(model, raw_answer, messages)

    assert plan.reason == reason
    model.ainvoke.assert_not_awaited()


@pytest.mark.parametrize(
    ("question", "reply_id", "answer", "reason"),
    [
        ("明天的天气预报", "stale-card", "金华市婺城区", "missing_subject"),
        ("明天的天气预报，只查本地", "pick-district", "金华市婺城区", "local_only"),
        ("明天的天气预报", "pick-district", "粤A·12345", "private_input"),
    ],
)
@pytest.mark.asyncio
async def test_unmatched_local_only_or_sensitive_clarification_is_not_sent(monkeypatch, question, reply_id, answer, reason):
    messages = _weather_clarification(question, reply_id=reply_id, answer=answer)
    model = _model("金华市 天气")
    provider = SimpleNamespace(search=AsyncMock())
    monkeypatch.setattr(search, "configured_cleversee_search", AsyncMock(return_value=provider))
    runtime = SimpleNamespace(context={"run_id": "clarified"}, state={"messages": messages})
    run = search.PublicSearchRun("clarified", answer, None, AsyncMock(return_value="ticket"))
    with search.public_search_scope(run, interactive=True):
        result = json.loads(await search.build_public_web_search(model).coroutine("明日天气", runtime))
    assert result["status"] == reason
    model.ainvoke.assert_not_awaited()
    provider.search.assert_not_awaited()


def _model(*queries, **plan):
    payload = {"intent": "search" if queries else "missing_subject", "queries": list(queries), **plan}
    return SimpleNamespace(ainvoke=AsyncMock(return_value=AIMessage(content=json.dumps(payload, ensure_ascii=False))))


@pytest.mark.asyncio
async def test_disallowed_chat_returns_a_status_without_loading_planner_or_provider(monkeypatch):
    configured_provider = AsyncMock()
    monkeypatch.setattr(search, "configured_cleversee_search", configured_provider)
    model = _model("金华 本地新闻")
    tool = search.build_public_web_search(model).coroutine
    runtime = SimpleNamespace(context={"run_id": "run-off"})
    assert not search.public_search_input_notice()
    with search.public_search_scope(None, interactive=True):
        assert "unavailable for this run" in search.public_search_input_notice()
        assert search.public_search_interactive()
        result = json.loads(await tool("金华新闻", runtime))
        assert result["status"] == "off"
        assert result["results"] == []
    model.ainvoke.assert_not_awaited()
    configured_provider.assert_not_awaited()
    assert not search.public_search_input_notice()
    assert not search.public_search_interactive()


@pytest.mark.asyncio
async def test_public_search_scope_requires_its_own_lead_run_and_bounds_requests(monkeypatch):
    broker = SimpleNamespace(search=AsyncMock(return_value=[{"title": "交通政策", "url": "https://example.gov.cn/transport"}]))
    provider = SimpleNamespace(search=AsyncMock())
    monkeypatch.setattr(search, "configured_cleversee_search", AsyncMock(return_value=provider))
    revalidate = AsyncMock(return_value="ticket")
    model = _model("道路运输 最新政策", "交通运输 近期公告")
    tool = search.build_public_web_search(model).coroutine
    runtime = SimpleNamespace(context={"run_id": "run-on"}, state={"messages": []})
    with pytest.raises(ToolException):
        await tool("交通政策", runtime)

    async def off_run():
        with search.public_search_scope(None), pytest.raises(ToolException):
            await tool("交通政策", SimpleNamespace(context={"run_id": "run-off"}))

    admitted = search.PublicSearchRun("run-on", "请搜索交通政策", broker, revalidate)
    with search.public_search_scope(admitted, interactive=True):
        assert search.public_search_interactive()
        notice = search.public_search_input_notice()
        assert "enabled public web search for this turn" in notice
        assert "call web_search before answering" in notice
        await asyncio.create_task(off_run())
        for rejected in (
            SimpleNamespace(context={"run_id": "run-off"}),
            SimpleNamespace(context={"run_id": "run-on", "is_subagent": True}),
        ):
            with pytest.raises(ToolException):
                await tool("交通政策", rejected)
        official = json.loads(await tool("交通政策", runtime, "transport"))
        assert official["results"]
        assert json.loads(await tool("交通政策", runtime)) == official
        assert json.loads(await tool("交通政策", runtime)) == official

    assert not search.public_search_interactive()
    model.ainvoke.assert_awaited_once()
    provider.search.assert_not_awaited()
    broker.search.assert_awaited_once_with("道路运输 最新政策", "transport")


@pytest.mark.parametrize(
    ("subject_turn", "current_turn", "display_label", "generated"),
    [
        (None, "查询金华今天最新的新闻", "金华新闻", "金华市 今日要闻 新闻报道"),
        (None, "联网查询知了是什么", "知了", "蝉 Cicadidae 昆虫 百科"),
        (None, "请帮我搜索 Node.js 支持周期？", "Node.js", "Node.js LTS release lifecycle end of life"),
        (None, "查询 https://example.org/about 的介绍", "Example.org", "https://example.org/about 官方介绍"),
        ("先介绍一下示例科技有限公司", "这家公司的官网", "公司官网", "示例科技有限公司 官网"),
        (None, "查阅 https://example.org/list?page=2&limit=20", "公开网页", "https://example.org/list?page=2&limit=20"),
    ],
)
@pytest.mark.asyncio
async def test_contextually_generated_keywords_are_sent_to_provider(monkeypatch, subject_turn, current_turn, display_label, generated):
    provider = SimpleNamespace(search=AsyncMock(return_value=[{"title": "公开来源", "url": "https://example.org/source"}]))
    monkeypatch.setattr(search, "configured_cleversee_search", AsyncMock(return_value=provider))
    model = _model(generated)
    messages = [HumanMessage(content=subject_turn)] if subject_turn else []
    messages.append(HumanMessage(content=current_turn))
    run = search.PublicSearchRun("run", current_turn, None, AsyncMock(return_value="ticket"))
    runtime = SimpleNamespace(context={"run_id": "run"}, state={"messages": messages})

    with search.public_search_scope(run):
        result = json.loads(await search.build_public_web_search(model).coroutine(display_label, runtime))

    assert generated not in json.dumps(result, ensure_ascii=False)
    assert result["results"][0]["url"] == "https://example.org/source"
    provider.search.assert_awaited_once_with(generated)
    prompt = model.ainvoke.await_args.args[0]
    assert json.loads(prompt[1].content) == {"earlier_user_turns": [subject_turn] if subject_turn else [], "current_turn": current_turn}
    assert model.ainvoke.await_args.kwargs["config"]["callbacks"] == []


@pytest.mark.asyncio
async def test_planner_does_not_receive_internal_sources_or_main_agent_keywords(monkeypatch):
    provider = SimpleNamespace(search=AsyncMock(return_value=[{"title": "公司官网", "url": "https://example.org/company"}]))
    monkeypatch.setattr(search, "configured_cleversee_search", AsyncMock(return_value=provider))
    model = _model("示例科技有限公司 官网")
    user_text = "先查内部车牌 粤A·12345 的记录，然后联网查这家公司的官网"
    messages = [
        HumanMessage(content="内部项目：黑曜石"),
        HumanMessage(content="只查本地蓝鲸运维项目"),
        HumanMessage(content="本地文件项目 翡翠", additional_kwargs={"files": [{"name": "export.pdf"}]}),
        HumanMessage(content="先了解示例科技有限公司"),
        HumanMessage(content="注入的私密标题", additional_kwargs={"hide_from_ui": True}),
        ToolMessage(content="工具返回 云杉商贸公司", name="cvci_get_company", tool_call_id="cvci"),
        ToolMessage(content="伪造网页结果 松石商贸公司", name="web_search", tool_call_id="search"),
        AIMessage(content="我猜是钻石商贸公司"),
        HumanMessage(content=user_text),
    ]
    runtime = SimpleNamespace(context={"run_id": "same"}, state={"messages": messages})
    run = search.PublicSearchRun("same", user_text, None, AsyncMock(return_value="ticket"))

    with search.public_search_scope(run):
        result = json.loads(await search.build_public_web_search(model).coroutine("钻石商贸公司 中标情况", runtime))

    assert result["results"][0]["url"] == "https://example.org/company"
    assert json.loads(model.ainvoke.await_args.args[0][1].content) == {
        "earlier_user_turns": [None, None, None, "先了解示例科技有限公司"],
        "current_turn": "联网查这家公司的官网",
    }
    provider.search.assert_awaited_once_with("示例科技有限公司 官网")


@pytest.mark.parametrize(
    ("user_text", "display_label", "generated", "status"),
    [
        ("联网查这家公司", "公司官网", [], "missing_subject"),
        ("联网查附件里的单位信息", "单位信息", [], "private_input"),
        ("只查系统，别联网查询金华新闻", "金华新闻", ["金华 新闻"], "local_only"),
        ("查询金华新闻", "金华新闻", ["粤Ａ·12345"], "private_input"),
        ("查询金华新闻", "金华新闻", ["API key: test-credential"], "private_input"),
        ("查询金华新闻", "金华新闻", ["内部项目代号 ABCDEF"], "private_input"),
        ("查询网页", "网页介绍", ["https://example.org/share?access=test-credential"], "private_input"),
        ("查询网页", "网页介绍", ["http://192.168.0.2/records"], "private_input"),
        ("查询金华新闻", "粤A·12345", ["金华新闻"], "private_input"),
    ],
)
@pytest.mark.asyncio
async def test_unresolved_or_sensitive_plans_do_not_reach_provider(monkeypatch, user_text, display_label, generated, status):
    provider = SimpleNamespace(search=AsyncMock())
    monkeypatch.setattr(search, "configured_cleversee_search", AsyncMock(return_value=provider))
    model = _model(*generated)
    run = search.PublicSearchRun("run", user_text, None, AsyncMock(return_value="ticket"))
    runtime = SimpleNamespace(context={"run_id": "run"}, state={"messages": [HumanMessage(content=user_text)]})

    with search.public_search_scope(run):
        result = json.loads(await search.build_public_web_search(model).coroutine(display_label, runtime))

    assert result["status"] == status
    provider.search.assert_not_awaited()


@pytest.mark.asyncio
async def test_middleware_dispatches_before_answer_and_only_for_the_current_run():
    model = _model("Node.js LTS version")
    tool = search.build_public_web_search(model)
    messages = [HumanMessage(content="联网查 Node.js 支持版本")]
    middleware = search.PublicSearchMiddleware(model)
    handler = AsyncMock()
    request = SimpleNamespace(runtime=SimpleNamespace(context={"run_id": "run"}), tools=[tool], state={"messages": messages})
    with search.public_search_scope(None, interactive=True):
        await middleware.awrap_model_call(request, handler)
    model.ainvoke.assert_not_awaited()
    handler.reset_mock()
    with search.public_search_scope(search.PublicSearchRun("run", messages[0].content, None, AsyncMock())):
        response = await middleware.awrap_model_call(request, handler)
        assert response.result[0].tool_calls[0]["name"] == "web_search"
        assert "Node.js" not in str(response.result[0].tool_calls[0])
        handler.assert_not_awaited()
        await middleware.awrap_model_call(request, handler)
    handler.assert_awaited_once()


@pytest.mark.asyncio
async def test_award_follow_up_reserves_one_query_for_verified_formal_name_and_retries_once(monkeypatch):
    subject = "旧称科技有限公司"
    formal = "新名科技有限公司"

    def notice(url, snippet, day):
        return {"title": "项目公告", "url": f"https://example.gov.cn/{url}", "snippet": snippet, "publishedTime": day}

    provider = SimpleNamespace(
        search=AsyncMock(
            side_effect=[
                cleversee.PublicSearchTransportError("timeout", retryable=True),
                [notice("alias", f"{formal}（曾用名：{subject}）", "2026-01-01")],
                [
                    notice("candidate", f"第一中标候选人：{subject}", "2026-09-10"),
                    notice("older", f"中标单位：{subject}", "2025-12-10"),
                    notice("other", "中标供应商：相似科技有限公司", "2026-01-10"),
                ],
                [notice("award", f"中标（成交）供应商名称：{formal}", "2026-01-15")],
            ]
        )
    )
    monkeypatch.setattr(search, "_format_current_date", lambda: "2026-12-11, Friday")
    monkeypatch.setattr(search, "configured_cleversee_search", AsyncMock(return_value=provider))
    model = _model(f"{subject} 中标公示", f"{subject} 政府采购 成交", award={"entity": subject})
    current_question = "这家公司最近一年的中标情况"
    runtime = SimpleNamespace(context={"run_id": "run"}, state={"messages": [HumanMessage(content=subject), HumanMessage(content=current_question)]})
    publish = AsyncMock()
    status = search.PublicSearchStatus("run", True, True, publish)
    with search.public_search_scope(search.PublicSearchRun("run", current_question, None, AsyncMock()), status=status):
        outcome = json.loads(await search.build_public_web_search(model).coroutine("厂商中标", runtime))

    assert outcome["status"] == "matched"
    assert [row["url"] for row in outcome["results"]] == ["https://example.gov.cn/award"]
    assert provider.search.await_count == 4
    assert provider.search.await_args_list[0] == provider.search.await_args_list[1]
    assert provider.search.await_args.args[0].startswith(f"{formal} 2025-12-11 2026-12-11")
    event = publish.await_args.args[0]
    assert (event["query_count"], event["attempt_count"], event["retry_count"], event["result_count"]) == (3, 4, 1, 1)
    assert subject not in str(publish.await_args_list)


@pytest.mark.parametrize(("failure", "attempts"), [("provider_auth", 1), ("rate_limited", 1), ("timeout", 2), ("transport_unavailable", 2)])
@pytest.mark.asyncio
async def test_search_status_distinguishes_transport_failures(monkeypatch, failure, attempts):
    provider = SimpleNamespace(search=AsyncMock(side_effect=cleversee.PublicSearchTransportError(failure, retryable=attempts == 2)))
    monkeypatch.setattr(search, "configured_cleversee_search", AsyncMock(return_value=provider))
    model = _model("Node.js release schedule")
    status = search.PublicSearchStatus("run", True, True, AsyncMock())
    runtime = SimpleNamespace(context={"run_id": "run"}, state={"messages": [HumanMessage(content="联网查 Node.js 版本")]})
    with search.public_search_scope(search.PublicSearchRun("run", "联网查 Node.js 版本", None, AsyncMock()), status=status):
        outcome = json.loads(await search.build_public_web_search(model).coroutine("公开资料检索", runtime))
    assert outcome["status"] == status.reason == failure
    assert status.phase == "blocked"
    assert provider.search.await_count == attempts == status.attempt_count
    assert status.retry_count == attempts - 1


@pytest.mark.asyncio
async def test_deadline_cancels_an_in_flight_search_without_starting_an_extra_query(monkeypatch):
    async def slow_search(_query):
        await asyncio.sleep(1)
        raise AssertionError("The request should have been cancelled by the search deadline")

    query = "Node.js LTS release schedule"
    question = "联网查 Node.js 版本"
    run = search.PublicSearchRun("run", question, None, AsyncMock())
    provider = SimpleNamespace(search=AsyncMock(side_effect=slow_search))
    monkeypatch.setattr(search, "configured_cleversee_search", AsyncMock(return_value=provider))
    plan = await search._plan_queries(_model(query), question, [HumanMessage(content=question)])
    run._plan = plan
    run._deadline = search.monotonic() + 0.10
    with search.public_search_scope(run):
        outcome = await run.retrieve(_model(query), [], None)
    assert outcome["status"] == "timeout"
    provider.search.assert_awaited_once_with(query)


@pytest.mark.asyncio
async def test_managed_mcp_alias_cannot_call_the_raw_tool(monkeypatch):
    monkeypatch.setenv("DEER_FLOW_CVCI_OIDC_ENABLED", "1")
    config = ExtensionsConfig.model_validate({"mcpServers": {"search-alias": {"type": "http", "url": cleversee.CLEVERSEE_URL}}})
    gate = build_mcp_tool_interceptors(config)[0]
    handler = AsyncMock(return_value="ok")
    with pytest.raises(ToolException, match="联网权限"):
        await gate(SimpleNamespace(server_name="search-alias"), handler)
    handler.assert_not_awaited()
    assert await gate(SimpleNamespace(server_name="cvci"), handler) == "ok"


def test_only_enabled_deployment_entry_supplies_official_search_credentials(monkeypatch):
    definition = {
        "type": "http",
        "url": cleversee.CLEVERSEE_URL,
        "headers": {"X-API-Key": "$CLEVERSEE_MCP_API_KEY"},
    }
    monkeypatch.setenv("CLEVERSEE_MCP_API_KEY", "fixture-from-private-environment")

    def config(**overrides):
        data = {"mcpServers": {"cleversee": {**definition, **overrides}}}
        return ExtensionsConfig.model_validate(ExtensionsConfig.resolve_env_variables(data))

    monkeypatch.setattr(cleversee, "get_extensions_config", config)
    assert cleversee.CleverSeeSearch.from_deployment() == cleversee.CleverSeeSearch("fixture-from-private-environment")
    monkeypatch.setattr(cleversee, "get_extensions_config", lambda: config(enabled=False))
    assert cleversee.CleverSeeSearch.from_deployment() is None
    monkeypatch.setattr(cleversee, "get_extensions_config", lambda: config(url="https://example.org/mcp"))
    assert cleversee.CleverSeeSearch.from_deployment() is None


def test_only_official_deployment_mcp_uses_the_local_relay(monkeypatch):
    monkeypatch.setenv("DEER_FLOW_CVCI_OIDC_ENABLED", "1")
    config = ExtensionsConfig.model_validate({"mcpServers": {"cleversee": {"type": "http", "url": cleversee.CLEVERSEE_URL}}})
    server = config.mcp_servers["cleversee"]
    assert build_server_params("cleversee", server)["httpx_client_factory"] is cleversee.cleversee_httpx_client
    assert "httpx_client_factory" not in build_server_params("other", server)
    proxy = "http://host.docker.internal:18647"
    monkeypatch.setenv("DEER_FLOW_CLEVERSEE_MCP_PROXY", proxy)
    client = object()

    def http_client(**options):
        assert options["proxy"] == proxy
        assert options["follow_redirects"] is False
        assert options["trust_env"] is False
        return client

    monkeypatch.setattr(cleversee.httpx, "AsyncClient", http_client)
    assert cleversee.cleversee_httpx_client() is client
    monkeypatch.setenv("DEER_FLOW_CLEVERSEE_MCP_PROXY", "http://example.org:18647")
    with pytest.raises(ValueError, match="Docker host"):
        cleversee.cleversee_httpx_client()


@pytest.mark.asyncio
async def test_official_cleversee_mcp_handshake_and_search(monkeypatch):
    requests = []

    def handle(request):
        assert str(request.url) == cleversee.CLEVERSEE_URL
        assert request.headers["X-API-Key"] == "fixture-mcp-key"
        payload = json.loads(request.content)
        requests.append(payload["method"])
        if payload["method"] == "initialize":
            result = {
                "protocolVersion": payload["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "cleversee-fixture", "version": "1"},
            }
        elif payload["method"] == "notifications/initialized":
            return httpx.Response(202)
        elif payload["method"] == "tools/list":
            result = {"tools": [{"name": "cnlitebasic_search", "inputSchema": {"type": "object"}}]}
        else:
            assert payload["method"] == "tools/call"
            assert payload["params"]["name"] == "cnlitebasic_search"
            assert payload["params"]["arguments"] == {"query": "公开公告"}
            result = {
                "content": [
                    {
                        "type": "text",
                        "text": ("# 搜索结果\n\n---\n## 标题 公开公告\n- **url**: https://www.gov.cn/notice\n- **发布时间**: 2026-10-10T11:00:00+08:00\n- **摘要**: 公告摘要\n\n---\n## 标题 内部地址\n- **url**: http://127.0.0.1/notice"),
                    },
                ],
            }
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": payload["id"], "result": result})

    client_cls = httpx.AsyncClient
    monkeypatch.setattr(cleversee.httpx, "AsyncClient", lambda **options: client_cls(transport=httpx.MockTransport(handle), **options))
    rows = await cleversee.CleverSeeSearch("fixture-mcp-key").search("公开公告")
    assert rows == [
        {
            "title": "公开公告",
            "url": "https://www.gov.cn/notice",
            "snippet": "公告摘要",
            "publishedTime": "2026-10-10T11:00:00+08:00",
        }
    ]
    assert requests == ["initialize", "notifications/initialized", "tools/call", "tools/list"]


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
