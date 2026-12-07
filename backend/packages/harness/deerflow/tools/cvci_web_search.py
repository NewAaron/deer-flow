"""Run-scoped public web search for the CVCI chat deployment."""

import json
import os
import re
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Literal
from urllib.parse import urlsplit

import httpx
from langchain.tools import ToolRuntime, tool
from langchain_core.tools import ToolException

from deerflow.community.url_safety import safe_public_result_url

_PRIVATE_INPUT = re.compile(
    r"https?://|\blocalhost\b|\b[\w.-]+\.(?:internal|local|lan)\b"
    r"|\b(?:(?:10|127)\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b"
    r"|[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼][A-Z][·•・ .]?[A-Z0-9]{5,6}(?![A-Z0-9])"
    r"|(?:联单|档案)(?:编号|号|\s*ID)\s*[:：]?\s*[A-Z0-9][A-Z0-9_-]{3,}",
    re.IGNORECASE,
)
_UNAVAILABLE = "公网搜索暂不可用，请稍后再试。"
_PUBLIC_QUERY_REQUIRED = "请单独发送不含业务编号、车牌、链接或附件的公开检索词。"

OfficialAuthority = Literal["transport", "public_security", "legislation", "housing", "environment"]


@dataclass(frozen=True)
class SearchBroker:
    origin: str
    key: str = field(repr=False)

    @classmethod
    def from_environment(cls) -> "SearchBroker | None":
        origin = os.getenv("DEER_FLOW_CVCI_WEB_SEARCH_ORIGIN", "").rstrip("/")
        key_file = os.getenv("DEER_FLOW_CVCI_WEB_SEARCH_KEY_FILE")
        if not origin or not key_file:
            return None
        try:
            url = urlsplit(origin)
            if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password or url.path or url.query or url.fragment:
                return None
            key = Path(key_file).read_text(encoding="utf-8").strip()
        except (OSError, ValueError):
            return None
        return cls(origin, key) if re.fullmatch(r"[\x21-\x7e]{32,512}", key) else None

    async def _request(self, path: str, *, query: str | None = None, authority: OfficialAuthority | None = None) -> dict:
        url = f"{self.origin}/admin-api/cvci/internal/deerflow/web-search/{path}"
        headers = {"X-CVCI-Web-Search-Key": self.key}
        try:
            async with httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=10 if query is not None else 2) as client:
                if query is None:
                    response = await client.get(url, headers=headers)
                else:
                    body = {"query": query}
                    if authority is not None:
                        body["authority"] = authority
                    response = await client.post(url, headers=headers, json=body)
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError):
            raise ToolException(_UNAVAILABLE) from None
        if not isinstance(payload, dict) or payload.get("code") != 0 or not isinstance(payload.get("data"), dict):
            raise ToolException(_UNAVAILABLE)
        return payload["data"]

    async def available(self) -> bool:
        try:
            return (await self._request("status")).get("configured") is True
        except ToolException:
            return False

    async def search(self, query: str, authority: OfficialAuthority | None = None) -> list[dict]:
        data = await self._request("query", query=query, authority=authority)
        results = data.get("results")
        if not isinstance(results, list):
            raise ToolException(_UNAVAILABLE)
        public_results = []
        for result in results[:5]:
            if not isinstance(result, dict):
                continue
            url = safe_public_result_url(result.get("url"))
            if url and isinstance(result.get("title"), str):
                public_results.append(
                    {
                        "title": result["title"],
                        "url": url,
                        "snippet": result.get("snippet", ""),
                        "publishedTime": result.get("publishedTime"),
                    }
                )
        return public_results


@dataclass
class PublicSearchRun:
    run_id: str
    user_text: str = field(repr=False)
    broker: SearchBroker = field(repr=False)
    revalidate: Callable[[], Awaitable[str]] = field(repr=False)
    _calls: int = field(default=0, init=False)
    _lock: Lock = field(default_factory=Lock, init=False, repr=False)

    def claim_query(self, requested: str) -> str:
        query = " ".join(requested.split())
        if not 1 <= len(query) <= 500 or query not in self.user_text or _PRIVATE_INPUT.search(query):
            raise ToolException(_PUBLIC_QUERY_REQUIRED)
        with self._lock:
            if self._calls >= 2:
                raise ToolException("本轮已达到两次公网搜索上限。")
            self._calls += 1
        return query


_scope: ContextVar[tuple[PublicSearchRun | None, bool]] = ContextVar("cvci_public_search_run", default=(None, False))


def public_search_text(text: str, metadata: Mapping) -> str | None:
    """Bind the tool's search terms to this turn's visible, non-business input."""
    compact = " ".join(text.split())
    if not compact or metadata.get("files") or metadata.get("hide_from_ui") or _PRIVATE_INPUT.search(compact):
        return None
    return compact


@contextmanager
def public_search_scope(scope: PublicSearchRun | None, *, rejected_input: bool = False) -> Iterator[None]:
    token = _scope.set((scope, rejected_input))
    try:
        yield
    finally:
        _scope.reset(token)


def public_search_admitted() -> bool:
    return _scope.get()[0] is not None


def public_search_input_notice() -> str:
    if not _scope.get()[1]:
        return ""
    return (
        "Public web search was withheld for this turn because the visible input was unsuitable for public search. "
        "Continue authorized CVCI queries as usual. In the reply, explain in the user's language that public "
        "search phrases must be sent separately without business identifiers, licence plates, links, or attachments."
    )


@tool("web_search", parse_docstring=True)
async def cvci_public_web_search(query: str, runtime: ToolRuntime, authority: OfficialAuthority | None = None) -> str:
    """Search public webpages for a current fact, public policy, or other timely information.

    Use only when needed for this message. Cite the actual result URLs in the final answer.

    Args:
        query: A contiguous search phrase copied from the user's current visible message.
        authority: Restrict official-policy searches to the relevant authority. Use transport for transport rules,
            public_security for vehicle registration or driving licences, legislation for national laws and
            State Council regulations, housing for urban construction, and environment for ecological rules.
            Leave empty for general web searches.
    """
    scope, _ = _scope.get()
    context = runtime.context
    if scope is None or not isinstance(context, Mapping) or context.get("run_id") != scope.run_id or context.get("is_subagent"):
        raise ToolException("本轮未启用公网搜索。")
    requested = scope.claim_query(query)
    await scope.revalidate()
    return json.dumps({"results": await scope.broker.search(requested, authority)}, ensure_ascii=False)
