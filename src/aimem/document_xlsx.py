"""Read bounded, cached worksheet values from local XLSX bytes."""
from __future__ import annotations

from contextlib import closing
from io import BytesIO
import re
from struct import error as StructError
from xml.parsers import expat
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED
from zlib import error as ZlibError

MAX_EXPANDED_BYTES = 32 * 1024 * 1024
MAX_MEMBERS = 1024
MAX_XML_ELEMENTS = 250_000
MAX_XML_DEPTH = 64
MAX_SHEETS = 64


class _WorkbookError(ValueError):
    """A safe, user-facing failure that does not include workbook contents."""


class _CheckedArchive:
    """Check XML complexity and forbid DTDs before openpyxl sees any part.

    The reader below only requests XML. Do not assume that XML part names end
    in .xml; the package can name its workbook and worksheets differently.
    """

    def __init__(self, archive):
        self.archive = archive
        self.checked = set()
        self.elements = 0
        members = archive.infolist()
        if len(members) > MAX_MEMBERS:
            raise _WorkbookError(f"XLSX exceeds the {MAX_MEMBERS} archive-member limit")
        if sum(member.file_size for member in members) > MAX_EXPANDED_BYTES:
            raise _WorkbookError("Expanded XLSX exceeds 32 MiB")
        if any(member.flag_bits & 1 for member in members):
            raise _WorkbookError("Encrypted XLSX workbooks are not supported")
        if any(member.compress_type not in (ZIP_STORED, ZIP_DEFLATED) for member in members):
            raise _WorkbookError("Unsupported XLSX archive compression")
        if len(set(archive.namelist())) != len(members):
            raise _WorkbookError("Invalid XLSX workbook: duplicate archive members")

    def namelist(self):
        return self.archive.namelist()

    def open(self, name):
        if name not in self.checked:
            parser = expat.ParserCreate()
            depth = 0

            def start_element(_name, _attrs):
                nonlocal depth
                depth += 1
                self.elements += 1
                if depth > MAX_XML_DEPTH or self.elements > MAX_XML_ELEMENTS:
                    raise _WorkbookError("XLSX exceeds the XML complexity limit; select a smaller excerpt")

            def end_element(_name):
                nonlocal depth
                depth -= 1

            def forbid_doctype(*_args):
                raise _WorkbookError("XLSX XML must not contain a DTD")

            parser.StartElementHandler = start_element
            parser.EndElementHandler = end_element
            parser.StartDoctypeDeclHandler = forbid_doctype
            with self.archive.open(name) as source:
                while chunk := source.read(64 * 1024):
                    parser.Parse(chunk, False)
                parser.Parse(b"", True)
            self.checked.add(name)
        return self.archive.open(name)

    def read(self, name):
        with self.open(name) as source:
            return source.read()


def _sheet_locator(title: str) -> str:
    # Escape the sheet/cell separator, storage fragment separator, and literal
    # percent before adding the coordinate. Keep ordinary names human-readable.
    return "sheet:" + re.sub(r"[!#%\x00-\x1f\x7f]", lambda m: f"%{ord(m[0]):02X}", title)


