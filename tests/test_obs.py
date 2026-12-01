#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""观测账本（obs.jsonl）离线回归。

覆盖：时点推导（窗口∩检查点）、0 与缺失的区分、obs_id 幂等、
按窗口取观测、覆盖率分母来自在售快照而非文件行数。
全部离线，账号本写临时目录。
"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import obs  # noqa: E402

W_1101 = ("2026-11-25", "2026-12-01")


class TestStageFor(unittest.TestCase):
    def test_t7_when_window_covers_publish_plus_7(self):
        st, _ = obs.stage_for("2026-11-19", W_1101)   # +7 = 11-26
        self.assertEqual(st, "t7")

    def test_t2_when_only_plus_2_in_window(self):
        st, _ = obs.stage_for("2026-11-29", W_1101)   # +2 = 12-01
        self.assertEqual(st, "t2")

    def test_picks_checkpoint_closest_to_window_end(self):
        # 11-24: +2=11-26 与 +7=12-01 都落在窗口，取更靠近终点的 t7
        st, _ = obs.stage_for("2026-11-24", W_1101)
        self.assertEqual(st, "t7")

    def test_ad_hoc_when_no_checkpoint_in_window(self):
        st, why = obs.stage_for("2026-10-01", W_1101)
        self.assertEqual(st, "ad_hoc")
        self.assertIn("不含检查点", why)

    def test_ad_hoc_when_publish_missing(self):
        self.assertEqual(obs.stage_for("", W_1101)[0], "ad_hoc")
        self.assertEqual(obs.stage_for(None, W_1101)[0], "ad_hoc")

    def test_ad_hoc_when_window_missing(self):
        self.assertEqual(obs.stage_for("2026-11-19", ("", ""))[0], "ad_hoc")

    def test_t20(self):
        st, _ = obs.stage_for("2026-11-12", ("2026-12-01", "2026-12-03"))
        self.assertEqual(st, "t20")

    def test_wide_window_is_not_t7(self):
        """30 天窗口当然"包含" T+7，但值是 30 天累计 → 必须拒。"""
        st, why = obs.stage_for("2026-11-19", ("2026-11-02", "2026-12-01"))
        self.assertEqual(st, "ad_hoc")
        self.assertIn("过宽", why)

    def test_seven_day_window_still_ok(self):
        st, why = obs.stage_for("2026-11-19", ("2026-11-21", "2026-11-27"))
        self.assertEqual(st, "t7")
        self.assertIn("有效 7 天", why)


class TestBuildRecords(unittest.TestCase):
    def test_zero_kept_missing_dropped(self):
        rows = [{"num_iid": "1738", "exposure": 0.0, "clicks": 0.0,
                 "add_cart": None, "orders": None, "gmv": None}]
        recs = obs.build_records(rows, "f.xlsx", "abc12345", W_1101, "MY")
        self.assertEqual(len(recs), 1)
        m = recs[0]["metrics"]
        self.assertEqual(m["exposure"], 0.0)   # 真零：保留
        self.assertNotIn("add_cart", m)        # 缺失：不写
        self.assertNotIn("orders", m)

    def test_obs_id_deterministic_and_window_bound(self):
        rows = [{"num_iid": "1738", "exposure": 1.0}]
        a = obs.build_records(rows, "f.xlsx", "abc12345", W_1101, "MY")[0]
        b = obs.build_records(rows, "f.xlsx", "abc12345", W_1101, "MY")[0]
        c = obs.build_records(rows, "f.xlsx", "abc12345",
                              ("2026-11-26", "2026-12-02"), "MY")[0]
        self.assertEqual(a["obs_id"], b["obs_id"])
        self.assertNotEqual(a["obs_id"], c["obs_id"])  # 换窗口 = 换观测

    def test_blank_num_skipped(self):
        recs = obs.build_records([{"num_iid": "", "exposure": 1}], "f", "x", W_1101, "MY")
        self.assertEqual(recs, [])

    def test_schema_and_file_fields(self):
        rec = obs.build_records([{"num_iid": "1", "exposure": 2}], "f.xlsx",
                                "deadbeef", W_1101, "MY")[0]
        self.assertEqual(rec["schema"], obs.SCHEMA)
        self.assertEqual(rec["file"]["sha256"], "deadbeef")
        self.assertEqual(rec["window"], {"start": "2026-11-25", "end": "2026-12-01"})


