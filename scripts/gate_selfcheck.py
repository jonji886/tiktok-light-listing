#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gate_selfcheck.py — 闸门三断言离线自检（2026-12-03 P0-1）

治的痛（20261203_my20 实测账）：三个纯函数级 bug 全在流水线**末端**才炸——
check_available 被 12-02 重构删掉（首跑 5/6 波 AttributeError）、防尘罩体积模板
25x18x6=2700 超过自家上限 2400 却无人察觉（六品假死）、ms_terms 缺 62 词
（B⑦ 七品假死）。修复 26min + 扩池返工全部源于此。**错误必须在写下的当天、
以秒级成本被抓住，而不是在烧认领配额时被抓住。**

三条断言（全部离线，零网络）：
  A. 调用面存在性：正则扫 scripts/*.py 里 `CM.x( / WT.x( / MS.x(` 的调用，
     与被 import 模块的实际导出核对。重构删函数而忘改调用方 → 这里 FAIL。
     （AST 太重且调用形态跨行，正则 + 白名单前缀足够；漏了也没关系，
     test_* 里还有存在性单测兜底。）
  B. 重量/体积模板自洽：CATEGORY/CONFIRMED/DEFAULTS 每一行过 WT.check。
     超限且**没带 ⚠️ 注记** = FAIL（防尘罩型事故：超限而不自知）；
     超限但带 ⚠️ = PASS（收纳盒型：结构性超抛重，业务上明知）。
  C. 属性值可译率回归：扫 pipeline 里近期 detail 的全部 sales_attributes 值，
     ms_terms 查表译文命中率 < 阈值(默认 0.85) → FAIL 并列出 Top 不可译值。
     新批品类进来先在这里暴露缺词，而不是 B⑦ 认领后杀。

用法：
  python3 scripts/gate_selfcheck.py            # 人读报告，rc 0/1
  python3 scripts/gate_selfcheck.py --json     # health_check 消费
退出码：0 全过 / 1 有 FAIL（A/B 任一失败或 C 低于阈值）
"""
import argparse
import json
import os
import re
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "config"))

import category_map as CM        # noqa: E402, F401 (reason: check_call_surface 经 sys.modules["category_map"] 动态取模块——副作用 import，删了 KeyError)
import weight_by_category as WT  # noqa: E402
import ms_terms as MS            # noqa: E402

# 调用面扫描范围：闸门脚本 + 与之同口径的 driver/edit
SCAN_FILES = ["precheck.py", "batch_listing.py", "ttl_edit.py", "auto_verdict.py"]
PREFIX_TO_MODULE = {"CM": "category_map", "WT": "weight_by_category", "MS": "ms_terms"}


def check_call_surface():
    """断言 A：X.fn( 调用必须在模块里真实存在。"""
    missing, calls = [], set()
    for fn in SCAN_FILES:
        p = os.path.join(HERE, fn)
        if not os.path.exists(p):
            continue
        src = open(p, encoding="utf-8").read()
        for pre in PREFIX_TO_MODULE:
            for m in re.finditer(r"\b%s\.([A-Za-z_][A-Za-z0-9_]*)\s*\(" % pre, src):
                calls.add((pre, m.group(1)))
    for pre, name in sorted(calls):
        mod = sys.modules[PREFIX_TO_MODULE[pre]]
        if not hasattr(mod, name):
            missing.append("%s.%s（%s 里调用了，但 %s 无此导出）"
                           % (pre, name, ",".join(SCAN_FILES), PREFIX_TO_MODULE[pre]))
    return (not missing), "扫描 %d 个跨模块调用全部存在" % len(calls), missing


def check_weight_templates():
    """断言 B：模板超限必须自知（⚠️ 注记），不自知 = FAIL。"""
    bad, known = [], []
    rows = [("DEFAULTS", "", WT.DEFAULTS.get("weight_g", 0), WT.DEFAULTS.get("dims", ""))]
    rows += [("CATEGORY", k[0], k[1], k[2]) for k in WT.CATEGORY]
    rows += [("CONFIRMED", oid, c.get("weight_g", 0), c.get("dims", ""))
             for oid, c in WT.CONFIRMED.items()]
    for src, tag, w, dm in rows:
        ok, reasons = WT.check(w, dm)
        if ok:
            continue
        note = ""
        if src == "CATEGORY":
            for k in WT.CATEGORY:
                if k[0] == tag:
                    note = k[3]
        if "⚠" in note or "超" in note:
            known.append("%s:%s %s（已注记）" % (src, tag, reasons[0]))
        else:
            bad.append("%s:%s %s ← 超限且无注记（防尘罩型事故形态）" % (src, tag, "；".join(reasons)))
    return (not bad), ("模板 %d 行，超限 %d 行均已注记" % (len(rows), len(known))), bad


def check_translatable_rate(min_rate=0.85, max_detail=60):
    """断言 C：历史 detail 的属性值译文命中率。"""
    import glob
    shapes, colors, _ = MS.load_terms()
    vals = Counter()
    files = sorted(glob.glob(os.path.join(ROOT, "erp_data/_run/pipeline/*/detail.json/*.json")),
                   key=os.path.getmtime)[-max_detail:]
    for f in files:
        try:
            with open(f, encoding="utf-8") as fh:
                d = json.load(fh)
            v2 = d["reqInfo"]["tikTokItemModel"]["productCreateRequestV2"]
        except Exception:
            continue
        for s in (v2.get("skus") or []):
            for a in (s.get("sales_attributes") or []):
                v = str(a.get("value_name") or "").strip()
                if v:
                    vals[v] += 1
    if not vals:
        return None, "无 pipeline detail 样本（全新环境），跳过", []
    fails = Counter()
    for v, n in vals.items():
        if not MS.tr_value(v, shapes, colors):
            fails[v] += n
    total, bad = sum(vals.values()), sum(fails.values())
    rate = 1.0 - (bad / total if total else 0)
    top = ["%s×%d" % (v, n) for v, n in fails.most_common(8)]
    msg = "样本 %d 值，可译率 %.1f%%（阈值 %.0f%%）" % (total, 100 * rate, 100 * min_rate)
    return rate >= min_rate, msg, (["缺词 Top：%s" % "、".join(top)] if rate < min_rate else [])


def run_all(min_rate=0.85):
    checks = []
    for name, fn in (("调用面存在性", check_call_surface),
                     ("重量/体积模板自洽", check_weight_templates),
                     ("属性值可译率", lambda: check_translatable_rate(min_rate))):
        try:
            ok, msg, details = fn()
            if ok is None:
                checks.append(dict(name=name, status="SKIP", msg=msg, details=details))
            else:
                checks.append(dict(name=name, status="PASS" if ok else "FAIL",
                                   msg=msg, details=details))
        except Exception as e:
            checks.append(dict(name=name, status="FAIL", msg="自检脚本自身异常: %r" % e,
                               details=[]))
    fails = [c for c in checks if c["status"] == "FAIL"]
    return checks, bool(fails)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--min-rate", type=float, default=0.85)
    a = ap.parse_args()
    checks, failed = run_all(a.min_rate)
    if a.json:
        print(json.dumps(dict(passed=not failed, checks=checks), ensure_ascii=False, indent=1))
    else:
        for c in checks:
            print("[%s] %s — %s" % (c["status"], c["name"], c["msg"]))
            for d in c["details"]:
                print("    " + d)
        print("gate_selfcheck: " + ("全部通过" if not failed else "有 FAIL"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
