# -*- coding: utf-8 -*-
"""Executor 合同测试：LEVEL 授权、幂等账本、重提前回查、超时不盲重发、冻结预算。
全部 MockErp（evaluation/mock_erp.py），零网络、零真实店铺。"""
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "evaluation"))
os.environ.setdefault("TT_TRACE_DIR", os.path.join(tempfile.gettempdir(), "tll_test_trace"))

import recovery_diagnose as rd  # noqa: E402
import recovery_planner as rp  # noqa: E402
import recovery_executor as rex  # noqa: E402
import tasklock  # noqa: E402
from mock_erp import MockErp, TimeoutError_  # noqa: E402

STOCK_FAIL = "[12052055] The SKU inventory quantity must be between 0 and 999999, inclusive."


def stock_snap(ttl="T1"):
    return {"_ttl_id": ttl, "title": "Apron", "description": "d" * 600,
            "skus": [{"seller_sku": "A", "inventory": [{"quantity": 9981384}],
                      "sales_attributes": [{"name": "Saiz", "value_name": "M"}]}],
            "package_weight": {"unit": "KILOGRAM", "value": "0.12"},
            "package_dimensions": {"length": 20, "width": 15, "height": 3},
            "product_attributes": [],
            "_publish_params": {"weight": 0.12, "dims": "20x15x3"}}


def pipeline(snap, text, evidence=None):
    d = rd.diagnose({"task_id": "t", "product_id": "p", "error_message": text,
                     "product_snapshot": snap})
    d["site"] = "MY"
    return d, rp.build_plan(d, snapshot=snap, evidence=evidence)


class ExecBase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="rex_")
        os.environ["TT_TASK_ID"] = "task_rex_%d" % os.getpid()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        os.environ.pop("TT_TASK_ID", None)

    def _plan3(self, snap, text=STOCK_FAIL, **over):
        d, plan = pipeline(snap, text)
        plan.update(over)
        return plan


class TestLevels(ExecBase):
    def test_default_level1_does_not_write(self):
        s = stock_snap()
        plan = self._plan3(s)
        r = rex.execute(plan, s, root=self.root)  # authorize None → plan.level=1
        self.assertTrue(r["ok"])
        self.assertEqual(r["final_status"], "awaiting_human_approval")
        self.assertFalse(os.path.exists(os.path.join(self.root, "ledger.jsonl")),
                         "LEVEL 1 不得产生任何写/账本")

    def test_level_above_ceiling_refused(self):
        s = stock_snap()
        d, plan = pipeline(s, "[12052585] 您的存款金额不足。")
        r = rex.execute(plan, s, authorize_level=2, root=self.root)
        self.assertFalse(r["ok"])
        self.assertEqual(r["stage"], "authorization")

    def test_level2_repairs_and_rechecks(self):
        s = stock_snap()
        plan = self._plan3(s)
        r = rex.execute(plan, s, authorize_level=2, root=self.root)
        self.assertEqual(r["verification_result"], "pass")
        self.assertEqual(r["final_status"], "repaired_awaiting_publish")
        after = json.load(open(r["snapshots"]["after"], encoding="utf-8"))
        self.assertEqual(after["skus"][0]["inventory"][0]["quantity"], 1000)
        # before/after 快照都必须落盘可追溯
        self.assertTrue(os.path.exists(r["snapshots"]["before"]))


class TestIdempotency(ExecBase):
    def test_second_run_skips_ledger(self):
        s = stock_snap()
        plan = self._plan3(s)
        r1 = rex.execute(plan, s, authorize_level=2, root=self.root)
        self.assertEqual(r1["operations"][0]["status"], "applied_verified")
        rows_before = open(os.path.join(self.root, "ledger.jsonl"),
                           encoding="utf-8").read().count("\n")
        r2 = rex.execute(plan, s, authorize_level=2, root=self.root)
        self.assertEqual(r2["operations"][0]["status"], "skip_idempotent")
        rows_after = open(os.path.join(self.root, "ledger.jsonl"),
                          encoding="utf-8").read().count("\n")
        self.assertEqual(rows_before, rows_after, "幂等重跑不得新增账本行")

    def test_frozen_after_max_attempts(self):
        s = stock_snap()
        plan = self._plan3(s)
        op = plan["operations"][0]
        key = "%s:%s" % (plan["plan_id"], op["op_id"])
        ledger = rex.Ledger(self.root)
        ledger.append({"operation_id": key, "plan_id": plan["plan_id"],
                       "op": op["op"], "attempts": 1, "status": "applied_unverified"})
        r = rex.execute(plan, s, authorize_level=2, root=self.root)
        self.assertEqual(r["operations"][0]["status"], "frozen")
        self.assertEqual(r["final_status"], "human_handoff")

    def test_concurrent_same_plan_locked(self):
        s = stock_snap()
        plan = self._plan3(s)
        lk = tasklock.acquire("recovery_" + plan["plan_id"])
        try:
            r = rex.execute(plan, s, authorize_level=2, root=self.root)
            self.assertEqual(r["stage"], "lock")
        finally:
            lk.release()


