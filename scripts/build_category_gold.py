#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build_category_gold.py — 用历史发布记录造「类目映射标准答案本」（P0，2026-12-02）

为什么不用人工标注：现网已经发过 160+ 个品，每个品的**实际提交类目**就存在
`ttl_detail` 快照的 `toCategoryId` 里（ERP 的 TikTok 草稿详情，reqInfo.tikTokItemModel
里带的就是最终提交体）。历史本身就是标注，人工只做抽检。

口径与排除：
  - 只收 `toCategoryId` 有效（排除 `-9999` = 「系统自动匹配中」，那是**没标**，不是标错）；
  - 只收标题含中文的记录（翻译后的马来/泰/越文标题喂不进关键词表，也喂不进真实
    precheck，因为 precheck 拿到的是 1688 中文标题）；
  - 按 (中文标题, 类目ID) 去重，同一标题重复出现在多个快照只算一条；
  - 可选与 onsale_snapshot 交叉核对，标记该品是否真的在售（label 更硬）。

**已知偏差（必须写在报告里，不许藏）**：这批样本是「已过闸并发布」的品，过闸阶段
被类目问题拦掉的品不在里面 → 样本对「类目难例」的覆盖偏乐观。缓解：category_eval
额外报「弃权率」，因为弃权在真实流程里等价于人工介入成本，它不受这个偏差影响。

用法：
  python3 scripts/build_category_gold.py                 # 重建并打印摘要
  python3 scripts/build_category_gold.py --out x.jsonl   # 指定输出
退出码：0 成功（含样本为 0，会警告）；2 输入问题
"""
import argparse
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "config"))

ZH = re.compile(r"[\u4e00-\u9fff]")
DEFAULT_OUT = os.path.join(ROOT, "evaluation", "category_gold.jsonl")


def load_onsale(path):
    try:
        d = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d.get("results") or {}


def load_tree_names(path):
    """{category_id: (name, is_leaf)}。真值叶名以**当前类目树**为准。

    踩过：历史 toCategoryNameTree 里写「玻璃刮」，当前树同一 ID(600418) 已改名
    「刮水刷」。若直接拿历史字符串当叶名做比对，会把「ID 完全正确」判成错。
    """
    try:
        t = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}

    def walk(n):
        if isinstance(n, dict):
            cid = str(n.get("categoryId") or "")
            if cid:
                out[cid] = (n.get("name") or "", bool(n.get("isLeaf")))
            for c in (n.get("children") or []):
                walk(c)
        elif isinstance(n, list):
            for c in n:
                walk(c)

    walk(t.get("data") or t)
    return out


def collect(root=ROOT, onsale=None, tree_names=None):
    rows, seen = [], {}
    pats = [os.path.join(root, "erp_data", "**", "ttl_detail_*.json")]
    files = []
    for p in pats:
        files += glob.glob(p, recursive=True)
    for p in sorted(files):
        try:
            d = json.load(open(p, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        title = (d.get("title") or "").strip()
        cid = str(d.get("toCategoryId") or "").strip()
        tree = (d.get("toCategoryNameTree") or "").strip()
        if not title or not cid or not tree:
            continue
        if cid in ("-9999", "0", ""):
            continue
        if "自动匹配" in tree:      # 未标
            continue
        if not ZH.search(title):    # 已翻译标题，喂不进关键词表
            continue
        key = (title, cid)
        if key in seen:
            continue
        offer = ""
        links = d.get("itemSourceLinks") or []
        if links and isinstance(links[0], dict):
            offer = str(links[0].get("sourceNumIid") or "")
        rec = dict(id="c%03d" % (len(rows) + 1),
                   title=title,
                   category_id=cid,
                   category_name_tree=tree,
                   leaf=(tree.split(",")[-1].strip() if tree else ""),
                   leaf_current=(tree_names or {}).get(cid, ("", False))[0],
                   label_in_tree=bool((tree_names or {}).get(cid)),
                   offer_id=offer,
                   label_source="erp_ttl_detail.toCategoryId",
                   onsale=(onsale.get(offer, {}) or {}).get("on_sale") if offer else None,
                   src_file=os.path.relpath(p, root))
        seen[key] = rec
        rows.append(rec)
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--onsale", default=os.path.join(ROOT, "erp_data", "onsale_snapshot.json"))
    a = ap.parse_args(argv)

    onsale = load_onsale(a.onsale)
    tree_names = load_tree_names(os.path.join(a.root, "erp_data", "case_category_tree.json"))
    rows = collect(a.root, onsale, tree_names)
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    leaves = {}
    for r in rows:
        leaves[r["leaf"]] = leaves.get(r["leaf"], 0) + 1
    n_onsale = sum(1 for r in rows if r["onsale"] is True)
    print("[gold] %d 条 → %s" % (len(rows), os.path.relpath(a.out, a.root)))
    print("[gold] 叶子类目分布：" + "，".join("%s×%d" % (k, v) for k, v in
                                          sorted(leaves.items(), key=lambda x: -x[1])[:10]))
    if rows:
        print("[gold] 与在售快照交叉核对：明确在售 %d / %d（其余品不在 31 天日志快照内）"
              % (n_onsale, len(rows)))
        print("[gold] 注：样本来自「已过闸并发布」的品，类目难例覆盖偏乐观；"
              "弃权率不受该偏差影响，见 category_eval 报告")
    else:
        print("[gold] ⚠ 未取到任何样本：检查 erp_data 下 ttl_detail_*.json 是否还在")
    return 0


if __name__ == "__main__":
    sys.exit(main())
