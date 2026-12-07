"""Generate editable presentations and paginated reports in an owned CVCI chat."""

import re
from io import BytesIO
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal
from uuid import uuid4

from langchain.tools import InjectedToolCallId, tool
from langchain_core.messages import ToolMessage
from langgraph.types import Command
from pydantic import BaseModel, Field, model_validator

from deerflow.config.paths import get_paths
from deerflow.runtime.user_context import DEFAULT_USER_ID, resolve_runtime_user_id
from deerflow.tools.builtins.present_file_tool import OUTPUTS_VIRTUAL_PREFIX, _get_thread_id
from deerflow.tools.types import Runtime

_FONT_FILE = Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc")
_FONT = "CvciWenQuanYi"
_FONT_LOCK = Lock()
_Text = Annotated[str, Field(min_length=1, max_length=2400)]
_ReportKind = Literal["pdf", "pptx", "docx", "xlsx"]


class ReportPage(BaseModel):
    """报告的一页、一个章节或一个工作表。普通字段清单可以使用表头。

    Excel 的 title 仅作工作表名。table 是从 A1 起按行排列的实际单元格，
    table[0][0] 写入 A1，table[1][1] 写入 B2。指定地址时不要自行插入标题、表头或说明。
    """

    title: Annotated[str, Field(min_length=1, max_length=72)]
    paragraphs: list[_Text] = Field(default_factory=list, max_length=14)
    table: list[list[_Text]] = Field(default_factory=list, max_length=14, description="各行按实际列顺序填写。Excel 的第一行直接写入工作表第 1 行，第一格为 A1。")

    @model_validator(mode="after")
    def validate_page(self):
        if not self.paragraphs and not self.table:
            raise ValueError("每页至少需要一段正文或一个表格")
        if self.table and (not 1 <= len(self.table[0]) <= 6 or any(len(row) != len(self.table[0]) for row in self.table)):
            raise ValueError("表格须为 1 至 6 列，每行列数相同")
        return self


def _font():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    with _FONT_LOCK:
        if _FONT not in pdfmetrics.getRegisteredFontNames():
            if not _FONT_FILE.is_file():
                raise OSError("报告中文字库缺失")
            from reportlab.pdfbase.ttfonts import TTFError

            try:
                font = TTFont(_FONT, str(_FONT_FILE), subfontIndex=0)
            except TTFError as error:
                raise OSError("报告中文字库无效") from error
            pdfmetrics.registerFont(font)
    return pdfmetrics.getFont(_FONT)


def _lines(text: str, size: int, width: float) -> list[str]:
    font = _font()
    result = []
    for line in text.splitlines() or [""]:
        start = 0
        length = 0.0
        for i, character in enumerate(line):
            advance = font.stringWidth(character, size)
            if i > start and length + advance > width:
                result.append(line[start:i])
                start, length = i, 0.0
            length += advance
        result.append(line[start:])
    return result


def _word_report(pages: list[ReportPage]) -> bytes:
    from docx import Document

    report = Document()
    for index, page in enumerate(pages):
        if index:
            report.add_page_break()
        report.add_heading(page.title, level=1)
        for paragraph in page.paragraphs:
            report.add_paragraph(paragraph)
        if page.table:
            table = report.add_table(rows=0, cols=len(page.table[0]))
            table.style = "Table Grid"
            for row in page.table:
                for cell, value in zip(table.add_row().cells, row, strict=True):
                    cell.text = value
    output = BytesIO()
    report.save(output)
    parsed = Document(output)
    if [p.text for p in parsed.paragraphs if p.style.name == "Heading 1"] != [p.title for p in pages]:
        raise ValueError("Word 章节校验失败")
    return output.getvalue()


def _excel_report(pages: list[ReportPage]) -> bytes:
    from openpyxl import Workbook, load_workbook

    book = Workbook()
    book.remove(book.active)
    for index, page in enumerate(pages, 1):
        name = re.sub(r"[\\/*?:\[\]]", " ", page.title).strip(" '")[:31] or f"第{index}页"
        unique = name
        counter = 1
        while unique.casefold() in {sheet.casefold() for sheet in book.sheetnames}:
            counter += 1
            suffix = f" ({counter})"
            unique = name[: 31 - len(suffix)] + suffix
        sheet = book.create_sheet(unique)
        for row_number, row in enumerate([*page.table, *([p] for p in page.paragraphs)], 1):
            for column, text in enumerate(row, 1):
                cell = sheet.cell(row_number, column, text)
                cell.data_type = "s"
    output = BytesIO()
    book.save(output)
    parsed = load_workbook(output, read_only=True)
    try:
        if parsed.sheetnames != book.sheetnames:
            raise ValueError("Excel 工作表校验失败")
    finally:
        parsed.close()
    return output.getvalue()


