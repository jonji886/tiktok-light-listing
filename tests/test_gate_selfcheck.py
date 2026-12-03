#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gate_selfcheck 回归测试（2026-12-03 P0-1）。

自检的价值 = 「当年那三个 bug 今天再犯时它必须红」。三条注入测试逐一复现事故形态，
断言 FAIL 可被抓到；再加环境真值测试确保当前仓库绿。
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "config"))

import gate_selfcheck as GS  # noqa: E402
import category_map as CM    # noqa: E402
import weight_by_category as WT  # noqa: E402


class TestBugACallSurface(unittest.TestCase):
    def test_detects_deleted_function(self):
        """复现 20261203 事故①：重构删掉 check_available，调用方还在。"""
        orig = getattr(CM, "check_available", None)
        self.assertIsNotNone(orig, "前置：函数现在必须存在")
        try:
            del CM.check_available
            ok, msg, details = GS.check_call_surface()
            self.assertFalse(ok, "删函数后断言 A 必须 FAIL")
            self.assertTrue(any("check_available" in d for d in details))
        finally:
            CM.check_available = orig
        ok, _, _ = GS.check_call_surface()
        self.assertTrue(ok, "恢复后必须回绿")


class TestBugBVolume(unittest.TestCase):
    def test_detects_unmarked_oversize(self):
        """复现事故②：模板体积超限且无注记。"""
        WT.CATEGORY.append((["测试超限行"], 300, "30x30x10", "无注记"))
        try:
            ok, msg, details = GS.check_weight_templates()
            self.assertFalse(ok)
            self.assertTrue(any("测试超限行" in d for d in details))
        finally:
            WT.CATEGORY.pop()
        ok, _, _ = GS.check_weight_templates()
        self.assertTrue(ok)

    def test_marked_oversize_is_known_not_fail(self):
        """超限但带 ⚠️ = 结构性事实，允许（沥水篮型）。"""
        WT.CATEGORY.append((["测试注记行"], 300, "30x30x10", "⚠️ 结构性超抛重，人工核实"))
        try:
            ok, _, details = GS.check_weight_templates()
            self.assertTrue(ok, details)
        finally:
            WT.CATEGORY.pop()


class TestBugCTranslatable(unittest.TestCase):
    def test_low_rate_detected(self):
        """复现事故③：词表大面积缺词 → 可译率跌破阈值。"""
        import ms_terms as MST
        orig = MST.TERM_CSV
        tmp = os.path.join(ROOT, "tests", "fixtures", "_empty_terms_%d.csv" % os.getpid())
        os.makedirs(os.path.dirname(tmp), exist_ok=True)
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("kind,src,tgt,notes\n")  # 空词表
            MST.TERM_CSV = tmp
            ok, msg, details = GS.check_translatable_rate(min_rate=0.85)
            if ok is not None:  # 有样本才判
                self.assertFalse(ok, "空词表必须跌破阈值：%s" % msg)
                self.assertTrue(details)
        finally:
            MST.TERM_CSV = orig
            if os.path.exists(tmp):
                os.remove(tmp)


class TestRealRepo(unittest.TestCase):
    def test_current_repo_all_pass(self):
        checks, failed = GS.run_all()
        self.assertFalse(failed, [c for c in checks if c["status"] == "FAIL"])


if __name__ == "__main__":
    unittest.main()
