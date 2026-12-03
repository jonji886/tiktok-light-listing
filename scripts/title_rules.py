#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""title_rules.py — 发布标题禁用词规则的唯一出处（2026-12-03）。

背景（用户反馈 + 实测）：
  ① 铺货商品标题出现「义乌」等 B2B/地理词——发布记录页中文列是 1688 货源标题
     （正常），但 TH 店 2 款已发布标题被 ERP 自动翻译带出 "ขายร้อน"(热销)/
     "ข้ามพรมแดน"(跨境)（VERIFIED，sg_all_20261203.json）——证明
     「货源词 → 自动翻译 → 漏进发布标题」路径真实存在。
  ② TikTok 商品发布规范：标题禁止「营销内容、促销或与产品特性无关的描述」
     （THIRD_PARTY 多源一致：keyouyun/tktoc/chwang）。

设计（与 ms_terms.py 同哲学——规则单一出处，多处 import，杜绝口径漂移）：
  - 词表 config/title_banned_words.txt：一行一词；`zh:` 前缀=仅货源侧标注，
    不参与发布拦截；无前缀=发布侧拦截（pub）。
  - scan_pub(title)：发布标题命中 → [(word, raw)]。ASCII 词按「去非字母数字后
    小写子串」匹配（抓 hot-sale/hotsale）；非 ASCII 按原文小写子串。
  - strip_source_b2b(title_zh)：从 1688 货源中文标题里剔除 B2B/地理/促销词，
    供「以原标题为素材重建标题」的路径（ttl_edit --from-source 兜底）使用。
  - audit_in_stock()：对已发布标题全量回扫（治理存量，只报告不动数据）。

消费方（全部走本模块，不得自写词表）：
  ttl_edit.py      --title / --title-only 提交前拦截（发布侧硬闸）
  listing_quality_gate.py  TITLE_B2B 检查项
  report_ready_check.py    提报前置检查第三类
  precheck.py      A⑥ 原标题素材预警（WARN 不阻断）
  batch_listing.py build_title 产题后自检
  fix_titles.py    存量审计与改写候选（治理入口）
退出码/异常：本模块纯函数，不 sys.exit。
"""
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
WORDS_TXT = os.path.join(ROOT, "config", "title_banned_words.txt")

CJK = re.compile(r"[\u4e00-\u9fff]")


def load_words():
    """→ (pub_words, zh_only_words)。pub=发布侧拦截；zh:=仅货源侧标注。"""
    pub, zh_only = [], []
    if not os.path.exists(WORDS_TXT):
        return pub, zh_only
    with open(WORDS_TXT, encoding="utf-8-sig") as fh:
        for raw in fh:
            w = raw.split("#", 1)[0].strip()
            if not w:
                continue
            if w.lower().startswith("zh:"):
                zh_only.append(w[3:].strip())
            else:
                pub.append(w)
    return pub, zh_only


def _ascii_key(w):
    return re.sub(r"[^a-z0-9]", "", w.lower())


def scan_pub(title):
    """发布标题命中禁用词 → [(word, matched_raw)]（空=干净）。

    注意：本函数**不管竞品平台词**（amazon/shopee 走 banned_platform_words.txt，
    那是提报硬拦的另一套词表），只管 B2B/地理/促销类。
    """
    hits = []
    if not title:
        return hits
    pub, _ = load_words()
    norm = _ascii_key(title)
    low = title.lower()
    for w in pub:
        if re.fullmatch(r"[A-Za-z0-9 .%+\\-]+", w):
            k = _ascii_key(w)
            if k and k in norm:
                hits.append((w, k))
        else:
            if w.lower() in low:
                hits.append((w, w))
    return hits


def scan_source_zh(title_zh):
    """1688 货源中文标题命中的 B2B/地理/促销词（含 zh: 标注类）→ [word]。

    用途：选品/组池期预警「该货源标题含 N 个 B2B 词，自动翻译路径有泄漏风险」，
    以及重建标题时的剔除清单。**不阻断**——货源标题带这些词本身合法。
    """
    out = []
    if not title_zh:
        return out
    pub, zh_only = load_words()
    for w in pub + zh_only:
        if CJK.search(w) and w in title_zh:
            out.append(w)
    return out


def strip_source_b2b(title_zh):
    """从中文原标题剔除 B2B/地理/促销词与促销标点，返回清理后的素材串。

    长词优先（「工厂直供」先于「工厂」「直供」），剩余为纯品类/属性词。
    这是「原标题重建路径」的清洗步骤——清洗后仍需过 scan_pub 终检。
    """
    if not title_zh:
        return ""
    pub, zh_only = load_words()
    zh = sorted({w for w in pub + zh_only if CJK.search(w)}, key=len, reverse=True)
    s = title_zh
    for w in zh:
        s = s.replace(w, " ")
    s = re.sub(r"[【】\\[]()（）]+", " ", s)
    s = re.sub(r"[0-9０-９]+[件只个片条套双]?[装]?", " ", s)  # 「2件装」类数量促销段
    s = re.sub(r"\s+", " ", s).strip()
    return s


def has_cjk(title):
    return bool(CJK.search(title or ""))
