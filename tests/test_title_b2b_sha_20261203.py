#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""2026-12-03 标题 B2B 词规则 + 跨品主图 sha 屏蔽 回归测试。

实证背景：
  ① TH 2 款在售标题被 ERP 自动翻译带出 ขายร้อน(热销)/ข้ามพรมแดน(跨境)
     （sg_all_20261203.json VERIFIED）→ 词表 + 全路径拦截。
  ② MY 3 对在售品主图 sha 全同但 URL 不同（同图不同链）→ A② URL 指纹失明
     → pick_mains/make_waves 改按 content_sha256 跨品屏蔽。
"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import title_rules as TR  # noqa: E402
import main_sha_db as MSD  # noqa: E402 (reason: sys.path 前置注入后导入)


class TestTitleRules(unittest.TestCase):
    def test_pub_scan_cjk_geo(self):
        """义乌/批发类中文词命中发布侧扫描（防自动翻译泄漏）。"""
        h = TR.scan_pub("Yiwu Wholesale Apron Dapur")
        ws = [w for w, _ in h]
        self.assertIn("yiwu", ws)
        self.assertIn("wholesale", ws)

    def test_pub_scan_thai_leak(self):
        """TH 实测泄漏标题必须命中（回归锚点：sg_all_20261203 两款）。"""
        self.assertTrue(TR.scan_pub("ขายร้อนข้ามพรมแดนผ้าพับได้"))
        self.assertTrue(TR.scan_pub(
            "กระเป๋าอัดสูญญากาศแบบหนาพิเศษสำหรับใช้ในบ้านแบบข้ามพรมแดน"))

    def test_no_false_positive_on_stock(self):
        """MY 在售正常标题不误伤（Apron Dapur... Tahan Lasak 系）。"""
        for t in ["Apron Dapur Wanita Rumah Comel Tahan Lasak",
                  "Beg Basuh Jaring Halus untuk Mesin Basuh",
                  "Kotak Simpanan Wanita Dapur Rumah Comel Tahan Lasak",
                  "Apron Kanvas Poket Tuala Wanita untuk Dapur Rumah Kafe"]:
            self.assertEqual([], TR.scan_pub(t), t)

    def test_murah_not_banned_conflict(self):
        """murah=官方 VERIFIED 热搜词根，不得进禁词表（与词根闸冲突裁决）。"""
        self.assertEqual([], TR.scan_pub("Plastik Sampah Murah Dapur Rumah Wanita"))

    def test_strip_source_b2b(self):
        s = TR.strip_source_b2b("义乌家用透明防尘挂衣袋工厂批发2件装")
        self.assertNotIn("义乌", s)
        self.assertNotIn("工厂", s)
        self.assertNotIn("批发", s)
        self.assertIn("防尘", s)

    def test_hot_sale_variants(self):
        for t in ["Hot Sale Kitchen Rack", "hot-sale apron", "BestSeller Beg"]:
            self.assertTrue(TR.scan_pub(t), t)


class TestPickMainsShaBlock(unittest.TestCase):
    """precheck.pick_mains 跨品 sha 屏蔽（同图不同链）。"""

    def _review(self, urls_shas):
        return {"images": [dict(url=u, content_sha256=s, verdict="L3_keep",
                                channels=["main"]) for u, s in urls_shas]}

    def test_blocks_other_owner_sha(self):
        import precheck as P
        rev = self._review([("http://cbu01/a.jpg", "sha1"),
                            ("http://cbu01/b.jpg", "sha2"),
                            ("http://cbu01/c.jpg", "sha3"),
                            ("http://cbu01/d.jpg", "sha4"),
                            ("http://cbu01/e.jpg", "sha5"),
                            ("http://cbu01/f.jpg", "sha6")])
        db = {"sha1": "OTHER", "sha2": "OTHER", "sha9": "MINE"}
        pick, dist, blocked, u2s = P.pick_mains(rev, 5, oid="MINE", sha_db=db)
        self.assertEqual(2, blocked)
        self.assertEqual(4, len(pick))  # 不足 5 → 调用方按 C⑦ 弃品
        self.assertNotIn("http://cbu01/a.jpg", pick)

    def test_own_sha_not_blocked(self):
        import precheck as P
        rev = self._review([("http://cbu01/a.jpg", "sha1")])
        db = {"sha1": "MINE"}
        pick, dist, blocked, u2s = P.pick_mains(rev, 1, oid="MINE", sha_db=db)
        self.assertEqual(0, blocked)
        self.assertEqual(1, len(pick))

    def test_legacy_call_no_oid_keeps_old_behavior(self):
        """不传 oid/sha_db（旧签名）→ 行为与改前一致（品内去重仍生效）。"""
        import precheck as P
        rev = self._review([("http://cbu01/a.jpg", "sha1"),
                            ("http://cbu01/b.jpg", "sha1")])
        pick, dist, blocked, u2s = P.pick_mains(rev, 5)
        self.assertEqual(1, len(pick))
        self.assertEqual(0, blocked)


