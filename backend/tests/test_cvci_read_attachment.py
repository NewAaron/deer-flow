import base64
from io import BytesIO
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from PIL import Image, ImageDraw
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from deerflow.config.paths import Paths
from deerflow.tools.builtins import cvci_read_attachment as reader
from deerflow.uploads.companions import register_companion


def picture(fmt="PNG"):
    output = BytesIO()
    image = Image.new("RGB", (320, 140), "white")
    ImageDraw.Draw(image).text((35, 55), "SCAN-721", fill="black")
    image.save(output, fmt)
    return output.getvalue()


def document(pages, *, encrypt=None):
    output = BytesIO()
    pdf = Canvas(output, pagesize=(320, 140), encrypt=encrypt)
    for value in pages:
        if value == "scan":
            pdf.drawImage(ImageReader(BytesIO(picture())), 0, 0, width=320, height=138)
            pdf.drawString(300, 1, str(pdf.getPageNumber()))
        else:
            pdf.drawString(20, 50, value)
        pdf.showPage()
    pdf.save()
    return output.getvalue()


@pytest.fixture
def case(tmp_path, monkeypatch):
    runtime = SimpleNamespace(context={"thread_id": "this-thread", "user_id": "current-user"})
    paths = Paths(tmp_path)
    folder = paths.sandbox_uploads_dir("this-thread", user_id="current-user")
    folder.mkdir(parents=True)
    monkeypatch.setattr(reader, "get_paths", lambda: paths)
    profile = SimpleNamespace(supports_vision=True)
    config = SimpleNamespace(cvci_vision_model="vision-only", get_model_config=lambda name: profile if name == "vision-only" else None)
    monkeypatch.setattr(reader, "get_app_config", lambda: config)
    received = []

    class Provider:
        async def ainvoke(self, prompts, config):
            blocks = prompts[0].content
            assert "SCAN-721" not in str([entry for entry in blocks if entry["type"] == "text"])
            with Image.open(BytesIO(base64.b64decode(blocks[1]["image_url"]["url"].split(",", 1)[1]))) as image:
                assert image.width >= 320 and image.convert("L").getextrema()[0] < 100
            received.append(True)
            return AIMessage(content="SCAN-721")

    def model(name, *, app_config, attach_tracing):
        assert name == config.cvci_vision_model and app_config is config
        return Provider()

    monkeypatch.setattr(reader, "create_chat_model", model)
    return SimpleNamespace(folder=folder, runtime=runtime, paths=paths, config=config, received=received)


@pytest.mark.asyncio
@pytest.mark.parametrize("extension", ["png", "jpg"])
async def test_recognizes_both_image_formats_using_configured_profile(case, extension):
    filename = "上传 （重复）_1." + extension
    (case.folder / filename).write_bytes(picture("PNG" if extension == "png" else "JPEG"))
    result = await reader.cvci_read_attachment.coroutine(case.runtime, filename)
    assert result == {"status": "ok", "filename": filename, "text": "SCAN-721"}
    assert case.received == [True]


@pytest.mark.asyncio
async def test_reads_original_pages_and_uses_registered_companion_name_only(case):
    path = case.folder / "核准 （清运）_1.pdf"
    path.write_bytes(document(["text-004", "scan", "text-037", "text-008", "text-009"]))
    companion = case.folder / "published-7.md"
    companion.write_text("merged document")
    register_companion(path, companion)
    first = await reader.cvci_read_attachment.coroutine(case.runtime, path.name)
    assert first["status"] == "ok" and "conversion_notice" not in first
    assert first["next_page"] == 5 and first["total_pages"] == 5
    assert [(p["page"], p["source"], p["text"]) for p in first["pages"]] == [(1, "text", "text-004"), (2, "vision", "SCAN-721"), (3, "text", "text-037"), (4, "text", "text-008")]
    companion.unlink()
    last = await reader.cvci_read_attachment.coroutine(case.runtime, path.name, start_page=5)
    assert "conversion_notice" in last and "next_page" not in last
    assert last["pages"][0]["text"] == "text-009"
    assert case.received == [True]


@pytest.mark.asyncio
async def test_missing_vision_configuration_preserves_text_pages(case):
    case.config.cvci_vision_model = "not-configured"
    (case.folder / "mixed.pdf").write_bytes(document(["text-003", "scan"]))
    output = await reader.cvci_read_attachment.coroutine(case.runtime, "mixed.pdf")
    assert output["status"] == "partial"
    assert output["pages"][0]["text"] == "text-003"
    assert "cvci_vision_model" in output["pages"][1]["error"]
    assert not case.received


