#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""--title-only 单变量改标题回归（2026-12-03 P0-2）。

背景：20 款围裙共用同一标题，搜索词覆盖塌缩。实验要求只动 title：
普通 edit 路径会按当前 pricing.yaml 重算价（实测 12.82→11.75），
若混入价格变化就不是单变量实验。本测试锁死「除 title 外逐字段不变」。
"""
import argparse
import copy
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import ttl_edit  # noqa: E402

GOOD_TITLE = "Apron Kanvas Wanita Houndstooth Poket untuk Dapur Rumah"


def _detail():
    return {
        "id": "999", "toSellerId": "888", "currency": "MYR",
        "toCategoryId": "600427", "toCategoryIdTree": "1,2,600427",
        "toCategoryNameTree": "家居用品,家居护理用品,围裙",
        "title": "Apron Dapur Wanita Rumah Comel Tahan Lasak",
        "reqInfo": {"tikTokItemModel": {"productCreateRequestV2": {
            "title": "Apron Dapur Wanita Rumah Comel Tahan Lasak",
            "category_id": "600427",
            "skus": [{"seller_sku": "A1",
                      "price": {"amount": "12.82", "sale_price": "12.82",
                                "source_price": "7.9", "currency": "MYR"},
                      "inventory": [{"quantity": 100}],
                      "sales_attributes": [{"name": "Warna", "value_name": "Biru"}]}],
            "main_images": [{"uri": "https://cbu01.alicdn.com/x.jpg"}],
            "description": "<p>hello</p>",
        }}},
    }


def _ns(title=GOOD_TITLE, **kw):
    base = dict(ttl_id="999", title=title, title_only=True, site="MY")
    base.update(kw)
    return argparse.Namespace(**base)


class TestTitleOnly(unittest.TestCase):
    def test_single_variable_only_title_changes(self):
        d = _detail()
        body, m, probs = ttl_edit.build_body(d, _ns())
        self.assertEqual(probs, [])
        old = d["reqInfo"]["tikTokItemModel"]["productCreateRequestV2"]
        diff = [k for k in old
                if json.dumps(old[k], sort_keys=True) != json.dumps(m.get(k), sort_keys=True)]
        self.assertEqual(diff, ["title"])
        self.assertEqual(m["skus"][0]["price"]["amount"], "12.82")  # 不重算价
        self.assertEqual(body["title"], GOOD_TITLE)

    def test_cjk_title_rejected(self):
        _, _, probs = ttl_edit.build_body(_detail(), _ns(title="围裙 Apron Kanvas Dapur Rumah Wanita"))
        self.assertTrue(any("TITLE_CJK" in p for p in probs))

    def test_same_title_rejected(self):
        _, _, probs = ttl_edit.build_body(
            _detail(), _ns(title="Apron Dapur Wanita Rumah Comel Tahan Lasak"))
        self.assertTrue(any("相同" in p for p in probs))

    def test_low_keyword_roots_rejected(self):
        _, _, probs = ttl_edit.build_body(_detail(), _ns(title="Something Completely Different Here"))
        self.assertTrue(any("词根" in p for p in probs))

    def test_banned_platform_word_rejected(self):
        _, _, probs = ttl_edit.build_body(
            _detail(), _ns(title="Apron Kanvas Wanita Houndstooth Poket Dapur Rumah laris Amazon"))
        self.assertTrue(any("竞品平台词" in p for p in probs))

    def test_short_title_rejected(self):
        _, _, probs = ttl_edit.build_body(_detail(), _ns(title="Apron Dapur"))
        self.assertTrue(any("长度" in p for p in probs))

    def test_missing_title_rejected(self):
        _, _, probs = ttl_edit.build_body(_detail(), _ns(title=""))
        self.assertTrue(probs)

    def test_original_detail_not_mutated(self):
        d = _detail()
        snap = copy.deepcopy(d)
        ttl_edit.build_body(d, _ns())
        self.assertEqual(d, snap)


if __name__ == "__main__":
    unittest.main()
