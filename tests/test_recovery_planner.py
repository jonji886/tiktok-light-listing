# -*- coding: utf-8 -*-
"""Planner 合同测试：等级上限、白名单封闭、预期结果可复算、拒绝场景语义。"""
import copy
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
os.environ.setdefault("TT_TRACE_DIR", os.path.join(tempfile.gettempdir(), "tll_test_trace"))

import recovery_planner as rp  # noqa: E402
import recovery_tools as rt  # noqa: E402
import recovery_diagnose as rd  # noqa: E402


def snap_basic(**over):
    s = {"title": "Apron", "description": "d" * 600,
         "skus": [{"seller_sku": "A", "inventory": [{"quantity": 100}],
                   "sales_attributes": [{"name": "Saiz", "value_name": "M"}]}],
         "package_weight": {"unit": "KILOGRAM", "value": "0.12"},
         "package_dimensions": {"length": 20, "width": 15, "height": 3},
         "product_attributes": []}
    s.update(over)
    return s


def diag_of(snap, text="", **over):
    d = rd.diagnose(dict({"task_id": "t", "product_id": "p", "error_message": text,
                          "product_snapshot": snap}, **over))
    d["site"] = "MY"
    return d


class TestPlanContract(unittest.TestCase):
    def test_stock_plan(self):
        s = snap_basic()
        s["skus"][0]["inventory"] = [{"quantity": 9981384}]
        d = diag_of(s, "[12052055] must be between 0 and 999999")
        plan = rp.build_plan(d, snapshot=s)
        self.assertEqual(rp.validate(plan), [])
        self.assertIn("cap_stock", [o["op"] for o in plan["operations"]])
        self.assertEqual(plan["level"], 1)          # 默认 LEVEL 1
        self.assertEqual(plan["level_ceiling"], 3)  # K-0003 够格 LEVEL 3（在产线实测）
        self.assertTrue(plan["auto_publish_allowed"])
        self.assertIn("K-0003", plan["basis_knowledge"])

    def test_ops_from_whitelist_only(self):
        s = snap_basic()
        d = diag_of(s, "[12052055] must be between 0 and 999999")
        plan = rp.build_plan(d, snapshot=s)
        for o in plan["operations"]:
            self.assertIn(o["op"], rt.OPS)

    def test_expected_after_is_reproducible(self):
        """预期修改结果不是文案：拿 before 重放操作必须得到 after。"""
        s = snap_basic()
        s["skus"][0]["inventory"] = [{"quantity": 9981384}]
        d = diag_of(s, "[12052055] must be between 0 and 999999")
        plan = rp.build_plan(d, snapshot=s)
        op = [o for o in plan["operations"] if o["op"] == "cap_stock"][0]
        replay = copy.deepcopy(s)
        r = rt.OPS["cap_stock"](replay, {"site": "MY", "policy": rp.load_policy(),
                                         "evidence": None})
        self.assertEqual([c["after"] for c in r["changed"]],
                         [e["after"] for e in op["expected_after"]])

    def test_no_op_without_defect(self):
        """对着没病的地方不开刀：无缺陷快照 → 空操作计划。"""
        d = diag_of(snap_basic(), "[12052055] must be between 0 and 999999")
        plan = rp.build_plan(d, snapshot=snap_basic())
        self.assertEqual([o for o in plan["operations"] if o["op"] == "cap_stock"], [])


class TestWeightPlanScenarioC(unittest.TestCase):
    def test_no_evidence_no_op_and_escalation(self):
        s = snap_basic(package_weight={"unit": "KILOGRAM", "value": "0"})
        d = diag_of(s, "")
        plan = rp.build_plan(d, snapshot=s, evidence=None)
        self.assertNotIn("fill_weight_from_evidence", [o["op"] for o in plan["operations"]])
        self.assertIn("拒绝猜测", plan["escalation"]["reason"] + " ".join(
            str(x) for x in plan["escalation"].values()))
        self.assertTrue(plan["requires_human_approval"])

    def test_with_trusted_evidence_planned(self):
        s = snap_basic(package_weight={"unit": "KILOGRAM", "value": "0"})
        d = diag_of(s, "")
        plan = rp.build_plan(d, snapshot=s, evidence={
            "weight": {"value": 120, "unit": "g", "source": "detail_param_table"}})
        self.assertIn("fill_weight_from_evidence", [o["op"] for o in plan["operations"]])


class TestDomainModes(unittest.TestCase):
    def test_account_manual(self):
        d = diag_of(None, "[12052585] 您的存款金额不足。")
        plan = rp.build_plan(d, snapshot=None)
        self.assertEqual(plan["mode"], "manual_handoff")
        self.assertEqual(plan["level_ceiling"], 0)
        self.assertEqual(plan["operations"], [])
        self.assertTrue(plan["requires_human_approval"])

    def test_retry_mode_timeout(self):
        d = diag_of(None, "batchPublish timed out connecting")
        plan = rp.build_plan(d, snapshot=None)
        self.assertEqual(plan["mode"], "retry")
        self.assertEqual(plan["retry_policy"]["mode"], "verify_first")

    def test_compliance_capped_level1(self):
        d = diag_of(snap_basic(), "[12052153] 产品可变选项包含违禁词（自制）")
        plan = rp.build_plan(d, snapshot=snap_basic())
        self.assertLessEqual(plan["level_ceiling"], 1)
        self.assertTrue(plan["requires_human_approval"])


class TestValidateCLI(unittest.TestCase):
    def test_bad_plan_rejected(self):
        fd, p = tempfile.mkstemp(suffix=".json")
        import json
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"plan_id": "x"}, f)
        try:
            self.assertEqual(rp.main(["validate", "--file", p]), 1)
        finally:
            os.unlink(p)


if __name__ == "__main__":
    unittest.main()