def render_report(pages: list[ReportPage], kind: _ReportKind) -> bytes:
    """Generate editable Office documents or a paginated PDF and parse the finished bytes."""
    if kind == "docx":
        return _word_report(pages)
    if kind == "xlsx":
        return _excel_report(pages)
    from pptx import Presentation
    from pptx.util import Pt
    from reportlab.pdfgen.canvas import Canvas

    buffer = BytesIO()
    width, height, margin = 960, 540, 42
    body_width = width - 2 * margin
    deck = Presentation() if kind == "pptx" else None
    pdf = Canvas(buffer, pagesize=(width, height)) if kind == "pdf" else None
    if deck is not None:
        deck.slide_width, deck.slide_height = Pt(width), Pt(height)

    for index, page in enumerate(pages, 1):
        slide = deck.slides.add_slide(deck.slide_layouts[6]) if deck is not None else None

        def put_text(lines, x, y, size, box_width, cell=None):
            if pdf is not None:
                pdf.setFont(_FONT, size)
                for offset, line in enumerate(lines):
                    pdf.drawString(x, height - y - size - offset * (size + 5), line)
            else:
                frame = cell.text_frame if cell is not None else slide.shapes.add_textbox(Pt(x), Pt(y), Pt(box_width), Pt((size + 5) * len(lines) + 4)).text_frame
                frame.margin_left = frame.margin_right = Pt(0)
                frame.margin_top = frame.margin_bottom = Pt(0)
                frame.word_wrap = False
                for offset, line in enumerate(lines):
                    paragraph = frame.add_paragraph() if offset else frame.paragraphs[0]
                    paragraph.text = line
                    paragraph.font.name = "WenQuanYi Zen Hei"
                    paragraph.font.size = Pt(size)
                    paragraph.line_spacing = Pt(size + 5)
                    paragraph.space_after = Pt(0)

        y = 28
        for value, size in [(page.title, 25), *((p, 15) for p in page.paragraphs)]:
            lines = _lines(value, size, body_width)
            put_text(lines, margin, y, size, body_width)
            y += len(lines) * (size + 5) + 10
        if page.table:
            columns = len(page.table[0])
            col_width = body_width / columns
            table = slide.shapes.add_table(len(page.table), columns, Pt(margin), Pt(y), Pt(body_width), Pt(24 * len(page.table))).table if slide is not None else None
            for r, row in enumerate(page.table):
                cells = [_lines(value, 13, col_width - 14) for value in row]
                row_height = max(len(cell) for cell in cells) * 18 + 12
                if table is not None:
                    table.rows[r].height = Pt(row_height)
                for c, lines in enumerate(cells):
                    left = margin + c * col_width
                    if pdf is not None:
                        pdf.setStrokeColorRGB(0.65, 0.7, 0.75)
                        pdf.rect(left, height - y - row_height, col_width, row_height)
                    cell = table.cell(r, c) if table is not None else None
                    if cell is not None:
                        cell.margin_top, cell.margin_left = Pt(4), Pt(7)
                    put_text(lines, left + 7, y + 4, 13, col_width - 14, cell)
                y += row_height
        if y > height - 25:
            raise ValueError(f"第 {index} 页内容超出页面，请拆分后重试")
        if pdf is not None:
            pdf.showPage()
    if pdf is not None:
        from pdfminer.pdfpage import PDFPage

        pdf.save()
        data = buffer.getvalue()
        if sum(1 for _ in PDFPage.get_pages(BytesIO(data))) != len(pages):
            raise ValueError("PDF 页数校验失败")
    else:
        deck.save(buffer)
        data = buffer.getvalue()
        if len(Presentation(BytesIO(data)).slides) != len(pages):
            raise ValueError("PPTX 页数校验失败")
    return data


@tool("cvci_export_report")
def cvci_export_report(runtime: Runtime, kind: _ReportKind, pages: Annotated[list[ReportPage], Field(min_length=1, max_length=60)], tool_call_id: Annotated[str, InjectedToolCallId]) -> Command:
    """在当前对话生成原生 Word、Excel、PowerPoint 或 PDF 下载卡。每种所需格式分别调用一次。

    每页提供标题与正文或表格。Word 每页一个章节。Excel 每页一个工作表，title 仅为表名，
    table 从 A1 开始，paragraphs 追加到表格下方。用户指定 Excel 地址时，按该地址填写实际行列，
    不要额外添加标题行、表头、说明或正文。例如用户要求 A1 写入“样例”，应传 table=[["样例"]]、paragraphs=[]。
    """
    thread = _get_thread_id(runtime)
    owner = resolve_runtime_user_id(runtime)
    if not thread or not owner or owner == DEFAULT_USER_ID:
        return Command(update={"messages": [ToolMessage("当前会话身份不可用，请重新登录。", tool_call_id=tool_call_id, status="error")]})
    try:
        data = render_report(pages, kind)
        paths = get_paths()
        name = f"CVCI报告-{uuid4().hex[:12]}.{kind}"
        virtual = f"{OUTPUTS_VIRTUAL_PREFIX}/{name}"
        output = paths.resolve_virtual_path(thread, virtual, user_id=owner)
        root = paths.sandbox_outputs_dir(thread, user_id=owner)
        if root.resolve() != paths.base_dir.resolve() / root.relative_to(paths.base_dir) or output.parent != root.resolve():
            raise ValueError("输出目录不可用")
        root.mkdir(parents=True, exist_ok=True)
        with output.open("xb") as file:
            file.write(data)
        return Command(update={"artifacts": [virtual], "messages": [ToolMessage(f"已生成并校验 {kind.upper()} 文件。", name="cvci_export_report", additional_kwargs={"cvci_report_file": virtual}, tool_call_id=tool_call_id)]})
    except ValueError as error:
        message = str(error) if str(error).startswith("第 ") else "文件校验失败"
    except (OSError, ImportError):
        message = "导出依赖、字体或输出目录不可用"
    return Command(update={"messages": [ToolMessage(f"导出失败：{message}。修正后可重试。", tool_call_id=tool_call_id, status="error")]})
