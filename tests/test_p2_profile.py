#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P2 画像离线测试：分位数、缺值不填 0、闸门触发率与判定、空输入不炸。

覆盖的三个坑（12-02 实测踩到/防住）：
  1. 缺值不能当 0 算进分位——否则「没采到价」会被算成「价格 0，极度便宜」；
  2. 同一个品的同一条原因码重复出现只记一次，否则一个多原因弃品会把触发率刷高；
  3. 触发率 100% 的闸门（ATTRS_LT5 的历史形态）必须被判「过严/素材问题」，不能显示正常。
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import profile_source as PS  # noqa: E402


class TestQuantile(unittest.TestCase):
    def test_quantile_edges(self):
        xs = [1, 2, 3, 4, 5]
        self.assertEqual(PS.quantile(xs, 0.0), 1)
        self.assertEqual(PS.quantile(xs, 1.0), 5)
        self.assertEqual(PS.quantile(xs, 0.5), 3)
        self.assertIsNone(PS.quantile([], 0.5))


class TestCorpusProfile(unittest.TestCase):
    def test_missing_not_zero(self):
        """3 条里只有 2 条有价：n=2、缺值 1，分位只按 2 条算。"""
        items = [dict(info={"src_min": 5}, clean_total=None),
                 dict(info={"src_min": 10}, clean_total=None),
                 dict(info={}, clean_total=None)]
        p = PS.corpus_profile(items)
        self.assertEqual(p["src_min"]["n"], 2)
        self.assertEqual(p["src_min"]["missing"], 1)
        self.assertEqual(p["src_min"]["min"], 5)
        self.assertEqual(p["src_min"]["max"], 10)

    def test_empty_field(self):
        p = PS.corpus_profile([dict(info={}, clean_total=None)])
        self.assertEqual(p["src_min"]["n"], 0)
        self.assertNotIn("p50", p["src_min"])


class TestGateHealth(unittest.TestCase):
    def _rep(self, total, ok, dropped):
        return ("x.json", dict(total=total, ok=[dict(offer_id=i) for i in ok], dropped=dropped))

    def test_rate_and_dedupe(self):
        """同一品同一码出现两次，只记一次。"""
        reps = [self._rep(4, ["1"],
                          [dict(offer_id="2", reasons=["C⑦ 预杀", "C⑦ 预杀"]),
                           dict(offer_id="3", reasons=["C⑦ 预杀"]),
                           dict(offer_id="4", reasons=["B⑤ 价低"])])]
        gh = PS.gate_health(reps)
        by = {r["code"]: r for r in gh["codes"]}
        self.assertEqual(by["C⑦"]["n"], 2)
        self.assertAlmostEqual(by["C⑦"]["rate"], 0.5, places=4)
        self.assertEqual(gh["candidates"], 4)
        self.assertEqual(gh["passed"], 1)

    def test_over_strict_verdict(self):
        """100% 触发率必须判「过严」，不能显示正常区间。"""
        reps = [self._rep(2, [], [dict(offer_id="1", reasons=["C⑦ 预杀"]),
                                  dict(offer_id="2", reasons=["C⑦ 预杀"])])]
        gh = PS.gate_health(reps)
        self.assertIn("过严", gh["codes"][0]["verdict"])

    def test_empty_reports(self):
        gh = PS.gate_health([])
        self.assertEqual(gh["candidates"], 0)
        self.assertEqual(gh["codes"], [])

    def test_real_reports_smoke(self):
        """现网 109 份报告 smoke：候选数与过闸率应可算且有分母。"""
        d = os.path.join(ROOT, "erp_data", "_run", "precheck")
        if not os.path.isdir(d):
            self.skipTest("无 precheck 报告")
        reps = PS.load_reports(os.path.join(d, "*.json"))
        if not reps:
            self.skipTest("报告为空")
        gh = PS.gate_health(reps)
        self.assertGreater(gh["candidates"], 0)
        self.assertGreater(gh["passed"], 0)
        self.assertLessEqual(gh["passed"], gh["candidates"])
        for r in gh["codes"]:
            self.assertGreaterEqual(r["rate"], 0)
            self.assertLessEqual(r["rate"], 1)


if __name__ == "__main__":
    unittest.main()
