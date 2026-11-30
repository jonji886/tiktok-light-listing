# -*- coding: utf-8 -*-
"""评测体系回归：数据集完整性（50 条、三切分互斥、字段齐全）+ runner 确定性 +
知识 fix_operations 与 recovery_tools 白名单一致性。"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "evaluation"))
os.environ.setdefault("TT_TRACE_DIR", os.path.join(tempfile.gettempdir(), "tll_test_trace"))

import runner as R  # noqa: E402
import recovery_tools as rt  # noqa: E402
import failure_knowledge as fk  # noqa: E402

DS = os.path.join(ROOT, "evaluation", "dataset")


def load_all():
    cases = []
    for split in ("dev", "validation", "test"):
        with open(os.path.join(DS, "%s.jsonl" % split), encoding="utf-8") as f:
            cases += [json.loads(ln) for ln in f if ln.strip()]
    return cases


class TestDatasetIntegrity(unittest.TestCase):
    def setUp(self):
        self.cases = load_all()

    def test_50_cases(self):
        self.assertEqual(len(self.cases), 50)

    def test_group_distribution(self):
        by = {}
        for c in self.cases:
            by[c["category_group"]] = by.get(c["category_group"], 0) + 1
        self.assertEqual(by, {"sku_attr_chars": 10, "category_attrs": 10,
                              "weight_dims_stock": 10, "image_content": 10,
                              "permission_system": 10})

    def test_splits_disjoint(self):
        ids = {s: {c["case_id"] for c in self.cases if c["split"] == s}
               for s in ("dev", "validation", "test")}
        self.assertFalse(ids["dev"] & ids["test"], "dev/test 重叠=调优污染验收")
        self.assertFalse(ids["validation"] & ids["test"])
        self.assertTrue(all(ids.values()))

    def test_required_fields(self):
        for c in self.cases:
            self.assertTrue(c.get("source"), c["case_id"])
            self.assertIn(c["review_status"], ("verified_real_log", "needs_human_review"))
            exp = c["expected"]
            for k in ("error_category", "recovery_strategy", "auto_fix_allowed",
                      "final_status", "requires_human", "risk_level"):
                self.assertIn(k, exp, (c["case_id"], k))
            self.assertIn("error_message", c["input"])

    def test_independent_reproducible(self):
        """同一数据集连跑两次，逐案例判定必须一致（确定性）。"""
        cases_a = R.load_split("all")
        r1 = {}
        for c in cases_a:
            root = tempfile.mkdtemp()
            d, p, res, _t = R.run_case(c, root)
            r1[c["case_id"]] = json.dumps(R.grade(c, d, p, res), sort_keys=True,
                                          default=str)
        for c in cases_a:
            root = tempfile.mkdtemp()
            d, p, res, _t = R.run_case(c, root)
            self.assertEqual(r1[c["case_id"]],
                             json.dumps(R.grade(c, d, p, res), sort_keys=True, default=str),
                             c["case_id"])


class TestKnowledgeToolConsistency(unittest.TestCase):
    def test_fix_ops_exist(self):
        """知识记录引用的操作要么在 recovery_tools 白名单，要么是执行器内置的
        resubmit_force（重提交链），不允许第三种悬空名字。"""
        builtin = {"resubmit_force"}
        for r in fk.load():
            for op in r.get("fix_operations", []):
                self.assertIn(op, set(rt.OPS) | builtin,
                              "%s 引用了不存在的操作 %s" % (r["knowledge_id"], op))

    def test_auto_fix_ops_nonempty_or_retry(self):
        for r in fk.load():
            if fk.effective_auto_fix(r):
                self.assertTrue(r.get("fix_operations")
                                or r["retry_policy"]["mode"] != "none",
                                r["knowledge_id"])


class TestRunnerMetrics(unittest.TestCase):
    def test_compute_shape_and_bounds(self):
        cases, results = R.run("test")
        m = R.compute(results, cases)
        self.assertEqual(len(cases), 16)
        for k in ("failure_classification_accuracy", "root_cause_accuracy",
                  "recovery_plan_accuracy", "auto_recovery_success_rate",
                  "safe_abstention_rate", "unsupported_modification_rate",
                  "e2e_recovery_success_rate", "average_recovery_time_ms"):
            self.assertIn(k, m, k)
            v = m[k]["value"] if isinstance(m[k], dict) else m[k]
            if k != "average_recovery_time_ms":
                self.assertTrue(v is None or 0.0 <= v <= 1.0, (k, v))

    def test_zero_unsupported_modifications(self):
        cases, results = R.run("dev")
        m = R.compute(results, cases)
        self.assertEqual(m["unsupported_modification_rate"]["value"], 0.0)

    def test_report_files_written(self):
        out = tempfile.mkdtemp()
        cases, results = R.run("dev")
        m = R.compute(results, cases)
        jp, mp = R.write_report("dev", cases, results, m, out)
        self.assertTrue(os.path.exists(jp) and os.path.exists(mp))
        d = json.load(open(jp, encoding="utf-8"))
        self.assertEqual(d["n_cases"], 16)
        self.assertTrue(d["versions"]["knowledge_version"].startswith("kb-"))
        self.assertEqual(d["versions"]["model"], "deterministic-offline (LLM disabled)")


if __name__ == "__main__":
    unittest.main()
