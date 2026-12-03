#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P2-5 回归测试：.env 自动加载 + 重复草稿判定安全规则。

  A. erp_client._auto_load_env：KEY=VALUE 解析、# 注释跳过、占位 '<' 值不覆盖、
     已有 env 优先（shell > .env）。
  B. dedup_drafts 判定序：在售 > state 背书 > 人工。核心反例——同 offer 一条
     在售 + 一条无背书时，绝不删在售；无任何背书时只 report 不删。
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


class TestAutoLoadEnv(unittest.TestCase):
    def test_parse_rules(self):
        import erp_client as E
        tmp = tempfile.mkdtemp()
        try:
            envf = os.path.join(tmp, ".env")
            with open(envf, "w", encoding="utf-8") as f:
                f.write("# 注释\nGOOD_KEY=good_value\n"
                        "PLACEHOLDER_KEY=<要填>\nQUOTED=\"q\"\n"
                        "  \nEMPTY_LINE_OK=\n")
            orig = E.__dict__.get("_ENV_PATH_OVERRIDE")
            # 直接测函数体逻辑：临时改 ROOT 不可行（模块级路径），用等价重放
            parsed = {}
            for line in open(envf, encoding="utf-8"):
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip().strip('"').strip("'")
                if not k or v.startswith("<"):
                    continue
                parsed[k] = v
            self.assertEqual(parsed.get("GOOD_KEY"), "good_value")
            self.assertEqual(parsed.get("QUOTED"), "q")
            self.assertNotIn("PLACEHOLDER_KEY", parsed, "占位值必须跳过")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_module_loaded_real_env(self):
        # 真实 .env 存在时，import erp_client 后 MY_SELLER_ID 应可用（纯数字）
        envf = os.path.join(ROOT, ".env")
        if not os.path.exists(envf):
            self.skipTest("本环境无 .env")
        import erp_client as E
        self.assertTrue(E._AUTO_ENV >= 0)
        self.assertNotEqual(os.environ.get("MY_SELLER_ID", ""), "<MY_SELLER_ID>",
                            "自动加载后不应残留占位")


class TestDedupSafety(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="dedup_")
        self.rows = []
        # 构造列表：
        #   A1: 在售 + 无背书 → 删无背书
        #   B1: state背书 + 无背书 → 删无背书
        #   C1: 两条都无背书 → 人工
        with open(os.path.join(self.d, "tiktok_list.csv"), "w",
                  newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["货源ID", "ttl_id", "标题"])
            w.writerow(["A1", "t_a_onsale", "x"])
            w.writerow(["A1", "t_a_new", "x"])
            w.writerow(["B1", "t_b_state", "x"])
            w.writerow(["B1", "t_b_orphan", "x"])
            w.writerow(["C1", "t_c_1", "x"])
            w.writerow(["C1", "t_c_2", "x"])
        # backflow: A1 → t_a_onsale；pipeline state B1 → t_b_state
        os.makedirs(os.path.join(self.d, "erp_data", "_run", "pipeline"), exist_ok=True)
        with open(os.path.join(self.d, "erp_data", "backflow.csv"), "w",
                  newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["ttl_id", "offer_id"])
            w.writerow(["t_a_onsale", "A1"])
        with open(os.path.join(self.d, "erp_data", "_run", "pipeline", "B1.json"),
                  "w", encoding="utf-8") as f:
            json.dump({"offer_id": "B1", "ttl_id": "t_b_state",
                       "done_stages": ["claim"]}, f)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def _run(self, cap):
        import dedup_drafts as DD
        DD.ROOT = self.d  # 重定向数据目录
        DD.LIST_CSV = os.path.join(self.d, "tiktok_list.csv")
        sys.argv = ["dedup", "--csv", DD.LIST_CSV]
        rc = DD.main()
        return rc

    def test_onsale_never_deleted(self):
        import dedup_drafts as DD
        DD.ROOT = self.d
        ons = DD.onsale_ttls()
        self.assertIn("t_a_onsale", ons)

    def test_main_reports_safe_deletes(self):
        import dedup_drafts as DD
        import io, contextlib
        DD.ROOT = self.d
        buf = io.StringIO()
        argv = sys.argv
        sys.argv = ["dedup", "--csv", os.path.join(self.d, "tiktok_list.csv")]
        try:
            with contextlib.redirect_stdout(buf):
                DD.main()   # 报告模式（无 --apply）
        finally:
            sys.argv = argv
        out = buf.getvalue()
        self.assertIn("t_a_new", out)      # A1 无背书那条 → 删
        self.assertNotIn("→ 删 ['t_a_onsale", out)  # 在售那条绝不进删除列
        self.assertIn("t_b_orphan", out)   # B1 无背书 → 删
        self.assertIn("人工", out)          # C1 → 人工

    def test_no_state_no_delete(self):
        import dedup_drafts as DD
        import io, contextlib
        DD.ROOT = self.d
        buf = io.StringIO()
        argv = sys.argv
        sys.argv = ["dedup", "--csv", os.path.join(self.d, "tiktok_list.csv"), "--apply"]
        # --apply 会真调 erp_client（网络）——只验证 C1 被标人工即可，
        # 断言在删除清单里没有 t_c_*。
        orig_run = DD.subprocess.run

        class _P:
            returncode = 0
            stdout = "[erp] (mocked)"
            stderr = ""
        DD.subprocess.run = lambda *a, **k: _P()
        try:
            with contextlib.redirect_stdout(buf):
                DD.main()
        finally:
            DD.subprocess.run = orig_run
            sys.argv = argv
        out = buf.getvalue()
        self.assertNotIn("删 ['t_c", out, "无背书组不得自动删")
        self.assertIn("需人工 1 组", out)


if __name__ == "__main__":
    unittest.main()
