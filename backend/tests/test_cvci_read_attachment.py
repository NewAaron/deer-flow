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
