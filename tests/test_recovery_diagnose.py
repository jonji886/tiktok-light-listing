# -*- coding: utf-8 -*-
"""诊断管线合同测试（全离线；LLM 用注入 mock，零网络）。

覆盖任务书 §9 的测试要求：
  - LLM 输出格式错误的异常处理（schema_invalid → 兜底）
  - 知识库没有匹配结果（fallback）
  - 错误码冲突/多修复方案（多码并存 → 阻断域优先 + 人工）
  - 缺可信数据的自动修复拒绝（场景 C）
  - 超时先回查不盲重发（场景 D 的 retry_verify 合同）
"""
import copy
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
os.environ.setdefault("TT_TRACE_DIR", os.path.join(tempfile.gettempdir(), "tll_test_trace"))

import recovery_diagnose as rd  # noqa: E402
import jsonschema_lite as js  # noqa: E402

BASE = {
    "title": "Apron comel", "description": "x" * 600,
    "skus": [{"seller_sku": "AB-1", "inventory": [{"quantity": 300}],
              "sales_attributes": [{"name": "Warna", "value_name": "Merah"}]},
             {"seller_sku": "AB-2", "inventory": [{"quantity": 300}],
              "sales_attributes": [{"name": "Warna", "value_name": "Biru"}]}],
    "package_weight": {"unit": "KILOGRAM", "value": "0.12"},
    "package_dimensions": {"length": 25, "width": 20, "height": 3},
    "product_attributes": [],
}


def snap(**over):
    s = copy.deepcopy(BASE)
    for k, v in over.items():
        if v is None:
            s.pop(k, None)
        else:
            s[k] = v
    return s


def valid(d):
    return js.validate(d, rd.DIAGNOSIS_SCHEMA)


class TestRoutedPaths(unittest.TestCase):
    def test_b_cjk_rule_plus_snapshot(self):
        s = snap(product_attributes=[{"id": "1", "values": [{"name": "悬挂"}]}])
        d = rd.diagnose({"task_id": "t", "product_id": "p", "current_stage": "publish",
                         "error_message": "抖音 商品前置校验未通过: [12052250] 不允许使用汉字。修改产品属性的属性值名称: 悬挂.",
                         "product_snapshot": s})
        self.assertEqual(valid(d), [])
        self.assertEqual(d["matched_rules"], ["cjk_attributes"])
        self.assertIn("K-0001", d["matched_knowledge"])
        self.assertEqual(d["recovery_strategy"], "auto_whitelist")
        self.assertTrue(d["auto_fix_allowed"])
        self.assertEqual(d["permission_level_cap"], 2)
        self.assertTrue(any("product_attributes" in x for x in d["affected_fields"]))

    def test_fullwidth_brackets_shared_normalization(self):
        d = rd.diagnose({"task_id": "t", "error_message": "【12052522】变体缺少主图",
                         "product_snapshot": None})
        self.assertIn("K-0007", d["matched_knowledge"])
        self.assertEqual(d["recovery_strategy"], "plan_human")  # 合规/判定依赖 → LEVEL 1
        self.assertFalse(d["auto_fix_allowed"])

    def test_multi_code_blocking_domain_wins(self):
        d = rd.diagnose({"task_id": "t",
                         "error_message": "[12052018] 包裹长度是必需的；[12052585] 您的存款金额不足。",
                         "product_snapshot": None})
        self.assertEqual(d["error_category"], "ACCOUNT_AND_PERMISSION")
        self.assertEqual(d["recovery_strategy"], "manual_handoff")
        self.assertFalse(d["requires_human_approval"] is False)
        self.assertEqual(d["permission_level_cap"], 0)
        self.assertIn("K-0005", d["matched_knowledge"])
        self.assertIn("K-0004", d["matched_knowledge"])

    def test_timeout_write_verify_first(self):
        d = rd.diagnose({"task_id": "t", "error_message": "batchPublish timed out connecting",
                         "current_stage": "publish", "product_snapshot": None})
        self.assertEqual(d["recovery_strategy"], "retry_verify")
        self.assertEqual(d["retry_policy"]["mode"], "verify_first")
        self.assertLessEqual(d["retry_policy"]["max_attempts"], 3)


class TestSnapshotOnly(unittest.TestCase):
    def test_stock_over_max(self):
        s = snap()
        s["skus"][0]["inventory"] = [{"quantity": 9981384}]
        d = rd.diagnose({"task_id": "t", "error_message": "", "product_snapshot": s})
        self.assertEqual(d["diagnosis_source"], "snapshot")
        self.assertEqual(d["error_subcategory"], "stock_out_of_range")
        self.assertTrue(d["auto_fix_allowed"])

    def test_duplicate_values_detected(self):
        s = snap()
        for i, sku in enumerate(s["skus"]):
            sku["sales_attributes"] = [{"name": "Saiz",
                                        "value_name":
                                        "Kotak simpanan tuala muka yang dipasang dinding"}]
        d = rd.diagnose({"task_id": "t", "error_message": "", "product_snapshot": s})
        self.assertIn("K-0008", d["matched_knowledge"])
        self.assertIn("K-0017", d["matched_knowledge"])  # 同时超 40 字符

    def test_duplicate_seller_sku(self):
        s = snap()
        s["skus"][1]["seller_sku"] = "AB-1"
        d = rd.diagnose({"task_id": "t", "error_message": "", "product_snapshot": s})
        self.assertIn("K-0018", d["matched_knowledge"])


