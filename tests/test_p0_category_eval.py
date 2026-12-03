#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P0 类目映射离线测试：三态语义、弃权优先级、评测口径、表内自检。

覆盖的四个坑（都是 12-02 改造时真踩到的）：
  1. 旧逻辑「命中即定」按 MAP 顺序取第一个 → 标题同时含「挂钩」和「收纳架」时结果
     由表顺序决定，等价掷骰子；现在必须弃权。
  2. 弃权必须真的返回 None，不能兜底猜一个（类目错放是违规，不是误差）。
  3. NOT_IN_TREE 优先级高于普通命中——已知无叶子的方向必须先弃权。
  4. 表内 ID 必须还在当前类目树里；原 `皂盒 → 600678` 的 600678 根本不存在。
"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "config"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import category_map as CM      # noqa: E402
import category_eval as CE     # noqa: E402


class TestSuggestStates(unittest.TestCase):
    def test_single_hit(self):
        r = CM.suggest_ex("加厚帆布围裙厨房防水")
        self.assertEqual(r["status"], CM.HIT)
        self.assertEqual(r["id"], "600427")

    def test_multi_category_abstains(self):
        """标题同时命中两个类目 → 必须弃权，且不给 id。"""
        r = CM.suggest_ex("免打孔壁挂式厨房挂钩新款多功能收纳架可挂铲子")
        self.assertEqual(r["status"], CM.AMBIGUOUS)
        self.assertIsNone(r["id"])
        self.assertGreaterEqual(len(r["candidates"]), 2)
        self.assertIn("不猜", r["reason"])

    def test_legacy_suggest_returns_none_on_abstain(self):
        """旧三元组接口在弃权时必须给 (None, None, None)，不许兜底。"""
        cid, name, kw = CM.suggest("免打孔壁挂式厨房挂钩新款多功能收纳架可挂铲子")
        self.assertIsNone(cid)
        self.assertIsNone(name)
        self.assertIsNone(kw)

    def test_miss_is_abstain(self):
        r = CM.suggest_ex("完全不相干的商品标题 abcdefg")
        self.assertEqual(r["status"], CM.MISS)
        self.assertIsNone(r["id"])

    def test_not_in_tree_beats_normal_hit(self):
        """已知无叶子优先于普通命中：这里同时有「桌椅脚套」和一个能命中的词。"""
        r = CM.suggest_ex("桌椅脚套 围裙")
        self.assertEqual(r["status"], CM.NOT_IN_TREE_HIT)
        self.assertIsNone(r["id"])

    def test_specific_keyword_not_stolen_by_generic(self):
        """「置物架」这类通用词不得抢走皂盒/挂钩的主营词。"""
        r = CM.suggest_ex("免打孔吸盘沥水香皂盒浴室多功能肥皂置物架")
        self.assertEqual(r["status"], CM.HIT)
        self.assertEqual(r["id"], "600447")

    def test_all_map_ids_in_tree(self):
        """表内自检：每条 ID 必须存在于当前类目树且 AVAILABLE。"""
        tree = CE.load_tree()
        if not tree:
            self.skipTest("无类目树快照")
        bad = CE.validate_map(tree)
        self.assertEqual([], bad, "映射表有无效 ID：%s" % bad)


class TestEvaluateMetrics(unittest.TestCase):
    def _gold(self, rows):
        d = tempfile.mkdtemp(prefix="tll_gold_")
        p = os.path.join(d, "gold.jsonl")
        with open(p, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        return p

    def test_error_rate_counts_only_confident_wrong(self):
        """弃权不进错误率分母之外的分子：错只算「给了建议且不符」。"""
        rows = [dict(id="1", title="加厚帆布围裙", category_id="600427", leaf="围裙"),
                dict(id="2", title="不相干标题 zzz", category_id="600427", leaf="围裙"),
                dict(id="3", title="免打孔挂钩多功能收纳架", category_id="600427", leaf="围裙")]
        m, details, _ = CE.evaluate(rows)
        self.assertEqual(m["n"], 3)
        self.assertEqual(m["correct"], 1)
        self.assertEqual(m["abstain"], 2)      # 1 个 miss + 1 个 ambiguous
        self.assertEqual(m["wrong"], 0)        # 弃权不算错
        self.assertEqual(m["error_rate"], 0.0)

    def test_wrong_when_confident_but_mismatched(self):
        rows = [dict(id="1", title="加厚帆布围裙", category_id="600999", leaf="别的类目")]
        m, _, _ = CE.evaluate(rows)
        self.assertEqual(m["wrong"], 1)
        self.assertEqual(m["error_rate"], 1.0)

    def test_name_only_bucket_is_separate(self):
        """名称一致但 ID 不同：既算错，也要单列，不许静默合并。"""
        rows = [dict(id="1", title="加厚帆布围裙", category_id="999999", leaf="围裙")]
        m, details, _ = CE.evaluate(rows)
        self.assertEqual(m["name_only"], 1)
        self.assertEqual(m["wrong"], 0)
        self.assertEqual(details[0]["verdict"], "name_only")

    def test_eval_cli_on_built_gold(self):
        """用仓库自带标注集跑一次，错误率必须 ≤ 门禁阈值。"""
        gold = os.path.join(ROOT, "evaluation", "category_gold.jsonl")
        if not os.path.exists(gold):
            self.skipTest("未生成 category_gold.jsonl")
        rc = CE.main(["--gate"])
        self.assertEqual(0, rc)


if __name__ == "__main__":
    unittest.main()