class TestResubmit(ExecBase):
    def _l3(self, script=None, snap=None):
        s = snap or stock_snap()
        plan = self._plan3(s)
        erp = MockErp()
        erp.add_item(plan.get("ttl_id") or s["_ttl_id"], s)
        if script:
            erp.script_for(s["_ttl_id"], **script)
        r = rex.execute(plan, s, authorize_level=3, adapter=erp, root=self.root)
        return r, erp

    def test_level3_success_path(self):
        r, erp = self._l3()
        self.assertEqual(r["final_status"], "on_sale")
        self.assertEqual([c for c in erp.calls if c[0] == "publish"], [("publish", "T1")])
        # 提交前必须回查过远端（幂等检查）
        first_query = next(i for i, c in enumerate(erp.calls) if c[0] == "query_state")
        first_pub = next(i for i, c in enumerate(erp.calls) if c[0] == "publish")
        self.assertLess(first_query, first_pub, "重提前必须先 query_state")

    def test_already_on_sale_skips(self):
        s = stock_snap()
        plan = self._plan3(s)
        erp = MockErp()
        erp.add_item("T1", s)
        erp.items["T1"]["created"] = True
        erp.items["T1"]["product_status"] = "ACTIVATE"
        r = rex.execute(plan, s, authorize_level=3, adapter=erp, root=self.root)
        self.assertEqual(r["final_status"], "already_on_sale")
        self.assertEqual([c for c in erp.calls if c[0] == "publish"], [])

    def test_initial_pending_skips_double_submit(self):
        s = stock_snap()
        plan = self._plan3(s)
        erp = MockErp()
        erp.add_item("T1", s)
        erp.items["T1"]["created"] = True
        erp.items["T1"]["product_status"] = "INITIAL"
        r = rex.execute(plan, s, authorize_level=3, adapter=erp, root=self.root)
        self.assertEqual(r["final_status"], "pending_review")
        self.assertEqual([c for c in erp.calls if c[0] == "publish"], [])

    def test_scenario_D_timeout_created_no_resend(self):
        """超时=结果未知：回查发现已创建 → 判 pending_review，绝不重发。"""
        r, erp = self._l3({"timeout": 1, "server_created": True})
        self.assertIn(r["final_status"], ("pending_review", "repaired_awaiting_publish"))
        self.assertEqual(len([c for c in erp.calls if c[0] == "publish"]), 1)
        self.assertIn("回查", r["reason"])

    def test_scenario_D_timeout_not_created_budget(self):
        """超时且回查无记录：本轮不盲重发（预算=1），转人工——防重复发布。"""
        r, erp = self._l3({"timeout": 1, "server_created": False})
        self.assertEqual(r["final_status"], "human_handoff")
        self.assertEqual(len([c for c in erp.calls if c[0] == "publish"]), 1)

    def test_retry_budget_on_second_execute(self):
        """第一次业务失败；第二次执行成功（真实重试预算内）；第三次已在售直接跳过。"""
        s = stock_snap()
        plan = self._plan3(s)
        erp = MockErp()
        erp.add_item("T1", s)
        erp.script_for("T1", fail_until=2)
        r1 = rex.execute(plan, s, authorize_level=3, adapter=erp, root=self.root)
        self.assertEqual(r1["final_status"], "publish_failed")
        r2 = rex.execute(plan, s, authorize_level=3, adapter=erp, root=self.root)
        self.assertEqual(r2["final_status"], "on_sale")
        self.assertEqual(len([c for c in erp.calls if c[0] == "publish"]), 2)
        r3 = rex.execute(plan, s, authorize_level=3, adapter=erp, root=self.root)
        self.assertEqual(r3["final_status"], "already_on_sale")
        self.assertEqual(len([c for c in erp.calls if c[0] == "publish"]), 2,
                         "已在售后第三次执行不得再 publish")

    def test_level3_blocked_when_recheck_fails(self):
        """提交前复检不过（此处模拟：mode 保留但本地修复被清空，快照缺陷仍在）
        → verification 闸拦截，绝不 publish。"""
        s = stock_snap()
        plan = self._plan3(s)
        plan["operations"] = []          # 缺陷留在快照上，recheck 必失败
        erp = MockErp()
        erp.add_item("T1", s)
        r = rex.execute(plan, s, authorize_level=3, adapter=erp, root=self.root)
        self.assertEqual(r["stage"], "verification")
        self.assertEqual(r["final_status"], "halted")
        self.assertEqual([c for c in erp.calls if c[0] == "publish"], [])

    def test_level3_requires_adapter(self):
        s = stock_snap()
        plan = self._plan3(s)
        r = rex.execute(plan, s, authorize_level=3, adapter=None, root=self.root)
        self.assertEqual(r["stage"], "adapter")


class TestNoBasis(ExecBase):
    def test_unlisted_basis_refused(self):
        s = stock_snap()
        plan = self._plan3(s)
        plan["operations"][0]["basis_knowledge"] = ["K-9999"]
        r = rex.execute(plan, s, authorize_level=2, root=self.root)
        self.assertEqual(r["stage"], "basis")

    def test_account_basis_refused_even_if_ops_present(self):
        s = stock_snap()
        plan = self._plan3(s)
        plan["operations"][0]["basis_knowledge"] = ["K-0005"]  # 保证金记录
        r = rex.execute(plan, s, authorize_level=2, root=self.root)
        self.assertEqual(r["stage"], "basis")
        self.assertIn("永久禁止", r["reason"])


class TestMockErpContract(unittest.TestCase):
    def test_timeout_raises_and_marks_created(self):
        erp = MockErp()
        erp.add_item("T9", {"skus": []})
        erp.script_for("T9", timeout=1, server_created=True)
        with self.assertRaises(TimeoutError_):
            erp.publish("T9")
        self.assertTrue(erp.query_state("T9")["exists"])

    def test_timeout_not_created(self):
        erp = MockErp()
        erp.add_item("T9", {"skus": []})
        erp.script_for("T9", timeout=1, server_created=False)
        with self.assertRaises(TimeoutError_):
            erp.publish("T9")
        self.assertFalse(erp.query_state("T9")["exists"])


if __name__ == "__main__":
    unittest.main()