class TestAppendDedupe(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "obs.jsonl")

    def test_second_write_is_skipped(self):
        recs = obs.build_records([{"num_iid": "1", "exposure": 1}], "f", "s", W_1101, "MY")
        self.assertEqual(obs.append(recs, self.path), (1, 0))
        self.assertEqual(obs.append(recs, self.path), (0, 1))

    def test_preview_does_not_write(self):
        recs = obs.build_records([{"num_iid": "1", "exposure": 1}], "f", "s", W_1101, "MY")
        self.assertEqual(obs.preview_append(recs, self.path), (1, 0))
        self.assertFalse(os.path.exists(self.path))

    def test_read_all_counts_bad_lines(self):
        recs = obs.build_records([{"num_iid": "1", "exposure": 1}], "f", "s", W_1101, "MY")
        obs.append(recs, self.path)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write("{不是 json\n")
        got, bad = obs.read_all(self.path)
        self.assertEqual(len(got), 1)
        self.assertEqual(bad, 1)


class TestQuery(unittest.TestCase):
    def _records(self):
        return obs.build_records(
            [{"num_iid": "1", "exposure": 0}, {"num_iid": "2", "exposure": 5}],
            "f", "s", W_1101, "MY")

    def test_by_window_filters_window_and_region(self):
        recs = self._records()
        self.assertEqual(set(obs.by_window(recs, W_1101)), {"1", "2"})
        self.assertEqual(obs.by_window(recs, W_1101, region="TH"), {})
        self.assertEqual(obs.by_window(recs, ("2026-11-26", "2026-12-02")), {})

    def test_windows_listing(self):
        self.assertEqual(obs.windows(self._records()), [W_1101])


class TestCoverage(unittest.TestCase):
    def _identity(self):
        return {
            "1738001": {"num_iid": "1738001", "offer_id": "o1", "ttl_id": "t1",
                        "region": "MY", "publish_date": "2026-11-19", "on_sale": True},
            "1738002": {"num_iid": "1738002", "offer_id": "o2", "ttl_id": "t2",
                        "region": "MY", "publish_date": "2026-11-19", "on_sale": True},
            "1738003": {"num_iid": "1738003", "offer_id": "o3", "ttl_id": "t3",
                        "region": "TH", "publish_date": "2026-11-19", "on_sale": True},
            "1738004": {"num_iid": "1738004", "offer_id": "o4", "ttl_id": "t4",
                        "region": "MY", "publish_date": "2026-11-19", "on_sale": False},
        }

    def test_denominator_is_on_sale_not_file_rows(self):
        recs = obs.build_records([{"num_iid": "1738001", "exposure": 1}], "f", "s",
                                 W_1101, "MY")
        cov = obs.coverage(recs, W_1101, self._identity(), "MY")
        self.assertEqual(cov["on_sale"], 2)      # MY 在售 2 个（下架的 t4 不计）
        self.assertEqual(cov["observed"], 1)
        self.assertEqual(cov["unobserved"], 1)   # 导出里没有 = 无观测

    def test_region_filter(self):
        cov = obs.coverage([], W_1101, self._identity(), "TH")
        self.assertEqual(cov["on_sale"], 1)

    def test_zero_exposure_still_counts_as_observed(self):
        recs = obs.build_records([{"num_iid": "1738001", "exposure": 0}], "f", "s",
                                 W_1101, "MY")
        cov = obs.coverage(recs, W_1101, self._identity(), "MY")
        self.assertEqual(cov["observed"], 1)   # 0 曝光 = 有观测，不是无观测


if __name__ == "__main__":
    unittest.main()
