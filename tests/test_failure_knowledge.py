# -*- coding: utf-8 -*-
"""知识库离线测试：schema/对账、三级检索优先级、UNVERIFIED 降级、过期识别。"""
import datetime
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import failure_knowledge as fk  # noqa: E402

RECS = fk.load()


class TestIntegrity(unittest.TestCase):
    def test_check_passes(self):
        self.assertEqual(fk.check(), [], "schema/规则对账必须全绿")

    def test_ids_unique_and_categorized(self):
        ids = [r["knowledge_id"] for r in RECS]
        self.assertEqual(len(ids), len(set(ids)))
        for r in RECS:
            self.assertIn(r["error_category"], fk.CATEGORIES)

    def test_every_rule_has_knowledge(self):
        rules = json.load(open(os.path.join(ROOT, "config", "failure_rules.json"),
                               encoding="utf-8"))["rules"]
        kb_rules = {r.get("rule_id") for r in RECS}
        for rule in rules:
            self.assertIn(rule["id"], kb_rules, "规则 %s 缺知识记录" % rule["id"])

    def test_no_infinite_retry_policy(self):
        for r in RECS:
            rp = r["retry_policy"]
            if rp["mode"] != "none":
                self.assertGreaterEqual(rp["max_attempts"], 1, r["knowledge_id"])
            self.assertLessEqual(rp["max_attempts"], 5, "重试上限失控 " + r["knowledge_id"])

    def test_version_hash_stable(self):
        v1, v2 = fk.version(), fk.version()
        self.assertEqual(v1, v2)
        self.assertTrue(v1.startswith("kb-") and len(v1) == 15)


class TestSearch(unittest.TestCase):
    def test_exact_code(self):
        got = fk.lookup_code("12052055")
        self.assertEqual([r["knowledge_id"] for r in got], ["K-0003"])

    def test_text_embedded_code_routes(self):
        hits = fk.match_text("商品前置校验未通过：［12052250］不需要")
        # 全角码在归一化后被 CODE_RE 命中（与 failure_router 同口径）
        self.assertTrue(any(r["knowledge_id"] == "K-0001" for r, _s, _w in hits))

    def test_keyword_hit_and_why(self):
        hits = fk.match_text("主图上传失败：TikTok商店 上传图片失败: 参数无效")
        self.assertEqual(hits[0][0]["knowledge_id"], "K-0009")
        self.assertIn("kw:", hits[0][2])

    def test_priority_exact_over_keyword(self):
        r = fk.search("库存必须在0至999999之间 顺便提一句 保证金不足", error_code="12052055")
        self.assertEqual(r["best"]["knowledge_id"], "K-0003")

    def test_no_match_returns_none(self):
        r = fk.search("完全没见过 abc 123")
        self.assertIsNone(r["best"])


class TestSafetySemantics(unittest.TestCase):
    def test_unverified_never_auto_fix(self):
        for r in RECS:
            if r["verification_status"] != "VERIFIED":
                self.assertFalse(fk.effective_auto_fix(r), r["knowledge_id"])

    def test_account_category_banned_from_auto_fix(self):
        for r in RECS:
            if r["error_category"] == "ACCOUNT_AND_PERMISSION":
                self.assertFalse(fk.effective_auto_fix(r), r["knowledge_id"])

    def test_auto_fix_set_matches_expectation(self):
        af = {r["knowledge_id"] for r in RECS if fk.effective_auto_fix(r)}
        # 首批允许自动修复的确定集合（新增必须走人工审核+测试）
        self.assertTrue({"K-0001", "K-0003", "K-0008", "K-0015", "K-0016",
                         "K-0017", "K-0018"} <= af)
        self.assertFalse({"K-0002", "K-0005", "K-0012", "K-0024"} & af)


class TestStale(unittest.TestCase):
    def _tmp_kb(self, records):
        fd, p = tempfile.mkstemp(suffix=".jsonl")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        return p

    def test_old_verified_flagged(self):
        rec = dict(RECS[0])
        rec["source"] = dict(rec["source"], last_verified_at="2025-01-01")
        p = self._tmp_kb([rec])
        try:
            got = fk.stale(fk.load(p), days=120, today=datetime.date(2026, 11, 30))
            self.assertEqual([x[0] for x in got], [rec["knowledge_id"]])
        finally:
            os.unlink(p)

    def test_fresh_verified_not_flagged(self):
        rec = dict(RECS[0])
        rec["source"] = dict(rec["source"], last_verified_at="2026-11-20")
        p = self._tmp_kb([rec])
        try:
            self.assertEqual(fk.stale(fk.load(p), days=120,
                                      today=datetime.date(2026, 11, 30)), [])
        finally:
            os.unlink(p)

    def test_real_kb_not_stale_yet(self):
        self.assertEqual(fk.stale(), [], "当前知识全部近 120 天内核实")


class TestSchemaRejectsBadRecords(unittest.TestCase):
    def _check_one(self, mutate):
        rec = dict(json.loads(json.dumps(RECS[0])))
        mutate(rec)
        p = tempfile.mktemp(suffix=".jsonl")
        rules = os.path.join(ROOT, "config", "failure_rules.json")
        with open(p, "w", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        try:
            return fk.check(path=p, rules_path=rules)
        finally:
            os.unlink(p)

    def test_account_auto_fix_rejected(self):
        errs = self._check_one(lambda r: r.update(
            error_category="ACCOUNT_AND_PERMISSION", auto_fix_allowed=True,
            fix_operations=["cap_stock"]))
        self.assertTrue(any("禁止 auto_fix" in e for e in errs))

    def test_unknown_category_rejected(self):
        errs = self._check_one(lambda r: r.update(error_category="FOO"))
        self.assertTrue(any("非法" in e for e in errs))

    def test_unverified_auto_fix_rejected(self):
        errs = self._check_one(lambda r: r.update(verification_status="UNVERIFIED",
                                                  auto_fix_allowed=True,
                                                  fix_operations=["cap_stock"]))
        self.assertTrue(any("非 VERIFIED" in e for e in errs))

    def test_bad_retry_mode_rejected(self):
        errs = self._check_one(lambda r: r.update(retry_policy={"mode": "forever",
                                                                "max_attempts": 99}))
        self.assertTrue(any("retry_policy.mode" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
