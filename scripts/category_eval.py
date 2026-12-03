#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""category_eval.py — 类目映射的离线评测（P0，2026-12-02）

治的病：`config/category_map.py` 建表以来从没被打过分。13 条关键词、纯子串命中、
命中即定，谁也不知道它猜错几次。而类目错放在 TikTok 是**违规**（下架/扣信用分/
限制上新），不是普通错误——没有度量就等于拿店铺健康分赌博。

指标口径（三个数分开看，不许合成一个「准确率」）：
  - **错误映射率** = 给了建议且 id 与真值不一致 / 全部样本   ← 唯一的门禁指标
  - 弃权率        = ambiguous + not_in_tree + miss / 全部样本  ← 人工成本，不是错误
  - Top-1 覆盖率  = 给建议数 / 全部样本                        ← 表覆盖了多少品类
  分「名称一致但 ID 不同」单列：ERP 类目树里有 `家庭护理用品` / `家居护理用品` 两种写法，
  同一叶子可能挂着不同 ID，这类既不是纯对也不是纯错，必须让人看见。

真值来自 `scripts/build_category_gold.py`（历史 ttl_detail 的 toCategoryId），不是人工编的。

用法：
  python3 scripts/build_category_gold.py && python3 scripts/category_eval.py
  python3 scripts/category_eval.py --gate            # 门禁模式：错误率超阈值退出 1
  python3 scripts/category_eval.py --json erp_data/_run/category_eval.json
退出码：0 通过 / 1 门禁失败或输入问题 / 2 无样本
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "config"))
import category_map as CM  # noqa: E402

GOLD = os.path.join(ROOT, "evaluation", "category_gold.jsonl")
TREE = os.path.join(ROOT, "erp_data", "case_category_tree.json")


def load_tree(path=TREE):
    """{category_id: (name, is_leaf, permissions)}"""
    try:
        t = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}

    def walk(n):
        if isinstance(n, dict):
            cid = str(n.get("categoryId") or "")
            if cid:
                out[cid] = (n.get("name") or "", bool(n.get("isLeaf")),
                            n.get("permissionStatuses") or [])
            for c in (n.get("children") or []):
                walk(c)
        elif isinstance(n, list):
            for c in n:
                walk(c)

    walk(t.get("data") or t)
    return out


def validate_map(tree):
    """表内自检：MAP 里每个 ID 是否存在于当前类目树、是否叶子、是否 AVAILABLE。

    这条是 category_eval 最便宜的输出，也是先抓到的东西：
    原表 `皂盒 → 600678` 的 600678 在树里根本不存在，4 单全错。
    """
    bad = []
    for keys, cid, name, _ in CM.MAP:
        node = tree.get(str(cid))
        if not node:
            bad.append(dict(id=cid, name=name, keys=keys, why="ID 不在当前类目树"))
            continue
        nm, leaf, ps = node
        if not leaf:
            bad.append(dict(id=cid, name=name, keys=keys, why="不是叶子类目"))
        elif ps and "AVAILABLE" not in ps:
            bad.append(dict(id=cid, name=name, keys=keys, why="权限 %s" % ps))
    return bad


