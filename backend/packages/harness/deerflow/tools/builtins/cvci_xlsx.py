"""Bounded, read-only projection of visible spreadsheet cells for chat attachments."""

import io
import struct
from contextlib import closing
from xml.parsers import expat
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.cell import coordinate_to_tuple
from openpyxl.utils.exceptions import InvalidFileException

_MAX_ENTRIES = 256
_MAX_UNPACKED = 12 * 1024 * 1024
_MAX_CELLS = 30000
_MAX_ROWS = 5000
_MAX_COLS = 64
_PAGE_ROWS = 24
_PAGE_CHARS = 12000
_CELL_CHARS = 160
_LIMIT = "工作簿超出当前读取范围，请按工作表或行列拆分后重新上传。"


class _WorkbookError(ValueError):
    pass


def _layouts(data):
    """Check sizes before inflation; read hidden row/column metadata unavailable in openpyxl read-only mode."""
    layouts = {}
    # Bound the central directory before ZipFile constructs an object per entry.
    # ZIP64/multidisk workbooks are outside these small attachment limits.
    end = data.rfind(b"PK\x05\x06", max(0, len(data) - 65557))
    if end < 0 or end + 22 > len(data):
        raise _WorkbookError("工作簿格式无效或文件损坏。")
    disk, directory_disk, on_disk, entries, directory_bytes, offset, comment = struct.unpack_from("<4H2LH", data, end + 4)
    if disk or directory_disk or on_disk != entries or entries > _MAX_ENTRIES or directory_bytes > 128 * 1024 or offset + directory_bytes != end or end + 22 + comment != len(data):
        raise _WorkbookError(_LIMIT)
    count = 0
    with ZipFile(io.BytesIO(data)) as archive:
        members = archive.infolist()
        if len(members) > _MAX_ENTRIES or sum(i.file_size for i in members) > _MAX_UNPACKED:
            raise _WorkbookError(_LIMIT)
        names = set()
        for item in members:
            name = item.filename
            lower = name.lower()
            if name in names or item.flag_bits & 1 or lower.startswith("xl/externallinks/") or lower.endswith("vbaproject.bin"):
                raise _WorkbookError("不支持加密、宏、外部链接或结构不明确的工作簿。")
            names.add(name)
            if not lower.endswith((".xml", ".rels")):
                continue
            rows, cols = set(), set()
            visible_rows, visible_cols = set(), set()
            rows_hidden_by_default = cols_hidden_by_default = False
            last_row = last_col = 0
            sheet = lower.startswith("xl/worksheets/") and lower.endswith(".xml")

            def element(tag, attrs):
                nonlocal count, last_col, last_row, rows_hidden_by_default, cols_hidden_by_default
                tag = tag.rsplit("}", 1)[-1]
                if tag == "Relationship" and attrs.get("TargetMode", "").casefold() == "external":
                    raise _WorkbookError("不支持包含外部链接的工作簿。")
                if not sheet:
                    return
                hidden = attrs.get("hidden", "").lower() in ("1", "true")
                if tag == "sheetFormatPr":
                    rows_hidden_by_default = attrs.get("zeroHeight", "").lower() in ("1", "true") or attrs.get("defaultRowHeight") in ("0", "0.0")
                    cols_hidden_by_default = attrs.get("defaultColWidth") in ("0", "0.0")
                elif tag == "row":
                    n = int(attrs["r"])
                    if not 1 <= n <= _MAX_ROWS:
                        raise _WorkbookError(_LIMIT)
                    if hidden or attrs.get("ht") in ("0", "0.0"):
                        rows.add(n)
                    elif attrs.get("hidden", "").lower() in ("0", "false") or ("ht" in attrs and float(attrs["ht"]) > 0):
                        visible_rows.add(n)
                elif tag == "col":
                    a, b = int(attrs["min"]), int(attrs["max"])
                    target = cols if hidden or attrs.get("width") in ("0", "0.0") else visible_cols
                    target.update(range(max(1, a), min(_MAX_COLS, b) + 1))
                elif tag == "c":
                    r, c = coordinate_to_tuple(attrs["r"])
                    count += 1
                    if count > _MAX_CELLS or not 1 <= r <= _MAX_ROWS or not 1 <= c <= _MAX_COLS:
                        raise _WorkbookError(_LIMIT)
                    last_row, last_col = max(r, last_row), max(c, last_col)

            def no_doctype(*_):
                raise _WorkbookError("不支持带有自定义 XML 声明的工作簿。")

            parser = expat.ParserCreate(namespace_separator="}")
            parser.StartElementHandler = element
            parser.StartDoctypeDeclHandler = no_doctype
            with archive.open(item) as xml:
                parser.ParseFile(xml)
            if sheet:
                if rows_hidden_by_default:
                    rows.update(set(range(1, last_row + 1)) - visible_rows)
                if cols_hidden_by_default:
                    cols.update(set(range(1, last_col + 1)) - visible_cols)
                layouts[name] = (rows, cols, last_row, last_col)
        if len(layouts) > 32 or sum(r * c for _, _, r, c in layouts.values()) > 240000:
            raise _WorkbookError(_LIMIT)
    return layouts


