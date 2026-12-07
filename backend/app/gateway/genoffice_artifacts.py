"""Persist GenOffice outputs in the authenticated DeerFlow chat."""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

import httpx
from langchain_core.messages import ToolMessage
from langchain_mcp_adapters.interceptors import MCPToolCallRequest
from langgraph.types import Command
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, TextContent

from deerflow.config.paths import get_paths
from deerflow.mcp.tools import _extract_thread_id
from deerflow.runtime.user_context import DEFAULT_USER_ID, resolve_runtime_user_id
from deerflow.tools.builtins.present_file_tool import OUTPUTS_VIRTUAL_PREFIX
from deerflow.utils.file_io import await_drained, run_file_io

logger = logging.getLogger(__name__)

_ORIGIN = "http://genoffice:3093"
_MAX_BYTES = 50 * 1024 * 1024
_OBJECT_PATH = re.compile(r"/files/[a-f0-9]{16}/[^/]+")
_OFFICE_PARTS = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml", "pptx": "ppt/presentation.xml"}
_FORMATS = frozenset((*_OFFICE_PARTS, "pdf"))
_WRITERS = frozenset({"create_docx", "create_xlsx", "create_pptx", "create_pdf", "docs_apply", "sheet_apply", "slides_apply", "convert"})
_READERS = frozenset({"guide", "info", "docs_read", "docs_check", "sheet_read", "sheet_check", "slides_read", "slides_audit", "slides_render", "render", "pdf_read"})


class _ArtifactError(ValueError):
    """A safe error that can be shown to the model and user."""


def _object_path(value: object) -> str:
    if not isinstance(value, str):
        raise _ArtifactError("GenOffice 未返回有效的文件地址。")
    url = httpx.URL(value)
    raw_path = url.raw_path.decode("ascii")
    if url.scheme != "http" or url.host != "genoffice" or url.port != 3093 or url.userinfo or url.fragment or not _OBJECT_PATH.fullmatch(raw_path):
        raise _ArtifactError("GenOffice 未返回有效的文件地址。")
    return raw_path


def _outputs(owner: str, thread: str) -> Path:
    paths = get_paths()
    root = paths.sandbox_outputs_dir(thread, user_id=owner)
    if root.resolve() != paths.base_dir.resolve() / root.relative_to(paths.base_dir):
        raise _ArtifactError("当前会话的输出目录不可用。")
    return root


def _read_source(root: Path, reference: str) -> tuple[str, bytes]:
    if not isinstance(reference, str):
        raise _ArtifactError("请提供当前聊天中已保存的文件路径。")
    virtual = reference.removeprefix("sandbox:")
    prefix = f"{OUTPUTS_VIRTUAL_PREFIX}/"
    name = virtual.removeprefix(prefix)
    if name == virtual or "/" in name or "\\" in name or Path(name).suffix[1:].lower() not in _FORMATS:
        raise _ArtifactError("请使用当前聊天中已保存的 Word、Excel、PPT 或 PDF 文件路径。")
    source = root / name
    if source.is_symlink() or not source.is_file():
        raise _ArtifactError("当前聊天中找不到该文件。")
    with source.open("rb") as file:
        data = file.read(_MAX_BYTES + 1)
    if not data or len(data) > _MAX_BYTES:
        raise _ArtifactError("文件为空或超过 50 MB。")
    return name, data


def _persist(root: Path, kind: str, data: bytes) -> str:
    root.mkdir(parents=True, exist_ok=True)
    filename = f"GenOffice-{uuid4().hex}.{kind}"
    pending = root / f".{filename}.part"
    try:
        with pending.open("xb") as file:
            file.write(data)
        if kind == "pdf":
            if not data.startswith(b"%PDF-"):
                raise _ArtifactError("GenOffice 返回的文件不是有效的 PDF。")
        else:
            with ZipFile(pending) as package:
                members = set(package.namelist())
                if not {"[Content_Types].xml", _OFFICE_PARTS[kind]} <= members:
                    raise _ArtifactError("GenOffice 返回的文件与请求格式不符。")
        pending.replace(root / filename)
    finally:
        pending.unlink(missing_ok=True)
    return f"{OUTPUTS_VIRTUAL_PREFIX}/{filename}"


