# -*- coding: utf-8 -*-
"""白名单修复工具的单元测试（全部纯本地，词表用仓库真实表）。

重点合同：
  - 每个操作**原子性**：拒绝时输入 v2 一个字节都不变
  - 词表无唯一映射 / 无可信证据 → 拒绝（不猜、不机翻、不砍尾）
  - D7 教训：加后缀必须预留截断位（40 字符同前缀的两个值仍可去重成功）
  - i18n BOM 静默失效的回归钉死（2026-11-30 审计发现）
"""
import copy
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
os.environ.setdefault("TT_TRACE_DIR", os.path.join(tempfile.gettempdir(), "tll_test_trace"))

import i18n  # noqa: E402
import recovery_tools as rt  # noqa: E402
import recovery_diagnose as rd  # noqa: E402


def sku_attrs(pairs, seller="S1", qty=100):
    return {"seller_sku": seller, "inventory": [{"quantity": qty}],
            "sales_attributes": [{"name": n, "value_name": v} for n, v in pairs]}


CTX = {"site": "MY"}


class TestI18nBomRegression(unittest.TestCase):
    """审计发现：ms.csv 带 BOM 时旧 _load 整表静默失效。修复后必须可查。"""

    def test_ms_table_loads(self):
        rows = i18n.rows("MY", "spec")
        self.assertGreater(len(rows), 0, "ms.csv 译名表必须可读（BOM 已处理）")

    def test_exact_hit(self):
        hit = rt.strict_translate("MY", "大号壁挂盒1个装")
        self.assertEqual(hit, "Kotak dinding besar (1 unit)")

    def test_unknown_no_guess(self):
        self.assertIsNone(rt.strict_translate("MY", "会发光的兔子夜灯"))


class TestStrictTranslate(unittest.TestCase):
    def test_composition_my(self):
        self.assertEqual(rt.strict_translate("MY", "粉色"), "Pink")

    def test_ascii_passthrough_and_limit(self):
        self.assertEqual(rt.strict_translate("MY", "Merah"), "Merah")
        self.assertIsNone(rt.strict_translate("MY", "M" * 41))


class TestTranslateOp(unittest.TestCase):
    def test_all_mapped_applies(self):
        v2 = {"skus": [sku_attrs([("颜色", "粉色")])], "product_attributes": []}
        r = rt.op_translate_attr_cjk(v2, CTX)
        self.assertTrue(r["ok"])
        at = v2["skus"][0]["sales_attributes"][0]
        self.assertEqual(at["value_name"], "Pink")
        self.assertEqual(at["name"], "Warna")   # 维度名同步映射
        self.assertIn("skus[0].sales_attributes[0].value_name",
                      {c["path"] for c in r["changed"]})

    def test_partial_dict_rejects_atomically(self):
        v2 = {"skus": [sku_attrs([("颜色", "粉色"), ("材质", "会发光的兔子夜灯")])],
              "product_attributes": []}
        before = copy.deepcopy(v2)
        r = rt.op_translate_attr_cjk(v2, CTX)
        self.assertFalse(r["ok"])
        self.assertIn("转人工", r["reason"])
        self.assertEqual(v2, before, "拒绝时不得留下半写状态")


class TestShortenOp(unittest.TestCase):
    def test_dict_short_value_applies(self):
        from unittest import mock
        long_cjk = "大号壁挂盒1个装加送挂钩免打孔安装多功能厨房收纳整理神器加长版" * 2
        v2 = {"skus": [sku_attrs([("Saiz", long_cjk)])], "product_attributes": []}
        with mock.patch("recovery_tools.i18n.get",
                        return_value="Kotak dinding besar (1 unit)"):
            r = rt.op_shorten_overlong_value(v2, CTX)
        self.assertTrue(r["ok"])
        self.assertEqual(v2["skus"][0]["sales_attributes"][0]["value_name"],
                         "Kotak dinding besar (1 unit)")

    def test_no_overlong_noop(self):
        v2 = {"skus": [sku_attrs([("Saiz", "M")])], "product_attributes": []}
        r = rt.op_shorten_overlong_value(v2, CTX)
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "无超长值")

    def test_long_cjk_rejected_no_mutation(self):
        long_cjk = "超大容量多功能厨房置物架收纳盒白色加厚塑料款送挂钩免打孔安装神器" * 2
        v2 = {"skus": [sku_attrs([("Saiz", long_cjk)])], "product_attributes": []}
        before = copy.deepcopy(v2)
        r = rt.op_shorten_overlong_value(v2, CTX)
        self.assertFalse(r["ok"])
        self.assertEqual(v2, before)


