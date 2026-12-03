#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批次完成定义（DoD）回归测试（2026-12-03 P0-1）。

诊断背景：157 款在售 × 7 天窗口合计曝光 96 次（obs.jsonl 实算），
入池体检 0 次、三件套大面积逾期。根因之一是 driver「在售即完成」，
流量动作没有进批次完成定义。本测试锁死新口径：
  DoD = 在售（driver 四路验证）+ T+0 三件套留痕 + T+2 入池体检已做/未到期。
"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import backflow  # noqa: E402


def _traffic_done(pub="2026-11-26"):
    return {"new_user_discount": "true", "discount_set_at": pub,
            "accelerator_task": "true", "accelerator_done_at": pub,
            "opportunity_apply": "true", "opportunity_apply_at": pub}


class TestDodStatus(unittest.TestCase):
    def setUp(self):
        # 隔离 index_check.csv，绝不读写真实台账
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_index = backflow.INDEX_CSV
        backflow.INDEX_CSV = os.path.join(self._tmp.name, "index_check.csv")
        self.bf = [{"ttl_id": "111", "publish_date": "2026-11-26"},
                   {"ttl_id": "222", "publish_date": "2026-11-26"}]

    def tearDown(self):
        backflow.INDEX_CSV = self._orig_index
        self._tmp.cleanup()

    def test_on_sale_without_traffic_is_not_complete(self):
        """在售但三件套没做 = 未完成（旧口径会判完成，这正是要修的）。"""
        st = backflow.dod_status(["111", "222"], today="2026-12-03",
                                 bf_rows=self.bf, traffic_rows=[])
        self.assertFalse(st["complete"])
        self.assertEqual(st["summary"]["traffic_gap"], 2)

    def test_traffic_done_index_not_yet_due_is_complete(self):
        """三件套齐 + 上架未满 48h（体检未到期）= 达标，不强迫提前体检。"""
        bf = [{"ttl_id": "111", "publish_date": "2026-12-02"}]
        tf = [{"ttl_id": "111", **_traffic_done("2026-12-02")}]
        st = backflow.dod_status(["111"], today="2026-12-03",
                                 bf_rows=bf, traffic_rows=tf)
        self.assertTrue(st["complete"])
        self.assertEqual(st["items"][0]["index_due"], "2026-12-04")

    def test_index_overdue_blocks_completion(self):
        """三件套齐但上架 7 天体检没做 = 逾期未达标。"""
        tf = [{"ttl_id": "111", **_traffic_done()},
              {"ttl_id": "222", **_traffic_done()}]
        st = backflow.dod_status(["111", "222"], today="2026-12-03",
                                 bf_rows=self.bf, traffic_rows=tf)
        self.assertFalse(st["complete"])
        self.assertEqual(st["summary"]["index_overdue"], 2)
        self.assertEqual(st["summary"]["traffic_gap"], 0)

    def test_index_recorded_unblocks(self):
        """体检回填 verdict 后逾期解除。"""
        backflow.write_index([{"ttl_id": "111", "verdict": "NOT_POOLED"}])
        tf = [{"ttl_id": "111", **_traffic_done()}]
        bf = [{"ttl_id": "111", "publish_date": "2026-11-26"}]
        st = backflow.dod_status(["111"], today="2026-12-03",
                                 bf_rows=bf, traffic_rows=tf)
        self.assertTrue(st["complete"])
        self.assertTrue(st["items"][0]["index_done"])

    def test_flag_without_date_still_counts_as_gap(self):
        """三件套只勾 true 不记日期 = 自证不清，DoD 不放行（与 traffic_missing 同口径）。"""
        tf = [{"ttl_id": "111", "new_user_discount": "true",
               "accelerator_task": "true", "opportunity_apply": "true"}]
        bf = [{"ttl_id": "111", "publish_date": "2026-12-02"}]
        st = backflow.dod_status(["111"], today="2026-12-03",
                                 bf_rows=bf, traffic_rows=tf)
        self.assertFalse(st["complete"])
        self.assertEqual(len(st["items"][0]["traffic_missing"]), 3)

    def test_missing_publish_date_does_not_fake_index_due(self):
        """缺 publish_date：体检排期为空，不冒充已排期；三件套缺口照记。"""
        bf = [{"ttl_id": "111", "publish_date": ""}]
        st = backflow.dod_status(["111"], today="2026-12-03",
                                 bf_rows=bf, traffic_rows=[])
        self.assertEqual(st["items"][0]["index_due"], "")
        self.assertFalse(st["items"][0]["index_overdue"])
        self.assertFalse(st["complete"])

    def test_empty_list_is_not_complete(self):
        st = backflow.dod_status([], bf_rows=[], traffic_rows=[])
        self.assertFalse(st["complete"])


class TestDriverWiring(unittest.TestCase):
    """driver 必须真的接上 DoD（源码断言，防退化回「在售即散场」）。"""

    def test_driver_calls_dod_and_persists_checklist(self):
        src = open(os.path.join(ROOT, "scripts", "batch_listing.py"),
                   encoding="utf-8").read()
        self.assertIn('"scripts/backflow.py", "dod"', src)
        self.assertIn("dod_checklist.json", src)
        self.assertIn('result["dod"]', src)

    def test_dod_does_not_change_publish_exit_code(self):
        """DoD 缺口只警示不改 rc：发布成败与流量动作是两类事实。"""
        src = open(os.path.join(ROOT, "scripts", "batch_listing.py"),
                   encoding="utf-8").read()
        chunk = src[src.index("Phase 5.5"):src.index("Phase 6")]
        self.assertNotIn("return 2", chunk)
        self.assertNotIn("return 1", chunk)


if __name__ == "__main__":
    unittest.main()