def load_gold(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    return rows


def evaluate(rows, predictor=None):
    """跑一遍预测，返回 (metrics, details)。predictor 可注入（测试用）。"""
    pred = predictor or (lambda t: CM.suggest_ex(t))
    details = []
    n = hit = correct = wrong = name_only = 0
    st = {CM.HIT: 0, CM.AMBIGUOUS: 0, CM.NOT_IN_TREE_HIT: 0, CM.MISS: 0}
    per_leaf = {}

    for r in rows:
        n += 1
        title = r.get("title", "")
        gold_id = str(r.get("category_id") or "")
        gold_leaf = (r.get("leaf_current") or r.get("leaf") or "").strip()
        res = pred(title)
        status = res.get("status") or CM.MISS
        st[status] = st.get(status, 0) + 1
        got_id = res.get("id")
        got_name = res.get("name") or ""
        verdict = "abstain"

        if status == CM.HIT:
            hit += 1
            if str(got_id) == gold_id:
                correct += 1
                verdict = "correct"
            elif gold_leaf and CM.full_name_leaf(got_name) == gold_leaf:
                name_only += 1
                verdict = "name_only"   # 同名不同 ID：既算错（不放过），也单列（可解释）
            else:
                wrong += 1
                verdict = "wrong"

        b = per_leaf.setdefault(gold_leaf or "(空)", dict(n=0, hit=0, correct=0, wrong=0))
        b["n"] += 1
        if status == CM.HIT:
            b["hit"] += 1
            if verdict == "correct":
                b["correct"] += 1
            if verdict in ("wrong", "name_only"):
                b["wrong"] += 1

        details.append(dict(id=r.get("id"), title=title[:40], gold=gold_id,
                            gold_leaf=gold_leaf, got=got_id, got_name=got_name,
                            status=status, verdict=verdict,
                            matched=res.get("matched"),
                            candidates=[c.get("id") for c in (res.get("candidates") or [])]))

    abstain = n - hit
    m = dict(n=n,
             hit=hit, correct=correct, wrong=wrong, name_only=name_only,
             abstain=abstain,
             status=st,
             error_rate=round(wrong / n, 4) if n else None,
             error_rate_incl_name=round((wrong + name_only) / n, 4) if n else None,
             top1=round(correct / hit, 4) if hit else None,
             coverage=round(hit / n, 4) if n else None,
             abstain_rate=round(abstain / n, 4) if n else None)
    return m, details, per_leaf


def pick_worst(details, k=8):
    order = {"wrong": 0, "name_only": 1, "abstain": 3, "correct": 4}
    bad = [d for d in details if d["verdict"] in ("wrong", "name_only")]
    bad.sort(key=lambda d: order.get(d["verdict"], 9))
    return bad[:k]


def fmt(m, per_leaf):
    L = ["# 类目映射评测（P0）", "",
         "样本 %d 条（真值来源：历史 ttl_detail 的 toCategoryId，非人工编造）" % m["n"], "",
         "| 指标 | 值 | 口径 |", "|---|---|---|",
         "| **错误映射率** | **%.1f%%（%d/%d）** | 给了建议且 ID 不符 / 全部样本 ← 门禁只看这个 |"
         % (100 * (m["error_rate"] or 0), m["wrong"], m["n"]),
         "| 错误映射率（含同名异 ID） | %.1f%%（%d/%d） | 上者 + 名称一致但 ID 不同 |"
         % (100 * (m["error_rate_incl_name"] or 0), m["wrong"] + m["name_only"], m["n"]),
         "| Top-1（在给建议的样本内） | %s | 猜对 / 给建议 %d |"
         % (("%.1f%%" % (100 * m["top1"])) if m["top1"] is not None else "—", m["hit"]),
         "| 覆盖率 | %.1f%%（%d/%d） | 给建议 / 全部 |"
         % (100 * (m["coverage"] or 0), m["hit"], m["n"]),
         "| 弃权率 | %.1f%%（%d/%d） | ambiguous %d + no_leaf %d + miss %d |"
         % (100 * (m["abstain_rate"] or 0), m["abstain"], m["n"],
            m["status"].get(CM.AMBIGUOUS, 0), m["status"].get(CM.NOT_IN_TREE_HIT, 0),
            m["status"].get(CM.MISS, 0)),
         "", "## 分类目", "", "| 叶子 | 样本 | 给建议 | 对 | 错 |", "|---|---|---|---|---|"]
    for leaf, b in sorted(per_leaf.items(), key=lambda x: -x[1]["n"])[:12]:
        L.append("| %s | %d | %d | %d | %d |" % (leaf, b["n"], b["hit"], b["correct"], b["wrong"]))
    return L


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--gold", default=GOLD)
    ap.add_argument("--json", default="")
    ap.add_argument("--gate", action="store_true", help="错误率超阈值则退出 1")
    ap.add_argument("--max-error", type=float, default=None,
                    help="错误映射率门禁阈值；缺省读 config/metrics.yaml 的 "
                         "gate.category_error_rate（防退化底线，非目标线）")
    ap.add_argument("--md", default="")
    a = ap.parse_args(argv)

    max_error = a.max_error
    min_samples = 0
    if max_error is None:
        try:
            import metrics as MT
            cfg = MT.load_cfg(os.path.join(ROOT, "config", "metrics.yaml"))
            max_error = MT.cnum(cfg, "gate.category_error_rate", 0.05)
            min_samples = MT.cint(cfg, "gate.category_min_samples", 0)
        except Exception:
            max_error = 0.05

    if not os.path.exists(a.gold):
        print("[eval] ✗ 无标注集：先跑 python3 scripts/build_category_gold.py", file=sys.stderr)
        return 2
    rows = load_gold(a.gold)
    if not rows:
        print("[eval] ✗ 标注集为空", file=sys.stderr)
        return 2

    m, details, per_leaf = evaluate(rows)
    tree = load_tree(TREE if os.path.exists(TREE) else os.path.join(ROOT, "erp_data", "case_category_tree.json"))
    bad_map = validate_map(tree)

    m, details, per_leaf = evaluate(rows)
    L = fmt(m, per_leaf)
    print("\n".join(L))

    print("\n## 表内自检（MAP 的 ID 是否还在当前类目树里）\n")
    if bad_map:
        print("✗ %d 条无效：" % len(bad_map))
        for b in bad_map:
            print("  - %s %s（%s）：%s" % (b["id"], b["name"], "/".join(b["keys"]), b["why"]))
    else:
        print("✓ %d 条全部命中树内 AVAILABLE 叶子" % len(CM.MAP))
    bad = pick_worst(details)
    if bad:
        print("\n## 错例（最多 %d 条）\n" % len(bad))
        for d in bad:
            print("- [%s] %s｜真值 %s(%s)｜预测 %s(%s)" %
                  (d["verdict"], d["title"], d["gold"], d["gold_leaf"],
                   d["got"] or "—", d["got_name"] or "弃权"))

    if a.md:
        open(a.md, "w", encoding="utf-8").write("\n".join(L) + "\n")
    if a.json:
        os.makedirs(os.path.dirname(a.json), exist_ok=True)
        json.dump(dict(metrics=m, per_leaf=per_leaf, invalid_map_entries=bad_map,
                       map_size=len(CM.MAP),
                       generated=__import__("time").strftime("%Y-%m-%dT%H:%M:%S"),
                       gold=os.path.relpath(a.gold, ROOT),
                       bias="样本来自已过闸并发布的品，类目难例覆盖偏乐观；弃权率不受影响"),
                  open(a.json, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("\n[eval] json → %s" % os.path.relpath(a.json, ROOT))

    if a.gate and bad_map:
        print("\n[eval] ✗ 门禁失败：映射表有 %d 条 ID 不在当前类目树（发布必失败）"
              % len(bad_map), file=sys.stderr)
        return 1
    if a.gate:
        er = m["error_rate"] or 0
        if min_samples and m["n"] < min_samples:
            print("\n[eval] ⚠ 样本 %d < %d，不门禁（只报数）" % (m["n"], min_samples))
            return 0
        if er > max_error:
            print("\n[eval] ✗ 门禁失败：错误映射率 %.1f%% > 阈值 %.1f%%"
                  % (100 * er, 100 * max_error), file=sys.stderr)
            return 1
        print("\n[eval] ✓ 门禁通过：错误映射率 %.1f%% ≤ %.1f%%（目标线 %.1f%%，未达）"
              % (100 * er, 100 * max_error,
                 100 * float(os.environ.get("TT_CATEGORY_TARGET", 0.01))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
