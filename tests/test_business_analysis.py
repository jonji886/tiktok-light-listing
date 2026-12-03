# -*- coding: utf-8 -*-
"""business_analysis 回归：数据缺失如实标注、有值行才出诊断、禁止据小样本 kill。"""
import csv
import io
import os
import contextlib
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import business_analysis as ba  # noqa: E402

COLS = ba.load.__doc__  # noqa: F841  (schema 以 backflow.HEADER 为准)
HEADER = ["ttl_id", "offer_id", "title", "region", "shop", "publish_date",
          "due_t2", "due_t7", "due_t20", "t2_exposure", "t2_note",
          "t7_exposure", "t7_clicks", "t7_add_cart", "t20_orders", "t20_gmv",
          "t20_refund_rate", "t20_late_ship_rate", "verdict", "action", "note",
          "updated_at"]


def write_rows(rows):
    fd, p = tempfile.mkstemp(suffix=".csv")
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEADER)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in HEADER})
    return p


class TestHonesty(unittest.TestCase):
    def test_all_empty_marks_insufficient(self):
        p = write_rows([{"ttl_id": "t1", "offer_id": "o1"}])
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = ba.main(["report", "--csv", p, "--out", "-"])
            out = buf.getvalue()
            self.assertEqual(rc, 0)
            self.assertIn("INSUFFICIENT_DATA", out)
            self.assertNotIn("入池率 100%", out)
        finally:
            os.unlink(p)

    def test_missing_file_exit2(self):
        rc = ba.main(["report", "--csv", "/nonexistent/backflow.csv", "--out", "-"])
        self.assertEqual(rc, 2)


class TestQuadrants(unittest.TestCase):
    def test_high_exposure_low_click_routes_to_creative_checks(self):
        rows = [{"ttl_id": "hi", "t7_exposure": "5000", "t7_clicks": "10",
                 "t7_add_cart": "1"},
                {"ttl_id": "ok", "t7_exposure": "4000", "t7_clicks": "400",
                 "t7_add_cart": "30"}]
        p = write_rows(rows)
        try:
            data = ba.load(p)
            meta, lines = ba.quadrants(data, thr=100)
            hi = [x for x in lines if x["ttl_id"] == "hi"][0]
            self.assertIn("主图", hi["diagnosis"])
            self.assertIn("SMALL_SAMPLE", meta)   # n=2<8 必须挂小样本警告
        finally:
            os.unlink(p)

    def test_click_ok_cart_low_routes_to_detail(self):
        rows = [{"ttl_id": "lo_cart", "t7_exposure": "6000", "t7_clicks": "600",
                 "t7_add_cart": "2"},
                {"ttl_id": "good", "t7_exposure": "5000", "t7_clicks": "250",
                 "t7_add_cart": "80"}]
        p = write_rows(rows)
        try:
            meta, lines = ba.quadrants(ba.load(p), thr=100)
            x = [x for x in lines if x["ttl_id"] == "lo_cart"][0]
            self.assertIn("详情", x["diagnosis"])
        finally:
            os.unlink(p)

    def test_low_exposure_never_says_kill(self):
        rows = [{"ttl_id": "e0", "t7_exposure": "3", "t7_clicks": "0",
                 "t7_add_cart": "0"}] * 9
        p = write_rows(rows)
        try:
            meta, lines = ba.quadrants(ba.load(p), thr=100)
            self.assertIn("禁止据此 kill", lines[0]["diagnosis"])
            self.assertNotIn("SMALL_SAMPLE", meta)  # n=9>=8 无小样本警告
        finally:
            os.unlink(p)

    def test_real_repo_file_runs(self):
        # backflow.csv 是运行时产物不入库（.gitignore），干净检出/CI 下不存在——
        # 依赖真实数据的 smoke 用例在缺数据时 skip，不算失败（2026-12-03 CI 红根因之一）。
        if not os.path.exists(ba.BACKFLOW):
            self.skipTest("backflow.csv 未同步（运行时产物不入库），跳过真实数据 smoke")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = ba.main(["report", "--out", "-"])
        self.assertEqual(rc, 0)
        self.assertIn("数据可用性审计", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
