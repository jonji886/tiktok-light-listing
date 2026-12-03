#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_available 回归测试（2026-12-03）。

事故背景：12-02 category_map 三态改造时误删 check_available，precheck.py 仍调用，
导致铺货批 20261203_my20 六波中五波 AttributeError 崩溃、只过闸 1 品。
本文件锁住三件事：
  1. 函数必须存在且签名兼容（precheck 用 CM.check_available(cid) 单参调用）；
  2. 权限判定语义：AVAILABLE 过 / 非 AVAILABLE 拒 / 非叶子拒 / 不在树拒 / 树坏拒；
  3. MAP 表内全部 ID 在真实类目树里可核（不允许再出现 600678 这种幽灵 ID 且静默通过）。
"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "config"))

import category_map as CM  # noqa: E402

TREE_PATH = os.path.join(ROOT, "erp_data", "case_category_tree.json")


def _tree(nodes):
    return {"data": nodes, "success": True}


def _leaf(cid, statuses, name="测试叶"):
    return {"categoryId": cid, "isLeaf": True, "fullName": name,
            "permissionStatuses": statuses, "children": []}


class TestCheckAvailableSemantics(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "tree.json")

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, obj):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)

    def test_function_exists(self):
        # 事故直接原因：函数被删。存在性本身就是回归点。
        self.assertTrue(callable(getattr(CM, "check_available", None)))

    def test_available_leaf_passes(self):
        self._write(_tree([_leaf("111", ["AVAILABLE"])]))
        ok, msg = CM.check_available("111", self.path)
        self.assertTrue(ok)
        self.assertIn("测试叶", msg)

    def test_unavailable_leaf_rejected(self):
        self._write(_tree([_leaf("111", ["UNAVAILABLE"])]))
        ok, msg = CM.check_available("111", self.path)
        self.assertFalse(ok)
        self.assertIn("权限", msg)

    def test_non_leaf_rejected(self):
        nd = _leaf("111", ["AVAILABLE"])
        nd["isLeaf"] = False
        self._write(_tree([nd]))
        ok, msg = CM.check_available("111", self.path)
        self.assertFalse(ok)
        self.assertIn("不是叶子", msg)

    def test_missing_id_rejected(self):
        self._write(_tree([_leaf("111", ["AVAILABLE"])]))
        ok, msg = CM.check_available("999", self.path)
        self.assertFalse(ok)
        self.assertIn("不在树里", msg)

    def test_nested_children_found(self):
        parent = {"categoryId": "1", "isLeaf": False, "children": [_leaf("111", ["AVAILABLE"])]}
        self._write(_tree([parent]))
        ok, _ = CM.check_available("111", self.path)
        self.assertTrue(ok)

    def test_broken_tree_rejected_not_crash(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{not json")
        ok, msg = CM.check_available("111", self.path)
        self.assertFalse(ok)
        self.assertIn("读取失败", msg)

    def test_int_cid_matches_str_node(self):
        self._write(_tree([_leaf("111", ["AVAILABLE"])]))
        ok, _ = CM.check_available(111, self.path)
        self.assertTrue(ok)


@unittest.skipUnless(os.path.exists(TREE_PATH), "真实类目树不在（离线环境）")
class TestAgainstRealTree(unittest.TestCase):
    def test_default_path_resolves_without_cwd(self):
        # 默认 tree_path 必须按 skill 根解析：换个 cwd 也能核。
        old = os.getcwd()
        try:
            os.chdir(tempfile.gettempdir())
            ok, msg = CM.check_available("600427")  # 围裙，11-25 实发验证过
            self.assertTrue(ok, msg)
        finally:
            os.chdir(old)

    def test_all_map_ids_present_in_tree(self):
        # 表内自检：MAP 的每个 ID 都必须在真实树里找到（幽灵 ID 防线）。
        t = json.load(open(TREE_PATH, encoding="utf-8"))
        ids = set()

        def walk(n):
            if isinstance(n, dict):
                if n.get("categoryId") is not None:
                    ids.add(str(n["categoryId"]))
                for c in (n.get("children") or []):
                    walk(c)
            elif isinstance(n, list):
                for c in n:
                    walk(c)

        walk(t.get("data") or t)
        missing = [cid for _, cid, _, _ in CM.MAP if cid not in ids]
        self.assertEqual(missing, [], "MAP 内幽灵 ID: %s" % missing)


if __name__ == "__main__":
    unittest.main()