class TestDedupeOps(unittest.TestCase):
    def test_first_kept_later_suffixed(self):
        v2 = {"skus": [sku_attrs([("Saiz", "M")], seller="A"),
                       sku_attrs([("Saiz", "M")], seller="B")],
              "product_attributes": []}
        r = rt.op_dedupe_attr_values(v2, CTX)
        self.assertTrue(r["ok"])
        vals = [s["sales_attributes"][0]["value_name"] for s in v2["skus"]]
        self.assertEqual(vals[0], "M")
        self.assertNotEqual(vals[1], "M")
        self.assertTrue(vals[1].startswith("M"))

    def test_d7_truncation_prefix_case(self):
        """两个值同为 40 字符前缀（截断撞车场景）：后缀必须给后缀留位后仍唯一。"""
        base = "K" * 40
        v2 = {"skus": [sku_attrs([("Saiz", base)], seller="A"),
                       sku_attrs([("Saiz", base)], seller="B")],
              "product_attributes": []}
        r = rt.op_dedupe_attr_values(v2, CTX)
        self.assertTrue(r["ok"])
        a, b = [s["sales_attributes"][0]["value_name"] for s in v2["skus"]]
        self.assertEqual(len(b), 40)
        self.assertNotEqual(a, b)
        self.assertTrue(b.endswith(" A"), "后缀不能被截掉（D7）")

    def test_seller_sku_dedupe(self):
        v2 = {"skus": [sku_attrs([("Saiz", "M")], seller="X1"),
                       sku_attrs([("Saiz", "L")], seller="X1")],
              "product_attributes": []}
        r = rt.op_dedupe_seller_sku(v2, CTX)
        self.assertTrue(r["ok"])
        self.assertEqual(v2["skus"][0]["seller_sku"], "X1")
        self.assertEqual(v2["skus"][1]["seller_sku"], "X1-2")


class TestStockWeightDimsOps(unittest.TestCase):
    def test_cap_stock(self):
        v2 = {"skus": [sku_attrs([("Saiz", "M")], qty=9981384)]}
        r = rt.op_cap_stock(v2, {"policy": {}})
        self.assertTrue(r["ok"])
        self.assertEqual(v2["skus"][0]["inventory"][0]["quantity"], 1000)

    def test_weight_requires_trusted_source(self):
        v2 = {"skus": [], "package_weight": {"unit": "KILOGRAM", "value": "0"}}
        r = rt.op_fill_weight_from_evidence(v2, {"evidence": {
            "weight": {"value": 120, "unit": "g", "source": "ai_estimate"}}})
        self.assertFalse(r["ok"])
        self.assertIn("白名单", r["reason"])

    def test_weight_requires_unit(self):
        v2 = {"skus": [], "package_weight": {"unit": "KILOGRAM", "value": "0"}}
        r = rt.op_fill_weight_from_evidence(v2, {"evidence": {
            "weight": {"value": 120, "source": "detail_param_table"}}})
        self.assertFalse(r["ok"])
        self.assertIn("unit", r["reason"])

    def test_weight_ok(self):
        v2 = {"skus": [], "package_weight": {"unit": "KILOGRAM", "value": "0"}}
        r = rt.op_fill_weight_from_evidence(v2, {"evidence": {
            "weight": {"value": 120, "unit": "g", "source": "detail_param_table"}}})
        self.assertTrue(r["ok"])
        self.assertAlmostEqual(float(v2["package_weight"]["value"]), 0.12)

    def test_weight_does_not_override_existing(self):
        v2 = {"skus": [], "package_weight": {"unit": "KILOGRAM", "value": "0.4"}}
        r = rt.op_fill_weight_from_evidence(v2, {"evidence": {
            "weight": {"value": 120, "unit": "g", "source": "detail_param_table"}}})
        self.assertFalse(r["ok"])
        self.assertIn("已有重量", r["reason"])

    def test_dims_out_of_range_rejected(self):
        v2 = {"skus": [], "package_dimensions": None}
        r = rt.op_fill_dims_from_evidence(v2, {"evidence": {
            "dims": {"value": {"length": 25, "width": 20, "height": 999},
                     "source": "detail_param_table"}}})
        self.assertFalse(r["ok"])


class TestRecheck(unittest.TestCase):
    def test_clean_passes(self):
        v2 = {"skus": [sku_attrs([("Saiz", "M")], seller="A", qty=100),
                       sku_attrs([("Saiz", "L")], seller="B", qty=100)],
              "description": "x" * 600,
              "package_weight": {"unit": "KILOGRAM", "value": "0.12"},
              "package_dimensions": {"length": 20, "width": 15, "height": 3}}
        self.assertEqual(rt.recheck(v2), [])

    def test_violations_detected(self):
        v2 = {"skus": [sku_attrs([("颜色", "红")], seller="A", qty=9999999)],
              "description": "",
              "package_weight": {"unit": "KILOGRAM", "value": "0"}}
        codes = {x["code"] for x in rt.recheck(v2)}
        self.assertTrue({"CJK_RESIDUE", "STOCK_OVER", "WEIGHT_MISSING",
                         "DIMS_MISSING", "DESC_EMPTY"} <= codes)


class TestApplyOps(unittest.TestCase):
    def test_unknown_op_rejected(self):
        v2 = {"skus": []}
        cur, results = rt.apply_ops(v2, ["drop_table_delete_all"], {})
        self.assertFalse(results[0]["ok"])
        self.assertIn("白名单", results[0]["reason"])

    def test_input_untouched(self):
        v2 = {"skus": [sku_attrs([("Saiz", "M")], qty=9999999)]}
        snap = copy.deepcopy(v2)
        cur, _r = rt.apply_ops(v2, ["cap_stock"], {"policy": {}})
        self.assertEqual(v2, snap)
        self.assertEqual(cur["skus"][0]["inventory"][0]["quantity"], 1000)


if __name__ == "__main__":
    unittest.main()
