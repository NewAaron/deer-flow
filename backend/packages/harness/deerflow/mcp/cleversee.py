"""Deployment-owned CleverSee search transport for the CVCI assistant."""

import asyncio
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx
from langchain_core.tools import ToolException
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from deerflow.community.url_safety import safe_public_result_url
from deerflow.config.extensions_config import ExtensionsConfig, get_extensions_config
from deerflow.mcp.headers import illegal_header_value_reason

CLEVERSEE_SERVER = "cleversee"
CLEVERSEE_HOST = "iqs-mcp.aliyuncs.com"
CLEVERSEE_URL = f"https://{CLEVERSEE_HOST}/mcp-servers/iqs-mcp-server-unifiedsearch"
CLEVERSEE_TOOL = "cnlitebasic_search"
_MARKDOWN_LINK = re.compile(r"\[([^\]\n]{1,300})\]\((https?://[^\s)]+)\)", re.IGNORECASE)
_MARKDOWN_FIELD = re.compile(r"^[-*]\s*(?:\*\*)?([^:*：]{1,24})(?:\*\*)?\s*[:：]\s*(.*)$")
_BARE_URL = re.compile(r"^<?(https?://[^\s>]+)>?$", re.IGNORECASE)


def _relay_url() -> str | None:
    value = os.getenv("DEER_FLOW_CLEVERSEE_MCP_PROXY")
    if not value:
        return None
    match = re.fullmatch(r"http://host\.docker\.internal:([1-9][0-9]{0,4})", value)
    if match is None or int(match[1]) > 65535:
        raise ValueError("The CleverSee relay must use an explicit port on the Docker host.")
    return value


def cleversee_httpx_client(headers=None, timeout=None, auth=None) -> httpx.AsyncClient:
    """Connect to CleverSee directly or through the deployment's Docker host relay."""
    return httpx.AsyncClient(
        headers=headers,
        timeout=10 if timeout is None else timeout,
        auth=auth,
        proxy=_relay_url(),
        follow_redirects=False,
        trust_env=False,
    )


def managed_search_servers(config: ExtensionsConfig) -> set[str]:
    """Identify the reserved plugin and aliases of the official MCP host."""
    names = {CLEVERSEE_SERVER}
    for name, server in config.mcp_servers.items():
        try:
            host = urlsplit(server.url or "").hostname
        except ValueError:
            continue
        if host and host.rstrip(".") == CLEVERSEE_HOST:
            names.add(name)
    return names


def public_result_rows(rows: list) -> list[dict]:
    results = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        url = safe_public_result_url(row.get("url") or row.get("link"))
        title = row.get("title")
        if not url or url in seen or not isinstance(title, str) or not title.strip():
            continue
        snippet = row.get("snippet")
        published = row.get("publishedTime")
        seen.add(url)
        results.append(
            {
                "url": url,
                "title": title.strip()[:300],
                "snippet": snippet.strip()[:1000] if isinstance(snippet, str) else "",
                "publishedTime": published.strip()[:64] if isinstance(published, str) else None,
            }
        )
        if len(results) == 5:
            break
    return results


def _markdown_rows(markdown: str) -> list[dict]:
    rows: list[dict] = []
    current: dict = {}
    in_summary = False
    for line in markdown[:30_000].splitlines():
        line = line.strip()
        if not line or line == "---":
            continue
        if field := _MARKDOWN_FIELD.fullmatch(line):
            name, value = field[1].strip().lower(), field[2].strip()
            in_summary = name in {"摘要", "snippet"}
            if name in {"url", "链接", "来源"} and current:
                link = _MARKDOWN_LINK.fullmatch(value)
                bare = _BARE_URL.fullmatch(value)
                if link or bare:
                    current["url"] = link[2] if link else bare[1]
            elif name in {"发布时间", "发布日期", "publishedtime"} and current:
                current["publishedTime"] = value
            elif in_summary and current:
                current["snippet"] = value
        elif line.startswith("#"):
            title = re.sub(r"^标题\s*[:：]?\s*", "", line.lstrip("# "))
            link = _MARKDOWN_LINK.fullmatch(title)
            current = {"title": link[1], "url": link[2]} if link else {"title": title}
            rows.append(current)
            in_summary = bool(link)
        elif in_summary and current:
            current["snippet"] = (current.get("snippet", "") + "\n" + line).lstrip()[:1000]
        else:
            rows.extend({"title": label, "url": url} for label, url in _MARKDOWN_LINK.findall(line))
    return rows


@dataclass(frozen=True)
class CleverSeeSearch:
    key: str = field(repr=False)

    @classmethod
    def from_deployment(cls) -> "CleverSeeSearch | None":
        server = get_extensions_config().mcp_servers.get(CLEVERSEE_SERVER)
        if server is None or not server.enabled or server.type != "http" or server.url != CLEVERSEE_URL:
            return None
        key = next((value for name, value in server.headers.items() if name.lower() == "x-api-key"), "")
        if not key or key.startswith("$") or illegal_header_value_reason(key) is not None:
            return None
        _relay_url()
        return cls(key)

    async def search(self, query: str) -> list[dict]:
        try:
            async with (
                asyncio.timeout(12),
                cleversee_httpx_client(headers={"X-API-Key": self.key}) as http_client,
                streamable_http_client(CLEVERSEE_URL, http_client=http_client) as (incoming, outgoing, _),
                ClientSession(incoming, outgoing) as session,
            ):
                await session.initialize()
                response = await session.call_tool(CLEVERSEE_TOOL, arguments={"query": query})
        except Exception:
            raise ToolException("CleverSee 公网搜索暂不可用，请稍后再试。") from None
        if response.isError:
            raise ToolException("CleverSee 公网搜索失败，请稍后再试。")
        payload = response.structuredContent
        if isinstance(payload, Mapping):
            rows = payload.get("results", payload.get("pageItems"))
            if isinstance(rows, list):
                return public_result_rows(rows)
        rows = []
        for item in response.content:
            if item.type == "text":
                rows.extend(_markdown_rows(item.text))
        return public_result_rows(rows)