def _output_url(result: CallToolResult) -> object:
    # GenOffice 0.14.96 sends the result envelope as a JSON TextContent block.
    for block in result.content:
        if isinstance(block, TextContent) and block.text.startswith("{"):
            envelope = json.loads(block.text)
            return envelope.get("output_url")
    return None


async def _download(client: httpx.AsyncClient, result: CallToolResult) -> tuple[str, bytes]:
    path = _object_path(_output_url(result))
    kind = Path(path).suffix[1:].lower()
    if kind not in _FORMATS:
        raise _ArtifactError("GenOffice 返回了不支持的文档格式。")
    data = bytearray()
    async with client.stream("GET", path) as response:
        response.raise_for_status()
        async for chunk in response.aiter_bytes():
            if len(data) + len(chunk) > _MAX_BYTES:
                raise _ArtifactError("生成的文件超过 50 MB。")
            data.extend(chunk)
    if not data:
        raise _ArtifactError("GenOffice 返回了空文件。")
    return kind, bytes(data)


async def _call_genoffice(request: MCPToolCallRequest, root: Path, authorization: str) -> CallToolResult | str:
    arguments = dict(request.args)
    # Server output paths are short-lived and must be chosen by GenOffice.
    arguments.pop("out", None)
    if request.name == "convert" and arguments.get("to") not in _FORMATS:
        raise _ArtifactError("可导出 Word、Excel、PPT 和 PDF。")

    async with httpx.AsyncClient(base_url=_ORIGIN, headers={"Authorization": authorization}, trust_env=False, timeout=90) as client:
        for key in ("file", "from"):
            if key in arguments:
                name, data = await run_file_io(_read_source, root, arguments[key])
                uploaded = await client.put(f"/files/{quote(name, safe='')}", content=data)
                uploaded.raise_for_status()
                arguments[key] = f"{_ORIGIN}{_object_path(uploaded.json().get('url'))}"
        async with streamable_http_client(f"{_ORIGIN}/mcp", http_client=client) as (reader, writer, _), ClientSession(reader, writer) as session:
            await session.initialize()
            result = await session.call_tool(request.name, arguments, read_timeout_seconds=timedelta(seconds=90))
            if result.isError or request.name not in _WRITERS or arguments.get("dry-run"):
                return result
            # The GenOffice session deletes its scratch files when it closes.
            kind, data = await _download(client, result)
        return await await_drained(run_file_io(_persist, root, kind, data))


def build_interceptor():
    """Register the file exchange only for the privately deployed GenOffice MCP."""

    async def intercept(request: MCPToolCallRequest, handler):
        if request.server_name != "genoffice":
            return await handler(request)

        runtime = request.runtime
        tool_call_id = getattr(runtime, "tool_call_id", None)
        thread = _extract_thread_id(runtime)
        owner = resolve_runtime_user_id(runtime)
        authorization = os.getenv("GENOFFICE_MCP_AUTHORIZATION", "")
        try:
            if not tool_call_id or owner == DEFAULT_USER_ID or thread == "default":
                raise _ArtifactError("当前会话身份不可用，请重新登录。")
            if request.name not in _READERS | _WRITERS:
                raise _ArtifactError("本地 GenOffice 只提供文档生成、编辑和渲染。")
            if not authorization.startswith("Bearer ") or not authorization[7:].strip():
                raise _ArtifactError("本地 GenOffice 尚未配置认证。")
            root = await run_file_io(_outputs, owner, thread)
            result = await _call_genoffice(request, root, authorization)
        except _ArtifactError as exc:
            return CallToolResult(isError=True, content=[TextContent(type="text", text=str(exc))])
        except (OSError, ValueError, BadZipFile, httpx.HTTPError, httpx.InvalidURL, ExceptionGroup) as exc:
            logger.warning("GenOffice %s failed (%s)", request.name, type(exc).__name__)
            return CallToolResult(isError=True, content=[TextContent(type="text", text="GenOffice 文件处理失败，请重试或联系管理员。")])

        if isinstance(result, CallToolResult):
            return result
        return Command(
            update={
                "artifacts": [result],
                "messages": [ToolMessage(f"已保存可下载的版本 {result}。后续只修改指定内容时，使用此会话文件作为 GenOffice 的输入。", tool_call_id=tool_call_id)],
            },
        )

    return intercept