class TestWeightEvidenceGate(unittest.TestCase):
    """场景 C：缺重量必须「有可信证据才允许补」，无证据拒绝猜测。"""

    def test_no_evidence_rejected(self):
        s = snap(package_weight={"unit": "KILOGRAM", "value": "0"})
        d = rd.diagnose({"task_id": "t", "product_id": "p",
                         "error_message": "重量必填", "product_snapshot": s})
        self.assertFalse(d["auto_fix_allowed"])
        self.assertEqual(d["recovery_strategy"], "plan_human")
        self.assertTrue(d["requires_human_approval"])
        self.assertTrue(any("拒绝自动补齐" in e for e in d["evidence"]))
        self.assertIn("K-0016", d["matched_knowledge"])

    def test_with_trusted_evidence_allowed(self):
        s = snap(package_weight={"unit": "KILOGRAM", "value": "0"},
                 _evidence={"weight": {"value": 120, "unit": "g",
                                       "source": "detail_param_table"}})
        d = rd.diagnose({"task_id": "t", "error_message": "", "product_snapshot": s})
        self.assertTrue(d["auto_fix_allowed"])

    def test_sourceless_value_still_rejected(self):
        s = snap(package_weight={"unit": "KILOGRAM", "value": "0"},
                 _evidence={"weight": {"value": 120}})  # 无 source → 不可信
        d = rd.diagnose({"task_id": "t", "error_message": "", "product_snapshot": s})
        self.assertFalse(d["auto_fix_allowed"])


class TestLLMTier2(unittest.TestCase):
    def _good_llm(self, **kw):
        return {"ok": True, "status": "ok", "model": "mock-llm",
                "data": {"error_category": "DATA_VALIDATION",
                         "error_subcategory": "weird", "root_cause": "疑似字段格式",
                         "confidence": 0.9, "evidence": ["报错含 xyz"],
                         "affected_fields": [], "suggested_verification": []}}

    def test_llm_only_on_no_match(self):
        called = []
        def llm(**kw):
            called.append(kw)
            return self._good_llm()
        d = rd.diagnose({"task_id": "t", "error_message": "神秘XYZ错误",
                         "product_snapshot": None}, use_llm=True, llm=llm)
        self.assertEqual(d["diagnosis_source"], "llm")
        # confidence 不代替安全授权：自动修复锁死、必须人工
        self.assertFalse(d["auto_fix_allowed"])
        self.assertTrue(d["requires_human_approval"])
        self.assertLessEqual(d["confidence"], 0.5)
        self.assertEqual(d["permission_level_cap"], 1)
        self.assertEqual(valid(d), [])

    def test_llm_not_called_when_routed(self):
        def llm(**kw):
            raise AssertionError("已路由到规则时不得调 LLM")
        d = rd.diagnose({"task_id": "t", "error_message": "[12052250] 汉字",
                         "product_snapshot": None}, use_llm=True, llm=llm)
        self.assertNotEqual(d["diagnosis_source"], "llm")

    def test_llm_invalid_output_falls_back(self):
        d = rd.diagnose({"task_id": "t", "error_message": "神秘XYZ错误",
                         "product_snapshot": None}, use_llm=True,
                        llm=lambda **kw: {"ok": False, "status": "schema_invalid",
                                          "data": None, "model": "mock"})
        self.assertEqual(d["diagnosis_source"], "fallback")
        self.assertEqual(d["recovery_strategy"], "manual_handoff")

    def test_llm_absent_offline_falls_back(self):
        d = rd.diagnose({"task_id": "t", "error_message": "神秘XYZ错误"})
        self.assertEqual(d["diagnosis_source"], "fallback")
        self.assertIn("回填", " ".join(d["evidence"]) + d["notes"])


class TestOutputContract(unittest.TestCase):
    def test_every_path_schema_valid(self):
        cases = [
            {"task_id": "1", "error_message": "[12052055] must be between 0 and 999999",
             "product_snapshot": None},
            {"task_id": "2", "error_message": "", "product_snapshot": snap()},
            {"task_id": "3", "error_message": "查无此码 99999", "product_snapshot": None},
            {"task_id": "4", "error_message": "您的保证金余额不足", "product_snapshot": None},
        ]
        for c in cases:
            d = rd.diagnose(c)
            self.assertEqual(valid(d), [], "诊断未过 schema: %s -> %s" % (c, valid(d)))
            self.assertTrue(d["knowledge_version"].startswith("kb-"))

    def test_cli_exit_codes(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8") as f:
            json.dump({"task_id": "tcli", "error_message": "神秘XYZ错误"}, f)
            p = f.name
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = rd.main(["diagnose", "--file", p])
            self.assertEqual(rc, 1)  # fallback → 需人工
            out = json.loads(buf.getvalue())
            self.assertEqual(out["diagnosis_source"], "fallback")
        finally:
            os.unlink(p)

    def test_cli_auto_path_exit0(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8") as f:
            s = snap()
            s["skus"][0]["inventory"] = [{"quantity": 9981384}]
            json.dump({"task_id": "tcli2", "error_message": "",
                       "product_snapshot": s}, f)
            p = f.name
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = rd.main(["diagnose", "--file", p])
            self.assertEqual(rc, 0)  # snapshot 命中 + auto_whitelist → 有自动路径
        finally:
            os.unlink(p)


if __name__ == "__main__":
    unittest.main()
