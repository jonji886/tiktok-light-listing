#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""xlsx_lite —— 零依赖 xlsx 读取（只取第一张表的值矩阵）。

为什么需要它（2026-12-01 实测）：`backflow_import.py` 原来只走 openpyxl，
而本机 Python 环境**没有安装 openpyxl**（`ModuleNotFoundError`），
意味着「xlsx → 回流」这条路在真实环境下根本跑不起来，能跑的只有 csv。
罗盘导出的默认格式就是 xlsx，所以这不是可选项。

能力边界（刻意保守，不做通用 xlsx 库）：
  - 只读第一张 sheet 的值；公式取缓存值（<v>），不重算；
  - 单元格按列字母定位，空单元格保留位置（不塌陷列）；
  - 数字按原始字符串返回（交给 parse_number 统一清洗），不做类型推断；
  - 不处理合并单元格、图表、批注。

测试口径：tests/test_xlsx_lite.py 用临时构造的 xlsx 覆盖
sharedStrings / inlineStr / 跳过空列 / 多行 / 表头定位。
"""
import re
import zipfile
import xml.etree.ElementTree as ET

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"

_COL_RE = re.compile(r"([A-Z]+)(\d+)")


def col_index(ref):
    """'A1' → 0；'AB12' → 27。非法返回 None。"""
    m = _COL_RE.match(str(ref or "").strip().upper())
    if not m:
        return None
    idx = 0
    for ch in m.group(1):
        idx = idx * 26 + (ord(ch) - 64)
    return idx - 1


def _text_of(node):
    """把 <si>/<is> 下所有 <t> 拼起来（富文本 run 也在内）。"""
    return "".join(t.text or "" for t in node.iter(NS + "t"))


def _first_sheet_path(zf):
    """按 workbook.xml 的 sheet 顺序取第一张表的实际路径；失败退回硬编码。"""
    try:
        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        sheet = wb.find(NS + "sheets/" + NS + "sheet")
        rid = sheet.get(REL_NS + "id") if sheet is not None else None
        if rid:
            rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rels.findall(PKG_REL + "Relationship"):
                if rel.get("Id") == rid:
                    target = rel.get("Target") or ""
                    target = target.lstrip("/")
                    if not target.startswith("xl/"):
                        target = "xl/" + target
                    if target in zf.namelist():
                        return target
    except (KeyError, ET.ParseError, AttributeError):
        pass
    for name in ("xl/worksheets/sheet1.xml",):
        if name in zf.namelist():
            return name
    raise ValueError("xlsx 里找不到工作表（xl/worksheets/sheet1.xml）")


def read_rows(path):
    """读第一张表 → list[list[str]]，空单元格为 ''，行按出现顺序，列按字母对齐。"""
    with zipfile.ZipFile(path) as zf:
        shared = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            shared = [_text_of(si) for si in root.findall(NS + "si")]

        root = ET.fromstring(zf.read(_first_sheet_path(zf)))
        rows = []
        for row in root.iter(NS + "row"):
            cells = {}
            for c in row.findall(NS + "c"):
                idx = col_index(c.get("r"))
                if idx is None:
                    continue
                ctype = (c.get("t") or "").strip()
                if ctype == "inlineStr":
                    val = _text_of(c.find(NS + "is")) if c.find(NS + "is") is not None else ""
                else:
                    v = c.find(NS + "v")
                    raw = "" if v is None else (v.text or "")
                    if ctype == "s":
                        try:
                            val = shared[int(raw)]
                        except (ValueError, IndexError):
                            val = ""
                    else:
                        val = raw
                cells[idx] = val.strip()
            if not cells:
                rows.append([])
                continue
            width = max(cells) + 1
            rows.append([cells.get(i, "") for i in range(width)])
        return rows


# ── 罗盘导出文件头：数据分析日期 ──────────────────────────────────────────
_DATE_PATTERNS = [
    (re.compile(r"(\d{4})-(\d{2})-(\d{2})"), ("y", "m", "d")),
    (re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})"), ("d", "m", "y")),
    (re.compile(r"(\d{1,2})/(\d{1,2})/(\d{2})(?!\d)"), ("d", "m", "y2")),
]


def _to_iso(groups, order):
    parts = dict(zip(order, groups))
    d, m, y = parts.get("d"), parts.get("m"), parts.get("y")
    if y is None and parts.get("y2") is not None:
        y = "20" + parts["y2"]
        d, m = parts.get("d"), parts.get("m")
    if not (d and m and y):
        return None
    return "%04d-%02d-%02d" % (int(y), int(m), int(d))


def extract_dates(text):
    """从任意字符串里按出现顺序抽日期 → list['YYYY-MM-DD']（去重保序）。"""
    found = []
    for pattern, order in _DATE_PATTERNS:
        for m in pattern.finditer(text or ""):
            iso = _to_iso(m.groups(), order)
            if iso and iso not in found:
                found.append((m.start(), iso))
    found.sort()
    out = []
    for _, iso in found:
        if iso not in out:
            out.append(iso)
    return out


def parse_window(rows):
    """从表头区提取数据窗口 → (start, end) 或 (None, None)。

    已见的两种真实形态（2026-11-25 / 2026-12-01 实测）：
      ① 单格：A1 = '数据分析日期: 25/11/2026~01/12/2026'
      ② 双格：A2 = '数据分析日期:'，B2 = '19/11/2026-25/11/2026'
    只扫前 6 行（表头区），避免把商品行里的日期误当窗口。
    """
    for row in (rows or [])[:6]:
        joined = " ".join(str(c or "") for c in row)
        if "日期" not in joined and "Date" not in joined and "date" not in joined:
            continue
        dates = extract_dates(joined)
        if len(dates) >= 2:
            return dates[0], dates[1]
        if len(dates) == 1:
            return dates[0], dates[0]
    return None, None