def read_xlsx(data: bytes, *, max_units: int, max_chars: int,
              window: tuple[int, int, int, int, int] | None = None) -> list[tuple[str, str]]:
    """Return visible worksheet cell values, not formula code or external links.

    Values use openpyxl's decoded Python representation, not Excel's display
    format. Formula values come from the existing cache and may be stale;
    formulas without cached values supply no evidence. A window selects a
    one-based visible sheet ordinal plus inclusive min row/column, max row/column.
    It keeps the archive and XML limits in force.
    """
    if window is not None:
        sheet_index, r1, c1, r2, c2 = window
        if not (1 <= sheet_index <= MAX_SHEETS and 1 <= r1 <= r2 <= 1_048_576
                and 1 <= c1 <= c2 <= 16_384 and (r2-r1+1)*(c2-c1+1) <= max_units):
            raise ValueError('Select a bounded XLSX window')
    try:
        from openpyxl.reader.excel import ExcelReader
        from openpyxl.styles.stylesheet import apply_stylesheet
        from openpyxl.utils.cell import get_column_letter
        from openpyxl.worksheet._reader import WorkSheetParser
        from openpyxl.xml.constants import XLSX, XLSM, XLTM, XLTX
    except ImportError as exc:
        raise ValueError("XLSX support needs aimem[documents]") from exc

    values = []
    chars = 0
    locators = set()
    try:
        reader = ExcelReader(BytesIO(data), read_only=True, data_only=True, keep_links=False, keep_vba=False)
        with closing(reader.archive) as archive:
            reader.archive = _CheckedArchive(archive)
            reader.read_manifest()
            if (not reader.package.find(XLSX)
                    or any(reader.package.find(kind) for kind in (XLSM, XLTM, XLTX))):
                raise _WorkbookError("Select an XLSX workbook, not a template or macro-enabled workbook")
            reader.read_workbook()
            if len(reader.parser.sheets) > MAX_SHEETS:
                raise _WorkbookError(f"XLSX exceeds the {MAX_SHEETS}-sheet limit")
            reader.read_strings()
            apply_stylesheet(reader.archive, reader.wb)
            seen_sheets = set()
            seen_parts = set()
            visible_ordinal = 0
            for sheet, rel in reader.parser.find_sheets():
                if sheet.state != "visible" or not rel.Type.endswith("/worksheet"):
                    continue
                visible_ordinal += 1
                if window is not None and visible_ordinal != sheet_index:
                    continue
                if rel.TargetMode == "External" or not sheet.name or len(sheet.name) > 31:
                    raise _WorkbookError("Invalid XLSX worksheet")
                prefix = _sheet_locator(sheet.name)
                if prefix.casefold() in seen_sheets:
                    raise _WorkbookError("Invalid XLSX workbook: duplicate worksheet name")
                if rel.target in seen_parts:
                    raise _WorkbookError("Invalid XLSX workbook: duplicate worksheet part")
                seen_sheets.add(prefix.casefold())
                seen_parts.add(rel.target)
                # openpyxl's public iter_rows() pads sparse grids and trusts
                # dimension metadata. Read physical cells instead to avoid a
                # huge synthetic rectangle and preserve distant coordinates.
                with reader.archive.open(rel.target) as source:
                    parser = WorkSheetParser(source, reader.shared_strings, data_only=True,
                                             epoch=reader.wb.epoch, date_formats=reader.wb._date_formats,
                                             timedelta_formats=reader.wb._timedelta_formats)
                    for _, row in parser.parse():
                        for cell in row:
                            row_number, column = cell["row"], cell["column"]
                            if not (1 <= row_number <= 1_048_576 and 1 <= column <= 16_384):
                                raise _WorkbookError("Invalid XLSX cell coordinate")
                            if window is not None and not (r1 <= row_number <= r2 and c1 <= column <= c2):
                                continue
                            if cell["value"] is None:
                                continue
                            # Bound raw characters too: a large shared string can be
                            # referenced many times, including whitespace-only values.
                            raw = str(cell["value"])
                            chars += len(raw)
                            if chars > max_chars:
                                raise _WorkbookError("Document exceeds the analysis limit; select a smaller excerpt")
                            text = raw.strip()
                            if not text:
                                continue
                            locator = f"{prefix}!{get_column_letter(column)}{row_number}"
                            if locator in locators:
                                raise _WorkbookError("Invalid XLSX worksheet: duplicate cell coordinate")
                            if len(values) >= max_units:
                                raise _WorkbookError("Document exceeds the analysis limit; select a smaller excerpt")
                            locators.add(locator)
                            values.append((locator, text))
    except _WorkbookError:
        raise
    except (BadZipFile, expat.ExpatError, StructError, ZlibError, OSError, SyntaxError, ValueError,
            KeyError, IndexError, TypeError, OverflowError, AttributeError, RuntimeError) as exc:
        raise ValueError("Invalid or unsupported XLSX workbook") from exc
    return values
