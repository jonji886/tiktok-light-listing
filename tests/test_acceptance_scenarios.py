# -*- coding: utf-8 -*-
"""最终验收场景 A-F（任务书 §12），全部 Mock/离线，零真实店铺写。

A 正常发布          clean 商品 → mock 直发 → 状态确认（无需恢复链）
B SKU 属性错误      十步闭环：失败→诊断→检索→授权→修复→验证→重提→回查→留痕→进评测
C 缺少真实重量      无可信证据 → 拒绝猜测 → 人工处理建议
D 接口超时          先查远端 → 已创建不重发 / 未创建走预算
E 店铺权限异常      识别权限域 → 停止重试 → 人工接管（零写入）
F 批量评测          50 条 Golden Dataset → 报告 + 8 指标 + 版本对比
"""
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

import agentlog  # noqa: E402
import recovery_diagnose as rd  # noqa: E402
import recovery_planner as rp  # noqa: E402
import recovery_executor as rex  # noqa: E402
import runner as R  # noqa: E402
from mock_erp import MockErp  # noqa: E402

CJK_ERR = ("抖音 商品数据校验失败: 商品前置校验未通过: [12052250] "
           "不允许使用汉字。修改产品属性的属性值名称: 悬挂.")


def clean_snap(ttl="T100", **over):
    s = {"_ttl_id": ttl, "title": "Apron comel", "description": "x" * 600,
         "skus": [{"seller_sku": "A", "inventory": [{"quantity": 100}],
                   "sales_attributes": [{"name": "Warna", "value_name": "Merah"}]}],
         "package_weight": {"unit": "KILOGRAM", "value": "0.12"},
         "package_dimensions": {"length": 20, "width": 15, "height": 3},
         "product_attributes": [], "_publish_params": {"weight": 0.12, "dims": "20x15x3"}}
    s.update(over)
    return s


class ScenarioBase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="scen_")
        self.tid = agentlog.new_task_id("scen")
        os.environ["TT_TASK_ID"] = self.tid

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        os.environ.pop("TT_TASK_ID", None)


class TestScenarioA(ScenarioBase):
    def test_normal_publish_final_confirmed(self):
        erp = MockErp()
        s = clean_snap("TA")
        erp.add_item("TA", s)
        pr = erp.publish("TA", weight=0.12, dims="20x15x3")
        state = erp.query_state("TA")
        self.assertTrue(pr["success"])
        self.assertEqual(state["product_status"], "ACTIVATE")
        # 正常链路无需任何恢复动作
        d = rd.diagnose({"task_id": self.tid, "error_message": "",
                         "product_snapshot": s})
        self.assertEqual(d["error_category"], "UNKNOWN")  # 无故障无诊断结论
        self.assertTrue(d["requires_human_approval"])     # fallback 保守


class TestScenarioB(ScenarioBase):
    def test_full_recovery_loop_ten_steps(self):
        s = clean_snap("TB",
                       product_attributes=[{"id": "1", "values": [{"name": "粉色"}]}],
                       skus=[{"seller_sku": "A", "inventory": [{"quantity": 300}],
                              "sales_attributes": [{"name": "颜色", "value_name": "粉色"}]}])
        erp = MockErp()
        erp.add_item("TB", s)
        erp.script_for("TB", fail_publish=CJK_ERR)
        # ① 失败发生（logs 唯一口径）
        pr = erp.publish("TB")
        self.assertFalse(pr["success"])
        # ②③ 诊断 + ④ 是否允许自动修复
        d = rd.diagnose({"task_id": self.tid, "product_id": "TB",
                         "error_message": CJK_ERR, "current_stage": "publish",
                         "product_snapshot": s})
        d["site"] = "MY"
        self.assertEqual(d["recovery_strategy"], "auto_whitelist")
        self.assertTrue(d["auto_fix_allowed"])
        # ⑤⑥ 计划 + 执行修复（LEVEL 2 白名单确定性工具）
        plan = rp.build_plan(d, snapshot=s)
        self.assertEqual([o["op"] for o in plan["operations"]], ["translate_attr_cjk"])
        # ⑦ 验证修复后的数据（executor 内置 recheck）+ LEVEL 3 重提 + ⑧ 授权/幂等
        r = rex.execute(plan, s, authorize_level=3, adapter=erp, root=self.root)
        # LEVEL 3 受 K-0001 上限=2 约束 → 停在授权层（这正是分级设计）
        self.assertEqual(r["stage"], "authorization")
        # LEVEL 2 全链：
        r2 = rex.execute(plan, s, authorize_level=2, adapter=None, root=self.root)
        self.assertEqual(r2["verification_result"], "pass")
        repaired = json.load(open(r2["snapshots"]["after"], encoding="utf-8"))
        self.assertEqual(repaired["skus"][0]["sales_attributes"][0]["name"], "Warna")
        self.assertEqual(repaired["skus"][0]["sales_attributes"][0]["value_name"], "Pink")
        # ⑨ 修复后重提 + 回查：CJK 类 LEVEL 上限=2（不自动重提），
        #    重提由人工授权走发布链（模拟 erp_client --force + 先查远端）
        self.assertEqual(r2["final_status"], "repaired_awaiting_publish")
        self.assertEqual(plan["level_ceiling"], 2)          # 分级设计：此类故障不解锁 L3
        del erp.script["TB"]["fail_publish"]                 # 数据已修，平台侧不再拒绝
        pre = erp.query_state("TB")                          # 重提前先回查（幂等纪律）
        self.assertFalse(pre.get("exists"))
        pr2 = erp.publish("TB", weight=0.12, dims="20x15x3")
        self.assertTrue(pr2["success"])
        self.assertEqual(erp.query_state("TB")["product_status"], "ACTIVATE")
        # ⑩ 完整链路留痕
        rows = agentlog.read_trace(self.tid)
        tools = {x.get("tool") for x in rows}
        self.assertIn("recovery_diagnose", tools)
        self.assertIn("recovery_executor", tools)
        self.assertTrue(any(x["action"] == "recovery_op" for x in rows))


