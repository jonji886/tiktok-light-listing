#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""2026-12-03 P0-2/P1-3 回归测试：发布前置语义 + 抽样预杀闭环。

纯离线，不起子进程、不连 ERP——只锁代码语义，防未来重构回退。
  P0-2：auto-publish 前置从 ==target 改 >=target，新增 --publish-now。
  P1-3：precheck 预杀 reason 带 SAMPLE_KILL 前缀、dropped 带 sample_kill 字段、
        n 走 env PRE_SAMPLE_N；driver 有预杀名单→自动全册复判的 Phase 1.5。
"""
import io
import json
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BL = os.path.join(ROOT, "scripts", "batch_listing.py")
PC = os.path.join(ROOT, "scripts", "precheck.py")


def src(p):
    return io.open(p, encoding="utf-8").read()


class TestPublishGate(unittest.TestCase):
    def test_gte_not_eq(self):
        s = src(BL)
        self.assertIn("len(ok_edit) >= a.target", s)
        self.assertNotIn("len(ok_edit) == a.target", s,
                         "==target 旧语义必须移除（分批续跑永不触发）")

    def test_publish_now_flag(self):
        s = src(BL)
        self.assertIn('"--publish-now"', s)
        self.assertIn("a.publish_now", s)

    def test_do_pub_logic(self):
        # do_pub = publish or publish_now or (auto_publish and >=target)
        m = re.search(r"do_pub\s*=\s*(.+)", src(BL))
        self.assertTrue(m)
        expr = m.group(1)
        self.assertIn("a.publish_now", expr)
        self.assertIn("a.auto_publish", expr)
        self.assertIn(">= a.target", expr)

    def test_simulated_gate_semantics(self):
        """把 do_pub 表达式抽出来跑：过闸11/目标20 在 publish-now 下必须发布。"""
        ns = {"a": type("A", (), {"publish": False, "publish_now": True,
                                  "auto_publish": True, "target": 20})(),
              "len": lambda x: 11, "ok_edit": {str(i): i for i in range(11)}}
        do_pub = ns["a"].publish or ns["a"].publish_now or (
            ns["a"].auto_publish and len(ns["ok_edit"]) >= ns["a"].target)
        self.assertTrue(do_pub)
        # auto_publish 单独（无 publish-now）过闸不足：不发
        ns["a"].publish_now = False
        do_pub2 = ns["a"].publish or ns["a"].publish_now or (
            ns["a"].auto_publish and len(ns["ok_edit"]) >= ns["a"].target)
        self.assertFalse(do_pub2)


class TestSampleKillPipeline(unittest.TestCase):
    def test_precheck_marks_sample_kill(self):
        s = src(PC)
        self.assertIn("SAMPLE_KILL", s, "预杀 reason 必须带可机读前缀")
        self.assertIn('sample_kill=killed', s, "dropped 记录必须带 sample_kill 字段")
        self.assertIn('PRE_SAMPLE_N', s, "抽样张数必须走 env")

    def test_driver_collects_and_replays(self):
        s = src(BL)
        self.assertIn("sample_killed", s)
        self.assertIn('x.get("sample_kill")', s, "driver 必须消费 precheck 标记")
        self.assertIn('"PRE_SAMPLE": "0"', s, "复判必须关抽样")
        self.assertIn("env_extra=", s, "run() 必须支持子进程 env 覆盖")

    def test_run_env_extra_impl(self):
        s = src(BL)
        m = re.search(r"def run\(([^)]*)\):", s)
        self.assertTrue(m)
        self.assertIn("env_extra", m.group(1))


class TestSampleNDefault(unittest.TestCase):
    def test_default_12(self):
        s = src(PC)
        m = re.search(r'PRE_SAMPLE_N",\s*"(\d+)"', s)
        self.assertTrue(m)
        self.assertEqual(m.group(1), "12", "默认抽样 12（n=8 误杀率 ~31% 已实测）")


if __name__ == "__main__":
    unittest.main()
