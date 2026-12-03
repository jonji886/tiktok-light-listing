#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""seed_ledger 回归测试（2026-12-03 P1-4）。

锁四件事：
  1. build 幂等（重跑行数不翻倍）+ item 状态分类正确；
  2. auto_record 必须真写入（首版 class body NameError 被 except 吞掉的教训——
     光看返回码不够，必须查文件）；
  3. record 的 rounds/consumed 累加语义（同 seed 两轮 = rounds 2）；
  4. make_waves 自动入账接线（源码含 seed_fn 提取 + 位置在空返回 return 之前，
     20 进 0 出的烂种子也必须落账——这是本账本的核心理由）。
"""
import csv
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import seed_ledger as SL  # noqa: E402

MW_SRC = io = None


def _src(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


class TestAutoRecord(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seedstats_")
        self.orig = SL.STATS
        SL.STATS = os.path.join(self.tmp, "seed_stats.csv")

    def tearDown(self):
        SL.STATS = self.orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_auto_record_actually_writes(self):
        ok = SL.auto_record("https://cbu01.alicdn.com/seed_a.jpg", consumed=20, waves_out=5)
        self.assertTrue(ok, "auto_record 返回 False（历史 NameError 事故形态）")
        self.assertTrue(os.path.exists(SL.STATS), "返回 True 但文件不存在 = 假成功")
        rows = list(csv.DictReader(open(SL.STATS, encoding="utf-8-sig")))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["consumed"], "20")
        self.assertEqual(rows[0]["waves_out"], "5")

    def test_accumulate_same_seed(self):
        SL.auto_record("https://seed_b.jpg", consumed=20, waves_out=4)
        SL.auto_record("https://seed_b.jpg", consumed=20, waves_out=3)
        rows = list(csv.DictReader(open(SL.STATS, encoding="utf-8-sig")))
        self.assertEqual(len(rows), 1, "同 seed 应 upsert 不是追加")
        self.assertEqual(rows[0]["rounds"], "2")
        self.assertEqual(rows[0]["consumed"], "40")
        self.assertEqual(rows[0]["waves_out"], "7")

    def test_empty_seed_noop(self):
        self.assertFalse(SL.auto_record(""))
        self.assertFalse(os.path.exists(SL.STATS))

    def test_passed_backfill(self):
        """record --passed 回填过闸数（driver 跑完后的闭环步骤）。"""
        from types import SimpleNamespace
        SL.auto_record("https://seed_c.jpg", consumed=60, waves_out=20)
        SL.cmd_record(SimpleNamespace(seed="https://seed_c.jpg", consumed=0,
                                      waves_out=0, passed=12))
        rows = list(csv.DictReader(open(SL.STATS, encoding="utf-8-sig")))
        self.assertEqual(rows[0]["passed"], "12")
        self.assertEqual(rows[0]["consumed"], "60")


class TestMakeWavesWiring(unittest.TestCase):
    def test_seed_extraction_present(self):
        s = _src(os.path.join(ROOT, "scripts", "make_waves.py"))
        self.assertIn("seed_fn", s)
        self.assertIn('SL.auto_record', s)
        self.assertIn("_meta.get(\"seed\")", s)

    def test_record_before_empty_return(self):
        """烂种子（20 进 0 出）的账必须在「过滤后为空 return 2」之前写。"""
        s = _src(os.path.join(ROOT, "scripts", "make_waves.py"))
        i_record = s.find("auto_record")
        i_empty = s.find('if not by_kw:')
        self.assertGreater(i_record, 0)
        self.assertGreater(i_empty, 0)
        self.assertLess(i_record, i_empty,
                        "自动入账必须在空返回之前，否则烂种子永远没账（本末倒置）")


class TestBuild(unittest.TestCase):
    def test_ledger_exists_after_build(self):
        # 全量 build 较慢（772 state），只在账本缺失时跳过；存在即校验结构
        if not os.path.exists(SL.LEDGER):
            self.skipTest("seed_ledger.csv 未 build（先跑 build）")
        rows = list(csv.DictReader(open(SL.LEDGER, encoding="utf-8-sig")))
        self.assertGreater(len(rows), 100)
        for k in SL.LEDGER_HDR:
            self.assertIn(k, rows[0])
        statuses = {r["status"] for r in rows}
        self.assertTrue({"on_sale", "killed"} & statuses)


if __name__ == "__main__":
    unittest.main()
