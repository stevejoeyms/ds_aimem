"""Synthetic, in-memory workbooks only."""
from contextlib import closing
from datetime import date
from hashlib import sha256
from io import BytesIO
import sqlite3
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

from aimem import document_once, document_xlsx
from aimem.db import init_db
from aimem.ledger import MemoryStore

try:
    from openpyxl import Workbook
except ImportError:
    Workbook = None

try:
    from xlsxwriter import Workbook as SharedStringWorkbook
except ImportError:
    SharedStringWorkbook = None


def workbook_bytes(workbook):
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def replace_part(data, name, replace):
    output = BytesIO()
    with ZipFile(BytesIO(data)) as before, ZipFile(output, 'w', ZIP_DEFLATED) as after:
        for part in before.namelist():
            content = before.read(part)
            after.writestr(part, replace(content) if part == name else content)
    return output.getvalue()


@unittest.skipIf(Workbook is None, 'requires aimem[documents]')
class DocumentXlsxTests(unittest.TestCase):
    def test_window_keeps_coordinates_and_skips_other_visible_sheets(self):
        book = Workbook()
        book.active['B2'] = 'wrong sheet'
        hidden = book.create_sheet('Hidden')
        hidden.sheet_state = 'hidden'
        sheet = book.create_sheet('Visible')
        sheet['B2'] = 'selected'
        sheet['C3'] = 'outside'
        data = workbook_bytes(book)
        result = document_once.parse_document('range.xlsx', data, xlsx_window=(2, 2, 2, 2, 2))
        self.assertEqual(result.units, (document_once.Unit('sheet:Visible!B2', 'selected'),))
        with self.assertRaises(ValueError):
            document_once.parse_document('range.xlsx', data, xlsx_window=(1, 1, 1, 1000, 1000))

    def test_visible_values_are_cited_at_actual_sparse_coordinates(self):
        book = Workbook()
        sheet = book.active
        sheet.title = '交付 Plans'
        sheet['A1'] = '标题'
        sheet['B2'] = 0
        sheet['D2'] = False
        sheet['B3'] = date(2026, 1, 2)
        sheet['C5'] = '   '
        sheet['XFD1048576'] = 'far corner'
        book.create_sheet('Totals')['A1'] = 'second sheet'
        book.create_sheet('Hidden').sheet_state = 'hidden'
        book['Hidden']['A1'] = 'private'
        book.create_sheet('Very Hidden').sheet_state = 'veryHidden'
        book['Very Hidden']['A1'] = 'also private'
        book.create_chartsheet('Charts')
        data = replace_part(workbook_bytes(book), 'xl/worksheets/sheet1.xml',
                            lambda xml: xml.replace(b'A1:XFD1048576', b'A1'))
        doc = document_once.parse_document('synthetic.XLSX', data)
        self.assertEqual(doc.content_id, sha256(data).hexdigest())
        self.assertEqual([(u.locator, u.text) for u in doc.units], [
            ('sheet:交付 Plans!A1', '标题'), ('sheet:交付 Plans!B2', '0'),
            ('sheet:交付 Plans!D2', 'False'), ('sheet:交付 Plans!B3', '2026-01-02 00:00:00'),
            ('sheet:交付 Plans!XFD1048576', 'far corner'), ('sheet:Totals!A1', 'second sheet'),
        ])

    def test_formula_cache_used_without_exposing_formula_text(self):
        book = Workbook()
        book.active['A1'] = '=1+2'
        book.active['A2'] = '=4+5'

        def add_cache(xml):
            ns = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
            root = ET.fromstring(xml)
            root.find(".//s:c[@r='A1']/s:v", ns).text = '42'
            return ET.tostring(root, encoding='utf-8')

        data = replace_part(workbook_bytes(book), 'xl/worksheets/sheet1.xml', add_cache)
        doc = document_once.parse_document('synthetic.xlsx', data)
        self.assertEqual(doc.units, (document_once.Unit('sheet:Sheet!A1', '42'),))

    @unittest.skipIf(SharedStringWorkbook is None, 'requires bundled xlsxwriter for fixture')
    def test_shared_strings(self):
        output = BytesIO()
        with SharedStringWorkbook(output) as book:
            sheet = book.add_worksheet('Shared')
            sheet.write_string('B3', 'shared string')
            sheet.write_string('D4', 'shared string')
        doc = document_once.parse_document('synthetic.xlsx', output.getvalue())
        self.assertEqual([(u.locator, u.text) for u in doc.units], [
            ('sheet:Shared!B3', 'shared string'), ('sheet:Shared!D4', 'shared string'),
        ])

    def test_exact_quote_validation_and_revocation_with_escaped_locator(self):
        book = Workbook()
        book.active.title = 'Totals! #%'
        book.active['C7'] = 'Exact phrase, e.g. here'
        book.active['C8'] = 'Different phrase'
        doc = document_once.parse_document('synthetic.xlsx', workbook_bytes(book))
        locator = 'sheet:Totals%21 %23%25!C7'
        point = dict(locator=locator, quote='Exact phrase', summary='First summary')

        def check(point):
            return document_once.validate_points(doc, dict(content_id=doc.content_id, points=[point]))

        with self.assertRaisesRegex(ValueError, 'exact quote'):
            check(dict(point, locator='sheet:Totals%21 %23%25!C8'))
        with closing(sqlite3.connect(':memory:')) as conn:
            conn.row_factory = sqlite3.Row
            init_db(conn)
            store = MemoryStore(conn)
            memory_id, = document_once.store_points(store, doc, check(point), 'Synthetic')
            self.assertEqual(conn.execute('SELECT locator FROM evidence').fetchone()[0],
                             f'synthetic.xlsx#{locator}')
            self.assertTrue(store.retract(memory_id))
            self.assertEqual(document_once.store_points(store, doc,
                             check(dict(point, summary='A new summary')), 'Synthetic'), [])

    def test_document_limits_fail_instead_of_truncating(self):
        book = Workbook()
        book.active.append(['first', 'second'])
        data = workbook_bytes(book)
        for name, limit, message in [('MAX_BYTES', 10, '12 MiB'), ('MAX_UNITS', 1, 'analysis limit'),
                                     ('MAX_CHARS', 10, 'analysis limit')]:
            with self.subTest(limit=name), patch.object(document_once, name, limit):
                with self.assertRaisesRegex(ValueError, message):
                    document_once.parse_document('synthetic.xlsx', data)
        for name, limit, message in [('MAX_EXPANDED_BYTES', 16, 'Expanded XLSX'),
                                     ('MAX_MEMBERS', 1, 'archive-member'),
                                     ('MAX_SHEETS', 0, 'sheet limit'),
                                     ('MAX_XML_ELEMENTS', 1, 'XML complexity'),
                                     ('MAX_XML_DEPTH', 1, 'XML complexity')]:
            with self.subTest(limit=name), patch.object(document_xlsx, name, limit):
                with self.assertRaisesRegex(ValueError, message):
                    document_once.parse_document('synthetic.xlsx', data)

    def test_empty_corrupt_and_non_xlsx_workbooks_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'visible XLSX'):
            document_once.parse_document('synthetic.xlsx', workbook_bytes(Workbook()))
        with self.assertRaisesRegex(ValueError, 'Invalid or unsupported XLSX'):
            document_once.parse_document('synthetic.xlsx', b'not a ZIP archive')
        book = Workbook()
        book.template = True
        with self.assertRaisesRegex(ValueError, 'template or macro-enabled'):
            document_once.parse_document('synthetic.xlsx', workbook_bytes(book))

    def test_dtd_is_rejected_even_in_a_utf16_worksheet(self):
        book = Workbook()
        book.active['A1'] = 'safe synthetic value'
        data = replace_part(workbook_bytes(book), 'xl/worksheets/sheet1.xml', lambda xml: (
            '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE worksheet>' + xml.decode('utf-8')
        ).encode('utf-16'))
        with self.assertRaisesRegex(ValueError, 'must not contain a DTD'):
            document_once.parse_document('synthetic.xlsx', data)
