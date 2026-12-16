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


class PublicSearchTransportError(ToolException):
    """A public search transport failure with a safe diagnostic category."""

    def __init__(self, reason: str = "transport_unavailable", *, retryable: bool = False):
        self.reason = reason
        self.retryable = retryable
        super().__init__(reason)


def search_transport_error(error: BaseException) -> PublicSearchTransportError:
    errors = error.exceptions if isinstance(error, BaseExceptionGroup) else (error,)
    retryable = False
    timed_out = False
    for item in errors:
        if isinstance(item, BaseExceptionGroup):
            failure = search_transport_error(item)
            if failure.reason in {"provider_auth", "rate_limited"}:
                return failure
            retryable |= failure.retryable
            timed_out |= failure.reason == "timeout"
        elif isinstance(item, httpx.HTTPStatusError):
            status = item.response.status_code
            if status in {401, 403}:
                return PublicSearchTransportError("provider_auth")
            if status == 429:
                return PublicSearchTransportError("rate_limited")
            retryable |= status in {502, 503, 504}
        else:
            timed_out |= isinstance(item, (TimeoutError, httpx.TimeoutException))
            retryable |= timed_out or isinstance(item, (httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError))
    return PublicSearchTransportError("timeout" if timed_out else "transport_unavailable", retryable=retryable)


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

    async def _call(self, query: str | None):
        try:
            async with (
                asyncio.timeout(10 if query is not None else 4),
                cleversee_httpx_client(headers={"X-API-Key": self.key}) as http_client,
                streamable_http_client(CLEVERSEE_URL, http_client=http_client) as (incoming, outgoing, _),
                ClientSession(incoming, outgoing) as session,
            ):
                await session.initialize()
                if query is None:
                    tools = await session.list_tools()
                    return any(entry.name == CLEVERSEE_TOOL for entry in tools.tools)
                return await session.call_tool(CLEVERSEE_TOOL, arguments={"query": query})
        except Exception as exc:
            raise search_transport_error(exc) from None

    async def probe(self) -> bool:
        """Check MCP connectivity and tool discovery without executing a search."""
        return await self._call(None)

    async def search(self, query: str) -> list[dict]:
        response = await self._call(query)
        if response.isError:
            payload = response.structuredContent
            code = payload.get("status", payload.get("code")) if isinstance(payload, Mapping) else None
            if code in (401, 403, "401", "403"):
                raise PublicSearchTransportError("provider_auth")
            if code in (429, "429"):
                raise PublicSearchTransportError("rate_limited")
            raise PublicSearchTransportError()
        payload = response.structuredContent
        if isinstance(payload, Mapping):
            rows = payload.get("results", payload.get("pageItems"))
            if isinstance(rows, list):
                return public_result_rows(rows)
        rows = []
        contains_links = False
        for item in response.content:
            if item.type == "text":
                contains_links |= "https://" in item.text or "http://" in item.text
                rows.extend(_markdown_rows(item.text))
        if contains_links and not any(row.get("url") for row in rows):
            # A changed Markdown format must not look like an empty search.
            raise PublicSearchTransportError()
        return public_result_rows(rows)
