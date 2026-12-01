#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""compass_pull（B 路径）离线回归：URL 构造、窗口推导、文件挑选、窗口校验。

不联网、不开浏览器；只测"点按钮之后"的确定性部分。
"""
import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import compass_pull as cp  # noqa: E402


class TestBuildUrl(unittest.TestCase):
    def test_contains_region_and_encoded_window(self):
        url = cp.build_url("MY", "2026-11-25", "2026-12-01", "last7days")
        self.assertTrue(url.startswith(cp.BASE_URL))
        self.assertIn("shop_region=MY", url)
        self.assertIn("timeRange=2026-11-25%7C2026-12-01", url)
        self.assertIn("shortcut=last7days", url)

    def test_custom_window_drops_shortcut(self):
        url = cp.build_url("MY", "2026-11-01", "2026-11-07", "")
        self.assertNotIn("shortcut", url)


class TestResolveWindow(unittest.TestCase):
    def test_last7days_is_inclusive_seven_days(self):
        start, end, key = cp.resolve_window("last7days", "", "", anchor="2026-12-01")
        self.assertEqual((start, end), ("2026-11-25", "2026-12-01"))
        self.assertEqual(key, "last7days")

    def test_last30days(self):
        start, end, _ = cp.resolve_window("last30days", "", "", anchor="2026-12-01")
        self.assertEqual(end, "2026-12-01")
        self.assertEqual(start, "2026-11-02")

    def test_explicit_range_wins(self):
        start, end, key = cp.resolve_window("last7days", "2026-11-19", "2026-11-25")
        self.assertEqual((start, end, key), ("2026-11-19", "2026-11-25", ""))

    def test_unknown_shortcut_exits(self):
        with self.assertRaises(SystemExit):
            cp.resolve_window("lastquarter", "", "")


class TestFindExport(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp()
        self.old = self._make("product_list_20261119.xlsx", age_s=86400)
        self.new = self._make("product_list_20261125.xlsx", age_s=0)
        self._make("Product_Traffic_Shop_List.xlsx", age_s=0)  # 店铺级汇总，不该被选
        self._make("季忠健_AI.pdf", age_s=0)

    def _make(self, name, age_s):
        p = os.path.join(self.tmp, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write("x")
        t = time.time() - age_s
        os.utime(p, (t, t))
        return p

    def test_picks_newest_matching_prefix(self):
        got, others = cp.find_export(self.tmp)
        self.assertEqual(os.path.basename(got), "product_list_20261125.xlsx")

    def test_since_filter_excludes_old_download(self):
        got, _ = cp.find_export(self.tmp, since_ts=time.time() - 60)
        self.assertEqual(os.path.basename(got), "product_list_20261125.xlsx")

    def test_no_candidate(self):
        got, _ = cp.find_export(self.tmp, since_ts=time.time() + 3600)
        self.assertIsNone(got)

    def test_explicit_file(self):
        got, _ = cp.find_export(self.tmp, explicit=self.old)
        self.assertEqual(got, self.old)


class TestWindowGuard(unittest.TestCase):
    def test_match_is_silent(self):
        pending = {"start": "2026-11-25", "end": "2026-12-01"}
        self.assertEqual(cp.window_mismatch(pending, "2026-11-25", "2026-12-01"), "")

    def test_mismatch_reports_both(self):
        pending = {"start": "2026-11-25", "end": "2026-12-01"}
        msg = cp.window_mismatch(pending, "2026-11-25", "2026-12-02")
        self.assertIn("2026-12-02", msg)
        self.assertIn("≠", msg)

    def test_no_pending_is_silent(self):
        self.assertEqual(cp.window_mismatch({}, "2026-11-25", "2026-12-01"), "")

    def test_pending_ts_allows_five_minute_slack(self):
        pending = {"created_at": "2026-12-01T15:00:00"}
        import datetime
        want = datetime.datetime(2026, 12, 1, 14, 55).timestamp()
        self.assertAlmostEqual(cp._pending_ts(pending), want, delta=1)


if __name__ == "__main__":
    unittest.main()
