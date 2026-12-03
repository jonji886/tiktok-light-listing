#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P1 对账离线测试：日志解析、恒等式、丢行捕获、多波累计不误报。

覆盖的四个坑（都是 12-02 实测踩到的）：
  1. precheck 报告里的 ok 是**整条 dict**，不是 id 字符串——直接 str() 会得到整段 repr；
  2. `skipped_by_target` 是早停字段，不进恒等式就会把「主动跳过」误判成「丢行」
     （20261126_my10c 报告 7 候选中 3 过闸 1 弃，剩 3 个其实是达标跳过）；
  3. 日志常是多波累计（edit 数 > 本报告 ok 数），用加减法会永远不成立；
  4. 真的丢行必须被抓出来——my10b 的 750277293130 过闸了却没有 edit 记录。
"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import reconciliation as RC  # noqa: E402

LOG = """
[driver] run=testrun target=10 site=MY publish=True
[driver] wave 1/1: 5 候选 → precheck target=10
      可发 2 个 / 弃 2 个 / 耗时 10s
      报告 → erp_data/_run/precheck/t1.json
[driver] t1.json → 过闸 2（累计 2）
[edit] 111 ✓ SKU=3
[edit] 222 ✗ 失败: PAYLOAD_CJK
[gate] 111 ✓ verify PASS
[publish] wait_for rc=0
  111 [status] offer=111 log_status=success ON_SALE=yes
  222 [status] offer=222 log_status=fail ON_SALE=no
"""

REPORT = dict(total=5, ok=[dict(offer_id="111"), dict(offer_id="333")],
              dropped=[dict(offer_id="444", reasons=["C⑦ 抽样预杀"]),
                       dict(offer_id="555", reasons=["B⑤ 最低来源价 ¥0.5 < ¥2"])],
              skipped_by_target=1)


class TestParse(unittest.TestCase):
    def test_parse_driver(self):
        d = RC.parse_driver(LOG)
        self.assertEqual(d["run"], "testrun")
        self.assertEqual(d["report"], "erp_data/_run/precheck/t1.json")
        self.assertEqual(d["edit_ok"], ["111"])
        self.assertEqual(d["edit_fail"], ["222"])
        self.assertEqual(d["gate_ok"], ["111"])
        self.assertTrue(d["published_attempt"])
        self.assertEqual(d["status_on_sale"], ["111"])
        self.assertEqual(d["status_off"], ["222"])

    def test_reason_bucket(self):
        self.assertTrue(RC.reason_bucket("C⑦ 抽样预杀").startswith("C"))
        self.assertTrue(RC.reason_bucket("B⑤ 最低来源价").startswith("B"))
        self.assertEqual(RC.reason_bucket("奇怪的原因"), "X 未归桶")


class TestWave(unittest.TestCase):
    def test_identity_includes_skipped(self):
        """5 = 2 过闸 + 2 弃 + 1 达标跳过。"""
        d = RC.parse_driver(LOG)
        rows, gaps, ids = RC.reconcile_wave(d, REPORT)
        first = [i for i in ids if i["name"].startswith("候选")][0]
        self.assertTrue(first["ok"], first)
        self.assertIn("5 = 2 + 2 + 1", first["detail"])
        # 达标跳过不能被算进 ① 的缺口（② 的缺口是另一件事，见下一个用例）
        self.assertEqual([g for g in gaps if g["stage"].startswith("①")], [],
                         "达标跳过不得被当成丢行")

    def test_catches_silent_drop(self):
        """333 过闸了但日志里没有 edit 记录 → 必须报 UNEXPLAINED。"""
        d = RC.parse_driver(LOG)
        rows, gaps, ids = RC.reconcile_wave(d, REPORT)
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["ids"], ["333"])
        self.assertIn("② 过闸 → edit", gaps[0]["stage"])
        self.assertFalse([i for i in ids if i["name"] == "过闸品全部有 edit 记录"][0]["ok"])

    def test_multi_wave_extra_edits_not_flagged(self):
        """日志里有多波累计的 edit（比本报告 ok 多）不算错。"""
        rep = dict(total=1, ok=[dict(offer_id="111")], dropped=[], skipped_by_target=0)
        d = RC.parse_driver(LOG)          # 日志里有 111 + 222 两条 edit
        rows, gaps, ids = RC.reconcile_wave(d, rep)
        self.assertEqual(gaps, [])
        it = [i for i in ids if i["name"] == "过闸品全部有 edit 记录"][0]
        self.assertTrue(it["ok"], it)
        self.assertIn("多波累计", it["detail"])

    def test_no_report_no_rows(self):
        d = RC.parse_driver(LOG)
        rows, gaps, ids = RC.reconcile_wave(d, None)
        self.assertEqual((rows, gaps, ids), ([], [], []))


class TestRunLevel(unittest.TestCase):
    def test_absent_from_snapshot_is_gap(self):
        """闸门过了但快照里根本没查过它 → 状态未知，必须点名。"""
        onsale = {"111": {"on_sale": True}}
        rows, gaps, ids = RC.reconcile_run({"111", "333"}, set(), onsale)
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["ids"], ["333"])
        self.assertEqual(rows[0][2], 1)   # 在售 1

    def test_all_covered_ok(self):
        onsale = {"111": {"on_sale": True}, "333": {"on_sale": False}}
        rows, gaps, ids = RC.reconcile_run({"111", "333"}, {"333"}, onsale)
        self.assertEqual(gaps, [])
        self.assertTrue(all(i["ok"] for i in ids))


class TestRealRun(unittest.TestCase):
    def test_my10c_identities_hold(self):
        """现网批次回归：my10c 四段恒等式必须全部成立（含达标跳过）。"""
        d = os.path.join(ROOT, "erp_data", "_run", "20261126_my10c")
        if not os.path.isdir(d):
            self.skipTest("无 20261126_my10c 批次数据")
        onsale = RC.load_onsale(os.path.join(ROOT, "erp_data", "onsale_snapshot.json"))
        res = RC.run_one(d, onsale, "20261126_my10c")
        self.assertIsNotNone(res)
        ok_ids = [i for i in res["identities"] if i["name"].startswith("候选")]
        self.assertTrue(ok_ids and all(i["ok"] for i in ok_ids), ok_ids)

    def test_my10b_flags_known_drop(self):
        """现网批次回归：my10b 的 750277293130 必须被报成 UNEXPLAINED。"""
        d = os.path.join(ROOT, "erp_data", "_run", "20261126_my10b")
        if not os.path.isdir(d):
            self.skipTest("无 20261126_my10b 批次数据")
        onsale = RC.load_onsale(os.path.join(ROOT, "erp_data", "onsale_snapshot.json"))
        res = RC.run_one(d, onsale, "20261126_my10b")
        flat = [i for g in res["gaps"] for i in g["ids"]]
        self.assertIn("750277293130", flat)


if __name__ == "__main__":
    unittest.main()
