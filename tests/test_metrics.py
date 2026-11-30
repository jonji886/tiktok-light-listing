# -*- coding: utf-8 -*-
"""metrics 回归：指标必须有分母、无数据如实标 INSUFFICIENT_DATA、口径不混比。

覆盖的四个坑（都是真踩过的）：
  1. 发布日志文件顺序 ≠ 时间顺序 → 「首次成功率」必须按发布时间排序，不能拿 CSV 行序；
  2. 详情查询失败（UNKNOWN）不能算作「不在售」，不进在售率分母；
  3. 跨天未闭合的耗时记录（93h 墙钟）必须整批剔除，不能拉低 min/品 均值；
  4. 返工率分母是「全部品数已知批次」，不能只算有返工的批次（否则率被抬高）。
"""
import csv
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import metrics as MT  # noqa: E402

CFG = """
paths.logs: erp_data/tiktok_logs.csv
paths.onsale_snapshot: erp_data/onsale_snapshot.json
paths.timing_dir: erp_data/_run/timing
paths.baseline: erp_data/baseline.csv
paths.rework: erp_data/rework.csv
paths.cost_ledger: erp_data/_run/cost.jsonl
min_sample: 3
l1.max_span_s: 7200
l1.max_run_wall_s: 28800
l1.min_items: 1
run.items.runA: 2
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tll_metrics_")
        self._root = MT.ROOT
        MT.ROOT = self.tmp
        os.makedirs(os.path.join(self.tmp, "config"), exist_ok=True)
        os.makedirs(os.path.join(self.tmp, "erp_data", "_run", "timing"), exist_ok=True)
        open(os.path.join(self.tmp, "config", "metrics.yaml"), "w", encoding="utf-8").write(CFG)

    def tearDown(self):
        MT.ROOT = self._root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cfg(self, extra=""):
        p = os.path.join(self.tmp, "config", "metrics2.yaml")
        open(p, "w", encoding="utf-8").write(CFG + "\n" + extra)
        return MT.load_cfg(p)

    def logs(self, rows):
        p = os.path.join(self.tmp, "erp_data", "tiktok_logs.csv")
        with open(p, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["货源ID", "状态", "标题", "发布时间", "店铺", "失败原因"])
            w.writeheader()
            for r in rows:
                w.writerow({"货源ID": r[0], "状态": r[1], "标题": "", "发布时间": r[2],
                            "店铺": "shop", "失败原因": r[3] if len(r) > 3 else ""})
        return p

    def ledger(self, run, lines):
        p = os.path.join(self.tmp, "erp_data", "_run", "timing", run + ".jsonl")
        with open(p, "w", encoding="utf-8") as f:
            for i, (mod, t0, dur, oid) in enumerate(lines):
                f.write(json.dumps({"run": run, "module": mod, "parent": "", "t0": t0,
                                    "t1": t0 + dur, "dur": dur, "pid": 1,
                                    "meta": {"offer_id": oid} if oid else {}}) + "\n")
        return p


class TestFirstPass(Base):
    def test_uses_time_order_not_file_order(self):
        """同一货源先 fail 后 success：文件里 success 写在前面，也不能算首次成功。"""
        self.logs([("o1", "success", "2026-11-25 10:05:00"),
                   ("o1", "fail", "2026-11-25 10:00:00", "主图上传失败"),
                   ("o2", "success", "2026-11-25 10:01:00"),
                   ("o3", "fail", "2026-11-25 10:02:00", "类目错误")])
        out, ctx = MT.l0(self.cfg())
        first = next(m for m in out if m["name"] == "首次发布成功率")
        final = next(m for m in out if m["name"] == "最终发布成功率")
        self.assertEqual((first["num"], first["den"]), (1, 3))
        self.assertEqual((final["num"], final["den"]), (2, 3))
        self.assertEqual(ctx["retried"], 1)


class TestNoFabrication(Base):
    def test_empty_everything_is_insufficient(self):
        self.logs([])
        cfg = self.cfg()
        l0, _ = MT.l0(cfg)
        for m in l0:
            self.assertEqual(m["status"], "INSUFFICIENT_DATA")
            self.assertIsNone(m["value"])
        md = MT.render_md(MT.build(cfg), cfg)
        self.assertIn("INSUFFICIENT_DATA", md)
        self.assertNotIn("在售率 | 0.0%", md)

    def test_missing_snapshot_points_to_command(self):
        self.logs([("o1", "success", "2026-11-25 10:00:00")])
        l0, ctx = MT.l0(self.cfg())
        m = next(x for x in l0 if x["name"] == "端到端在售率")
        self.assertEqual(m["status"], "INSUFFICIENT_DATA")
        self.assertIn("verify_batch.py --all", m["note"])
        self.assertFalse(ctx["snapshot"])


class TestOnSale(Base):
    def snap(self, results):
        p = os.path.join(self.tmp, "erp_data", "onsale_snapshot.json")
        json.dump({"generated": "2026-11-30T10:00:00", "results": results},
                  open(p, "w", encoding="utf-8"))

    def test_unknown_excluded_from_denominator(self):
        """网络错误（product_status=None）算 UNKNOWN，不进在售率分母。"""
        self.logs([("o%d" % i, "success", "2026-11-25 10:0%d:00" % i) for i in range(4)])
        self.snap({
            "o0": {"log_status": "success", "product_status": "ACTIVATE", "on_sale": True},
            "o1": {"log_status": "success", "product_status": "ACTIVATE", "on_sale": True},
            "o2": {"log_status": "success", "product_status": "INITIAL", "on_sale": False},
            "o3": {"log_status": "success", "product_status": None, "on_sale": False,
                   "error": "网络错误"},
        })
        l0, ctx = MT.l0(self.cfg())
        m = next(x for x in l0 if x["name"] == "端到端在售率")
        self.assertEqual((m["num"], m["den"]), (2, 3))
        self.assertEqual(ctx["snap"]["unknown"], ["o3"])

    def test_failed_publish_not_in_denominator(self):
        self.logs([("o0", "success", "2026-11-25 10:00:00"),
                   ("o1", "fail", "2026-11-25 10:01:00", "主图上传失败")])
        self.snap({"o0": {"log_status": "success", "product_status": "ACTIVATE", "on_sale": True},
                   "o1": {"log_status": "fail", "product_status": None, "on_sale": False}})
        l0, _ = MT.l0(self.cfg())
        m = next(x for x in l0 if x["name"] == "端到端在售率")
        self.assertEqual((m["num"], m["den"]), (1, 1))


class TestRunScan(Base):
    def test_cross_day_run_flagged_invalid(self):
        self.ledger("20261126_my10d", [("pipeline.claim", 1000.0, 30.0, "o1"),
                                       ("pipeline.edit", 300000.0, 20.0, "o2")])
        runs, _ = MT.scan_runs(self.cfg())
        r = runs[0]
        self.assertFalse(r["valid"])
        self.assertIn("墙钟", r["invalid_reason"])

    def test_span_over_threshold_excluded(self):
        self.ledger("runA", [("pipeline.claim", 1000.0, 30.0, "o1"),
                             ("pipeline.claim", 2000.0, 99999.0, "o1")])
        runs, excluded = MT.scan_runs(self.cfg())
        self.assertEqual(excluded["runA"], 1)
        self.assertEqual(runs[0]["records"], 1)

    def test_items_from_config_beats_auto(self):
        """driver 批量发布不带 offer_id → 只能靠 config 登记品数。"""
        self.ledger("runA", [("driver.publish", 1000.0, 60.0, "")])
        runs, _ = MT.scan_runs(self.cfg())
        self.assertEqual(runs[0]["items"], 2)
        self.assertAlmostEqual(runs[0]["wall_per_item"], 0.5, places=2)


class TestBaselineAndRatio(Base):
    def test_no_manual_baseline_means_no_multiplier(self):
        self.ledger("runA", [("driver.publish", 1000.0, 600.0, "")])
        l1, ctx = MT.l1(self.cfg())
        m = next(x for x in l1 if x["name"].startswith("提效倍数（vs 人工）"))
        self.assertEqual(m["status"], "INSUFFICIENT_DATA")
        self.assertIsNone(ctx["manual_mpi"])

    def test_manual_baseline_yields_multiplier(self):
        self.ledger("runA", [("driver.publish", 1000.0, 600.0, "")])   # 2 品 / 10min → 5 min/品
        p = os.path.join(self.tmp, "erp_data", "baseline.csv")
        MT.append_csv(p, MT.BASELINE_HEADER,
                      {"date": "2026-11-30", "kind": "manual", "items": 3, "minutes": 60,
                       "minutes_per_item": 20, "operator": "t", "note": ""})
        l1, ctx = MT.l1(self.cfg())
        m = next(x for x in l1 if x["name"] == "提效倍数（vs 人工）")
        self.assertAlmostEqual(m["value"], 4.0, places=2)
        self.assertAlmostEqual(ctx["manual_mpi"], 20.0, places=2)


class TestRework(Base):
    def test_denominator_is_all_known_item_batches(self):
        """有返工的只有 runA，但分母要算上 runB（否则返工率被抬高）。"""
        self.ledger("runA", [("driver.publish", 1000.0, 60.0, "")])
        self.ledger("runB", [("pipeline.publish", 5000.0, 60.0, "o9")])
        p = os.path.join(self.tmp, "erp_data", "rework.csv")
        MT.append_csv(p, MT.REWORK_HEADER,
                      {"date": "2026-11-26", "batch": "runA", "offer_id": "o1",
                       "minutes": 3, "reason": "D6", "note": ""})
        cfg = self.cfg("run.items.runB: 1")
        l0, l0c = MT.l0(cfg)
        l2, ctx = MT.l2(cfg, l0c)
        m = next(x for x in l2 if x["name"] == "返工率")
        self.assertEqual((m["num"], m["den"]), (1, 3))


class TestCost(Base):
    def test_price_table_marks_unknown(self):
        rows = MT.price_table(self.cfg())
        txt = " ".join("%s %s %s" % r for r in rows)
        self.assertIn("UNKNOWN", txt)
        self.assertIn("VERIFIED", txt)

    def test_cost_per_item_needs_ledger(self):
        self.ledger("runA", [("driver.publish", 1000.0, 60.0, "")])
        l3, ctx = MT.l3(self.cfg())
        m = next(x for x in l3 if x["name"] == "工具成本/品")
        self.assertEqual(m["status"], "INSUFFICIENT_DATA")
        self.assertEqual(ctx["records"], 0)


class TestGate(Base):
    def test_gate_fails_below_threshold(self):
        self.logs([("o%d" % i, "fail" if i < 3 else "success", "2026-11-25 10:0%d:00" % i,
                    "x") for i in range(4)])
        cfg = self.cfg("gate.publish_first_pass_rate: 0.9")
        m = next(x for x in MT.l0(cfg)[0] if x["name"] == "首次发布成功率")
        self.assertLess(m["value"], 0.9)


if __name__ == "__main__":
    unittest.main()