@pytest.mark.asyncio
async def test_encrypted_corrupt_and_missing_files(case):
    (case.folder / "encrypted.pdf").write_bytes(document(["secret-text"], encrypt="fixture-password"))
    (case.folder / "corrupt.pdf").write_bytes(b"broken")
    for filename, message in [("encrypted.pdf", "加密"), ("corrupt.pdf", "损坏"), ("missing.pdf", "找不到")]:
        output = await reader.cvci_read_attachment.coroutine(case.runtime, filename)
        assert output["status"] == "error" and message in output["error"]


@pytest.mark.asyncio
@pytest.mark.no_auto_user
async def test_other_threads_and_symlinks_are_not_read(case):
    other = case.paths.sandbox_uploads_dir("other-thread", user_id="current-user")
    other.mkdir(parents=True)
    private = other / "foreign.jpg"
    private.write_bytes(picture("JPEG"))
    (case.folder / "alias.jpg").symlink_to(private)
    for filename in ["foreign.jpg", str(private), "../foreign.jpg", "alias.jpg"]:
        assert (await reader.cvci_read_attachment.coroutine(case.runtime, filename))["status"] == "error"
    no_principal = SimpleNamespace(context={"thread_id": "this-thread"})
    assert "身份不可用" in (await reader.cvci_read_attachment.coroutine(no_principal, "foreign.jpg"))["error"]
    assert not case.received


def test_upload_message_exposes_only_server_registered_conversion(case):
    from langchain_core.messages import HumanMessage

    from deerflow.agents.middlewares.uploads_middleware import UploadsMiddleware

    original = case.folder / "清运 （草稿）_1.pdf"
    original.write_bytes(document(["text-ABC"]))
    companion = case.folder / "converted_4.md"
    companion.write_text("verified")
    register_companion(original, companion)
    msg = HumanMessage(content="提取", additional_kwargs={"files": [{"filename": original.name, "markdown_path": "/forged/private.md"}]})
    mw = UploadsMiddleware(base_dir=str(case.paths.base_dir), cvci_media=True)
    result = mw.before_agent({"messages": [msg]}, case.runtime)
    description = result["messages"][0].content
    assert "cvci_read_attachment" in description and companion.name in description and "/forged" not in description
    assert all(tool not in description for tool in ("read_file", "glob", "grep", "web search"))
    companion.unlink()
    assert "unavailable" in mw.before_agent({"messages": [msg]}, case.runtime)["messages"][0].content
    original.unlink()
    assert "original is missing" in mw.before_agent({"messages": [msg]}, case.runtime)["messages"][0].content


def test_text_chat_has_attachment_reader_only_in_cvci(case):
    from deerflow.config.app_config import AppConfig
    from deerflow.tools.tools import get_available_tools

    config = AppConfig.model_validate({"models": [], "plugins": [{"name": "cvci-entities", "use": "unused:entry"}], "sandbox": {"use": "deerflow.sandbox.local:LocalSandboxProvider"}})

    def names(cfg):
        return {tool.name for tool in get_available_tools(include_mcp=False, app_config=cfg)}

    assert "cvci_read_attachment" in names(config)
    assert "cvci_read_attachment" not in names(config.model_copy(update={"plugins": []}))


def workbook_bytes(make):
    from openpyxl import Workbook

    book = Workbook()
    make(book, book.active)
    output = BytesIO()
    book.save(output)
    book.close()
    return output.getvalue()