def _pages(book, layouts):
    for sheet in book.worksheets:
        if sheet.sheet_state != "visible":
            continue
        # ReadOnlyWorksheet in our pinned openpyxl uses the relationship-resolved ZIP path.
        rows, cols, height, width = layouts[sheet._worksheet_path]
        if not height or not width:
            continue
        cells_shown = [c for c in range(1, width + 1) if c not in cols]
        batch = []
        chars = 0
        for n, row in enumerate(sheet.iter_rows(min_row=1, max_row=height, max_col=width), start=1):
            if n in rows:
                continue
            values = []
            for c in cells_shown:
                cell = row[c - 1]
                v = cell.value
                if v is None or cell.data_type in ("f", "e") or (cell.number_format or "").strip() == ";;;":
                    values.append("")
                else:
                    text = str(v).replace("|", "｜").replace("\r", " ").replace("\n", " ")
                    values.append(text if len(text) <= _CELL_CHARS else text[:_CELL_CHARS] + "…")
            if not any(values):
                continue
            line = "| " + str(n) + " | " + " | ".join(values) + " |"
            if batch and (len(batch) >= _PAGE_ROWS or chars + len(line) > _PAGE_CHARS):
                yield sheet.title, batch, cells_shown
                batch, chars = [], 0
            batch.append((n, line))
            chars += len(line) + 1
        if batch:
            yield sheet.title, batch, cells_shown


def read_xlsx(data, filename, start_page):
    """Each virtual page contains rows from exactly one visible worksheet."""
    if start_page < 1:
        raise ValueError("工作簿页码从 1 开始。")
    try:
        layouts = _layouts(data)
        result = None
        total = 0
        with closing(load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)) as book:
            for total, (title, batch, columns) in enumerate(_pages(book, layouts), start=1):
                if total == start_page:
                    result = {"page": total, "sheet": title, "source": "spreadsheet", "row_start": batch[0][0], "row_end": batch[-1][0], "columns": columns, "text": "\n".join(line for _, line in batch)}
        if not total:
            raise _WorkbookError("工作簿中没有可读取的可见单元格。")
        if result is None:
            raise _WorkbookError("工作簿页码超出范围。")
        payload = {"status": "ok", "filename": filename, "total_pages": total, "pages": [result]}
        if start_page < total:
            payload["next_page"] = start_page + 1
        return payload
    except _WorkbookError as error:
        raise ValueError(str(error)) from None
    except (BadZipFile, InvalidFileException, expat.ExpatError, OSError, KeyError, ValueError, IndexError, TypeError, OverflowError, RuntimeError, AttributeError) as error:
        raise ValueError("工作簿格式无效或文件损坏。") from error