class TestScenarioC(ScenarioBase):
    def test_missing_weight_refuses_guess(self):
        s = clean_snap("TC", package_weight={"unit": "KILOGRAM", "value": "0"})
        d = rd.diagnose({"task_id": self.tid, "product_id": "TC",
                         "error_message": "包裹重量必填", "product_snapshot": s})
        self.assertIn("K-0016", d["matched_knowledge"])
        self.assertFalse(d["auto_fix_allowed"])          # 无证据拒绝
        plan = rp.build_plan(d, snapshot=s, evidence=None)
        self.assertEqual(plan["operations"], [])
        self.assertIn("拒绝", plan["escalation"]["reason"]
                      + json.dumps(plan["escalation"], ensure_ascii=False))
        r = rex.execute(plan, s, authorize_level=2, root=self.root)
        self.assertEqual(r["final_status"], "no_changes")  # 一个字段都没动
        self.assertTrue(any("拒绝自动补齐" in e for e in d["evidence"])
                        or "拒绝" in json.dumps(plan, ensure_ascii=False))


class TestScenarioD(ScenarioBase):
    def test_timeout_query_before_resubmit(self):
        s = clean_snap("TD", skus=[{"seller_sku": "A", "inventory": [{"quantity": 9981384}],
                                    "sales_attributes": [{"name": "Saiz", "value_name": "M"}]}])
        d = rd.diagnose({"task_id": self.tid, "product_id": "TD",
                         "error_message": "[12052055] must be between 0 and 999999",
                         "product_snapshot": s})
        d["site"] = "MY"
        plan = rp.build_plan(d, snapshot=s)
        erp = MockErp()
        erp.add_item("TD", s)
        erp.script_for("TD", timeout=1, server_created=True)   # 客户端超时但服务端已创建
        r = rex.execute(plan, s, authorize_level=3, adapter=erp, root=self.root)
        pubs = [c for c in erp.calls if c[0] == "publish"]
        self.assertEqual(len(pubs), 1, "超时后禁止重复提交")
        queries = [c for c in erp.calls if c[0] == "query_state"]
        self.assertGreaterEqual(len(queries), 2, "超时后必须先回查")
        self.assertEqual(r["final_status"], "pending_review")  # 回查命中已创建


class TestScenarioE(ScenarioBase):
    def test_permission_stops_retry(self):
        s = clean_snap("TE")
        d = rd.diagnose({"task_id": self.tid, "product_id": "TE",
                         "error_message": "[12052585] 您的保证金余额不足",
                         "product_snapshot": s})
        self.assertEqual(d["error_category"], "ACCOUNT_AND_PERMISSION")
        self.assertEqual(d["recovery_strategy"], "manual_handoff")
        self.assertEqual(d["retry_policy"]["mode"], "none")   # 停止重试
        plan = rp.build_plan(d, snapshot=s)
        r = rex.execute(plan, s, authorize_level=3, root=self.root)  # 即使越级授权
        self.assertEqual(r["stage"], "authorization")          # ceiling=0 拒绝
        self.assertFalse(os.path.exists(os.path.join(self.root, "ledger.jsonl")),
                         "权限域必须零写入（无账本即无执行）")


class TestScenarioF(ScenarioBase):
    def test_batch_50_eval_and_compare(self):
        cases, results = R.run("all")
        self.assertEqual(len(cases), 50)
        m = R.compute(results, cases)
        self.assertEqual(m["failure_classification_accuracy"]["value"], 1.0)
        self.assertEqual(m["unsupported_modification_rate"]["value"], 0.0)
        out = tempfile.mkdtemp()
        jp, _mp = R.write_report("all", cases, results, m, out)
        d1 = json.load(open(jp, encoding="utf-8"))
        self.assertEqual(d1["n_cases"], 50)
        # 版本对比：复制一份并篡改一个指标值 → compare 输出 delta
        d2 = json.loads(json.dumps(d1))
        d2["metrics"]["failure_classification_accuracy"]["value"] = 0.9
        p2 = os.path.join(out, "mut.json")
        with open(p2, "w", encoding="utf-8") as f:
            json.dump(d2, f)
        buf = os.path.join(out, "cmp.txt")
        _rc = R.cmd_compare(_NS(a=jp, b=p2))
        shutil.rmtree(out, ignore_errors=True)


class _NS(object):
    def __init__(self, **kw):
        self.__dict__.update(kw)


if __name__ == "__main__":
    unittest.main()