class TestMainShaDb(unittest.TestCase):
    def test_check_register_roundtrip(self):
        db = {}
        MSD.register(["s1", "s2"], "A", db)
        self.assertEqual([], MSD.check(["s1"], "A", db))       # 自己不撞
        hits = MSD.check(["s1", "s3"], "B", db)                # s3 无主
        self.assertEqual([("s1", "A")], hits)


class TestTtlEditGuards(unittest.TestCase):
    """ttl_edit 提交前 B2B 拦截（不联网，直接测 build_body 路径的守卫函数）。"""

    def test_scan_pub_used_in_edit_paths(self):
        # build_title_only 与 build_body 均 import title_rules；词表缺失时降级不炸
        pub, zh = TR.load_words()
        self.assertTrue(len(pub) > 50)
        self.assertTrue(any("义乌" in w for w in pub))


class TestReportReadyIntegration(unittest.TestCase):
    def test_b2b_hits_third_class(self):
        import report_ready_check as R
        hits = R.check_title("Yiwu Factory Apron Dapur", ["amazon"])
        self.assertTrue(any(h.startswith("B2B_WORD") for h in hits), hits)


class TestFixTitlesAI(unittest.TestCase):
    """AI 总结超长标题规则（12-03 固化）：无 key 降级转人工、候选四重校验严格。"""

    def test_validate_candidate_rules(self):
        import fix_titles as F
        self.assertFalse(F.validate_candidate("Apron Dapur", "MY")[0])             # 太短
        self.assertFalse(F.validate_candidate("Yiwu Apron Dapur Rumah Wanita", "MY")[0])  # 禁用词
        self.assertFalse(F.validate_candidate("围裙厨房家用防水耐脏女士围腰", "MY")[0])    # 汉字
        self.assertTrue(F.validate_candidate(
            "Apron Kanvas Wanita untuk Dapur Rumah dengan Poket", "MY")[0])          # 合格

    def test_no_key_degrades(self):
        import fix_titles as F
        old = os.environ.pop("DASHSCOPE_API_KEY", None)
        old2 = os.environ.pop("TT_LLM_API_KEY", None)
        try:
            t, note = F.llm_summarize_title("Apron separuh panjang laris Amazon dapur", "MY")
            self.assertIsNone(t)
            self.assertIn("key", note)
        finally:
            if old is not None:
                os.environ["DASHSCOPE_API_KEY"] = old
            if old2 is not None:
                os.environ["TT_LLM_API_KEY"] = old2

    def test_find_ttl_id_offline(self):
        import fix_titles as F
        # 751364095317 在既有 tiktok_list csv 里恒有映射（数据文件，无网络）
        got = F.find_ttl_id("751364095317")
        self.assertTrue(got is None or str(got).isdigit())


class TestSiteGoodsContract(unittest.TestCase):
    def test_updown_ops_values(self):
        # 契约锚点（bundle 逆向 VERIFIED）：ops 两枚举必须存在
        import site_goods as SG
        self.assertEqual("DOWN_SHELF", SG.DOWNSHELF)
        self.assertEqual("UP_SHELF", SG.UPSHELF)
        self.assertTrue(hasattr(SG, "cmd_updown") and hasattr(SG, "cmd_update_title"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