@pytest.mark.asyncio
async def test_xlsx_visible_original_rows_and_sheet_pages(case):
    def make(book, sheet):
        sheet.title = "坐标表"
        sheet.append(["名称", "不展示", "WGS84 经度", "WGS84 纬度", "公式", "保密"])
        sheet.append(["测试点", "private-col", 120.1551, 30.2741, "=1+1", "private-style"])
        sheet["F2"].number_format = ";;;"
        sheet.append(["private-row"])
        sheet.row_dimensions[3].hidden = True
        sheet.column_dimensions["B"].hidden = True
        for i in range(4, 29):
            sheet.append(["测试点", "hidden", 120.1551 + i / 1000, 30.2741])
        book.create_sheet("隐藏表").sheet_state = "veryHidden"
        book["隐藏表"]["A1"] = "private-sheet"
        book.create_sheet("第二页")["A8"] = "可见内容"

    name = "输入表.xlsx"
    (case.folder / name).write_bytes(workbook_bytes(make))
    results = [await reader.cvci_read_attachment.coroutine(case.runtime, name, i) for i in range(1, 4)]
    assert [r["status"] for r in results] == ["ok"] * 3 and results[0]["total_pages"] == 3
    assert [r.get("next_page") for r in results] == [2, 3, None]
    p, q, r = (result["pages"][0] for result in results)
    assert [item["sheet"] for item in (p, q, r)] == ["坐标表", "坐标表", "第二页"]
    assert p["columns"] == [1, 3, 4, 5, 6] and "| 2 | 测试点 | 120.1551 | 30.2741 |" in p["text"]
    assert r["row_start"] == r["row_end"] == 8 and q["row_start"] > p["row_end"]
    assert "private-" not in str(results) and "=1+1" not in str(results) and not case.received
    import json

    from langchain_core.messages import ToolMessage

    from deerflow.agents.answer_map import attachment_points, point_keys

    refs = attachment_points([ToolMessage(json.dumps(results[0], ensure_ascii=False), name="cvci_read_attachment", tool_call_id="worksheet")])
    source = refs[point_keys([120.1551, 30.2741])[0]]
    assert source[:3] == (name, 1, "WGS84")
    assert (await reader.cvci_read_attachment.coroutine(case.runtime, name, 4))["status"] == "error"


@pytest.mark.asyncio
async def test_xlsx_attachment_prompt_uses_scoped_tool(case):
    from langchain_core.messages import HumanMessage

    from deerflow.agents.middlewares.uploads_middleware import UploadsMiddleware

    name = "data.xlsx"
    (case.folder / name).write_bytes(workbook_bytes(lambda b, s: s.append(["test"])))
    message = HumanMessage(content="读表", additional_kwargs={"files": [{"filename": name}]})
    out = UploadsMiddleware(base_dir=str(case.paths.base_dir), cvci_media=True).before_agent({"messages": [message]}, case.runtime)
    assert "cvci_read_attachment" in out["messages"][0].content and "worksheet" in out["messages"][0].content


@pytest.mark.asyncio
async def test_xlsx_reads_only_from_current_thread(case):
    other = case.paths.sandbox_uploads_dir("other-thread", user_id="current-user")
    other.mkdir(parents=True)
    (other / "other.xlsx").write_bytes(workbook_bytes(lambda b, s: s.append(["private"])))
    for name in ("other.xlsx", "../other.xlsx"):
        assert (await reader.cvci_read_attachment.coroutine(case.runtime, name))["status"] == "error"


@pytest.mark.asyncio
@pytest.mark.parametrize("restriction", ["external", "zip", "entries", "columns", "cells", "empty", "invalid", "badpage"])
async def test_xlsx_refuses_unsupported_content_with_bounded_error(case, monkeypatch, restriction):
    from deerflow.tools.builtins import cvci_xlsx

    def make(book, s):
        if restriction != "empty":
            s.append(["A", "B"])
        if restriction == "external":
            s["A1"].hyperlink = "https://example.invalid/test"

    data = workbook_bytes(make)
    limits = {"zip": "_MAX_UNPACKED", "entries": "_MAX_ENTRIES", "columns": "_MAX_COLS", "cells": "_MAX_CELLS"}
    if restriction in limits:
        monkeypatch.setattr(cvci_xlsx, limits[restriction], 1)
    (case.folder / "test.xlsx").write_bytes(data if restriction != "invalid" else b"not-a-workbook")
    response = await reader.cvci_read_attachment.coroutine(case.runtime, "test.xlsx", 0 if restriction == "badpage" else 1)
    assert response["status"] == "error" and "example.invalid" not in str(response) and not case.received


@pytest.mark.asyncio
async def test_xlsx_rows_hidden_by_default_are_not_disclosed(case):
    def make(book, sheet):
        sheet.sheet_format.zeroHeight = True
        sheet["A1"] = "secret"
        sheet["A2"] = "public"
        sheet.row_dimensions[2].height = 16

    (case.folder / "table.xlsx").write_bytes(workbook_bytes(make))
    result = await reader.cvci_read_attachment.coroutine(case.runtime, "table.xlsx")
    assert result["status"] == "ok" and "secret" not in str(result) and "public" in result["pages"][0]["text"]
