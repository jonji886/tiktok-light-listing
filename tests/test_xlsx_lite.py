#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""xlsx_lite 离线回归（零依赖 xlsx 读取 + 罗盘窗口解析）。

用临时构造的 xlsx 测，不依赖 openpyxl、不碰真实导出文件。
覆盖：inlineStr / sharedStrings / 空单元格保留列位 / 多行 /
      workbook→rels 定位 / 缺 workbook 时退回 sheet1 / 两种窗口写法 / 日期格式。
"""
import os
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import xlsx_lite as xl  # noqa: E402

SHEET_HEAD = ('<?xml version="1.0" encoding="UTF-8"?>'
              '<worksheet xmlns="http://schemas.openxmlformats.org/'
              'spreadsheetml/2006/main">')


def _esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def build_xlsx(path, rows, shared=False, with_workbook=True):
    """按 rows（list[list[str]]）造一个最小 xlsx。空串 = 跳过该单元格。"""
    body = []
    strings = []
    for r_i, row in enumerate(rows, 1):
        cells = []
        for c_i, val in enumerate(row):
            if val is None or val == "":
                continue
            ref = chr(65 + c_i) + str(r_i)
            if shared:
                strings.append(val)
                cells.append('<c r="%s" t="s"><v>%d</v></c>' % (ref, len(strings) - 1))
            elif isinstance(val, (int, float)):
                cells.append('<c r="%s"><v>%s</v></c>' % (ref, val))
            else:
                cells.append('<c r="%s" t="inlineStr"><is><t>%s</t></is></c>'
                             % (ref, _esc(val)))
        body.append('<row r="%d">%s</row>' % (r_i, "".join(cells)))
    sheet = SHEET_HEAD + "<sheetData>" + "".join(body) + "</sheetData></worksheet>"

    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", sheet)
        if shared:
            si = "".join("<si><t>%s</t></si>" % _esc(s) for s in strings)
            z.writestr("xl/sharedStrings.xml",
                       '<?xml version="1.0" encoding="UTF-8"?>'
                       '<sst xmlns="http://schemas.openxmlformats.org/'
                       'spreadsheetml/2006/main">%s</sst>' % si)
        if with_workbook:
            z.writestr("xl/workbook.xml",
                       '<?xml version="1.0" encoding="UTF-8"?>'
                       '<workbook xmlns="http://schemas.openxmlformats.org/'
                       'spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/'
                       'officeDocument/2006/relationships"><sheets>'
                       '<sheet name="Sheet1" sheetId="1" r:id="rId1"/>'
                       '</sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels",
                       '<?xml version="1.0" encoding="UTF-8"?>'
                       '<Relationships xmlns="http://schemas.openxmlformats.org/'
                       'package/2006/relationships"><Relationship Id="rId1" '
                       'Type="worksheet" Target="worksheets/sheet1.xml"/>'
                       '</Relationships>')


class TestReadRows(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def _path(self):
        return os.path.join(self.tmp, "t.xlsx")

    def test_inline_strings_and_numbers(self):
        rows = [["商品 ID", "商品曝光次数"], ["1738635000000000001", 96]]
        build_xlsx(self._path(), rows)
        got = xl.read_rows(self._path())
        self.assertEqual(got[0], ["商品 ID", "商品曝光次数"])
        self.assertEqual(got[1], ["1738635000000000001", "96"])

    def test_shared_strings(self):
        rows = [["商品名", "商品 ID"], ["围裙", "1738"]]
        build_xlsx(self._path(), rows, shared=True)
        got = xl.read_rows(self._path())
        self.assertEqual(got[0], ["商品名", "商品 ID"])
        self.assertEqual(got[1], ["围裙", "1738"])

    def test_empty_cell_keeps_column_position(self):
        rows = [["a", "", "c"], ["x", "", "z"]]
        build_xlsx(self._path(), rows)
        got = xl.read_rows(self._path())
        self.assertEqual(got[0], ["a", "", "c"])

    def test_falls_back_to_sheet1_without_workbook(self):
        rows = [["只有表"], ["数据"]]
        build_xlsx(self._path(), rows, with_workbook=False)
        self.assertEqual(xl.read_rows(self._path())[1], ["数据"])

    def test_missing_file_raises(self):
        with self.assertRaises((OSError, zipfile.BadZipFile)):
            xl.read_rows(os.path.join(self.tmp, "nope.xlsx"))


class TestColIndex(unittest.TestCase):
    def test_letters(self):
        self.assertEqual(xl.col_index("A1"), 0)
        self.assertEqual(xl.col_index("Z9"), 25)
        self.assertEqual(xl.col_index("AB12"), 27)
        self.assertIsNone(xl.col_index(""))


class TestWindow(unittest.TestCase):
    def test_single_cell_tilde(self):
        rows = [["数据分析日期: 25/11/2026~01/12/2026"], []]
        self.assertEqual(xl.parse_window(rows), ("2026-11-25", "2026-12-01"))

    def test_two_cells_dash(self):
        rows = [["内容类型:", "", "全部"],
                ["数据分析日期:", "19/11/2026-25/11/2026", ""]]
        self.assertEqual(xl.parse_window(rows), ("2026-11-19", "2026-11-25"))

    def test_iso_range(self):
        rows = [["数据分析日期 2026-11-25 ~ 2026-12-01"]]
        self.assertEqual(xl.parse_window(rows), ("2026-11-25", "2026-12-01"))

    def test_no_window_returns_none(self):
        rows = [["商品名", "商品 ID"], ["x", "1"]]
        self.assertEqual(xl.parse_window(rows), (None, None))

    def test_window_not_mistaken_from_product_rows(self):
        rows = [["数据分析日期: 25/11/2026~01/12/2026"]] + [["x%d" % i] for i in range(10)]
        self.assertEqual(xl.parse_window(rows), ("2026-11-25", "2026-12-01"))


if __name__ == "__main__":
    unittest.main()
