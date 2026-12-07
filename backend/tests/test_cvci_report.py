"""Exercise the actual slide, PDF and font engines shipped with the CVCI assistant."""

from contextlib import closing
from io import BytesIO

import pypdfium2 as pdfium
import pytest
from docx import Document
from openpyxl import load_workbook
from pptx import Presentation

from deerflow.tools.builtins.cvci_report import ReportPage, render_report


def test_eight_editable_slides_and_searchable_chinese_pdf():
    pages = [ReportPage(title=f"核查结果 {i}", paragraphs=["运载情况"], table=[["字段", "结果"], ["证号", f"样本{i}"]]) for i in range(1, 9)]
    deck = Presentation(BytesIO(render_report(pages, "pptx")))
    assert len(deck.slides) == 8
    for i, slide in enumerate(deck.slides, 1):
        assert slide.shapes[0].text == f"核查结果 {i}"
        assert slide.shapes[-1].table.cell(1, 1).text == f"样本{i}"
    with pdfium.PdfDocument(render_report(pages, "pdf")) as doc:
        assert len(doc) == 8
        for i, page in enumerate(doc, 1):
            with closing(page), closing(page.get_textpage()) as text:
                assert f"样本{i}" in text.get_text_bounded()
                with closing(page.render(scale=0.5)) as bitmap:
                    assert bitmap.to_pil().convert("L").getextrema()[0] < 50


def test_overfull_page_fails_without_publishing_truncated_report():
    with pytest.raises(ValueError, match="第 1 页"):
        render_report([ReportPage(title="检验", paragraphs=["重复" * 600] * 3)], "pdf")


def test_native_word_preserves_headings_paragraphs_and_editable_table():
    pages = [ReportPage(title="核验证照", paragraphs=["证号：样本-1108"], table=[["证号"], ["样本-1108"]]), ReportPage(title="附录", paragraphs=["第二章节"])]
    doc = Document(BytesIO(render_report(pages, "docx")))
    assert [p.text for p in doc.paragraphs if p.style.name == "Heading 1"] == ["核验证照", "附录"]
    assert "证号：样本-1108" in [p.text for p in doc.paragraphs]
    assert doc.tables[0].cell(1, 0).text == "样本-1108"


def test_native_excel_preserves_first_cell_as_text_and_unique_sheet_names():
    pages = [
        ReportPage(title="核验/车辆", paragraphs=["验收号-683"]),
        ReportPage(title="核验:车辆", table=[["证照", "原文"], ["样本", "=1+2"]], paragraphs=["备注"]),
    ]
    with closing(load_workbook(BytesIO(render_report(pages, "xlsx")), read_only=True)) as doc:
        assert doc.sheetnames == ["核验 车辆", "核验 车辆 (2)"]
        assert doc.active["A1"].value == "验收号-683"
        assert doc.worksheets[1]["B2"].value == "=1+2"
        assert doc.worksheets[1]["B2"].data_type == "s"
        assert doc.worksheets[1]["A3"].value == "备注"


def test_excel_explicit_cells_match_model_contract_without_added_headings():
    from langchain_core.utils.function_calling import convert_to_openai_tool

    from deerflow.tools.builtins.cvci_report import cvci_export_report

    spec = convert_to_openai_tool(cvci_export_report)["function"]
    assert "A1" in spec["description"] and "paragraphs=[]" in spec["description"]
    sheet_spec = spec["parameters"]["properties"]["pages"]["items"]
    assert "table[0][0] 写入 A1" in sheet_spec["description"]
    pages = [ReportPage(title="单元格", table=[["指定值"]]), ReportPage(title="矩阵", table=[["左上", "右上"], ["左下", "右下"]])]
    with closing(load_workbook(BytesIO(render_report(pages, "xlsx")), read_only=True)) as book:
        assert list(book["单元格"].values) == [("指定值",)]
        assert book["矩阵"]["A1"].value == "左上" and book["矩阵"]["B2"].value == "右下"
