#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""business_analysis.py — 经营数据评估报告（P1-2026-11-30，只读 backflow 三张表）

第一性约束（与 backflow.py 同纪律）：**只输出有数据支持的诊断**。
  - 每个指标带分母：`n=有值行/总行`；无值指标一律 `INSUFFICIENT_DATA`，不填 0、不外推；
  - 四象限判据用官方入池阈值（selection.yaml → exposure_not_indexed_threshold）+
    同批中位数相对划分；样本 <8 时整节标 SMALL_SAMPLE（结论仅参考，禁止据此 kill）；
  - 诊断建议只做「数据模式 → 检查方向」映射（高曝光低点击→查主图/标题/价格），
    不承诺因果、不虚构业务效果；净利润需要 landed cost 联动 pricing_calc，
    本表无成本回填前如实标「待采集」。

子命令：
  report   [--csv backflow.csv] [--out -]     全量报告（markdown）
  sections --only funnel|quadrants|profit
退出码：0 正常；数据文件缺失=2。
"""
import argparse
import csv
import datetime
import os
import re
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.realpath(os.path.dirname(HERE))
BACKFLOW = os.path.join(ROOT, "erp_data", "backflow.csv")
SELECTION_YAML = os.path.join(ROOT, "config", "selection.yaml")


def cadence_threshold():
    """官方入池阈值（曝光<100=未入池）；读不到保守取 100。"""
    try:
        txt = open(SELECTION_YAML, encoding="utf-8").read()
        m = re.search(r"exposure_not_indexed_threshold:\s*(\d+)", txt)
        if m:
            return int(m.group(1))
    except OSError:
        pass
    return 100


def _f(v):
    try:
        s = str(v or "").strip().rstrip("%")
        return float(s) if s else None
    except ValueError:
        return None


def load(path):
    if not os.path.exists(path):
        sys.stderr.write("[business] 数据文件不存在: %s（先跑 backflow.py sync）\n" % path)
        return None
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def rate(num, den):
    return (num / den) if (num is not None and den) else None


# ── 漏斗指标（分母=有值行）──

def funnel(rows, thr):
    out = []

    def metric(label, values_fn, fmt=lambda x: x):
        vals = [v for v in (values_fn(r) for r in rows) if v is not None]
        if not vals:
            out.append((label, "INSUFFICIENT_DATA", "有值行=0"))
            return
        out.append((label, fmt(statistics.mean(vals)), "n=%d/%d" % (len(vals), len(rows))))

    out.append(("回流行数", len(rows), "source=backflow.csv"))
    exps = [_f(r.get("t7_exposure")) for r in rows]
    have7 = [e for e in exps if e is not None]
    if have7:
        indexed = sum(1 for e in have7 if e >= thr)
        out.append(("T+7 入池率", "%.1f%%" % (indexed / len(have7) * 100),
                    "n=%d/%d（阈值=曝光≥%d）" % (indexed, len(have7), thr)))
    else:
        out.append(("T+7 入池率", "INSUFFICIENT_DATA", "t7_exposure 全空"))
    have2 = [x for x in (_f(r.get("t2_exposure")) for r in rows) if x is not None]
    out.append(("T+2 入池体检覆盖", ("%d 行有值" % len(have2)) if have2
                else "INSUFFICIENT_DATA", "n=%d/%d" % (len(have2), len(rows))))
    metric("点击率 CTR", lambda r: (rate(_f(r.get("t7_clicks")), _f(r.get("t7_exposure")))))
    metric("加购率 ATC", lambda r: (rate(_f(r.get("t7_add_cart")), _f(r.get("t7_clicks")))
                                    if _f(r.get("t7_clicks")) else None))
    conv = [rate(_f(r.get("t20_orders")), _f(r.get("t7_add_cart"))) for r in rows]
    conv = [c for c in conv if c is not None]
    out.append(("成交转化率", ("%.2f%%" % (statistics.mean(conv) * 100)) if conv
                else "INSUFFICIENT_DATA", "n=%d（t20_orders×t7_add_cart）" % len(conv)))
    out.append(("净利润", "待采集",
                "需 t20_gmv + landed cost（pricing_calc 联动），本表无成本回填"))
    return out


def quadrants(rows, thr):
    """T+7 四象限（曝光 × 加购率）+ 点击率辅助判读；只对有完整三列的行出诊断。"""
    recs = []
    for r in rows:
        e, c, a = _f(r.get("t7_exposure")), _f(r.get("t7_clicks")), _f(r.get("t7_add_cart"))
        if e is None or c is None or a is None:
            continue
        recs.append((r, e, c, a))
    if not recs:
        return None, []
    exp_med = statistics.median([x[1] for x in recs])
    ctr_med = statistics.median([rate(c, e) or 0 for _r, e, c, a in recs])
    atc = [(r, e, c, a, rate(a, c) if c else None) for r, e, c, a in recs]
    atcs = [x[4] for x in atc if x[4] is not None]
    atc_med = statistics.median(atcs) if atcs else None
    small = len(recs) < 8
    lines = []
    for r, e, c, a, u in atc:
        hi_e = e >= max(thr, exp_med)
        ctr = rate(c, e) or 0
        if not hi_e:
            diag = "低曝光：未入池或收录弱 → 查标题词根覆盖（listing_quality_gate）、T+2 入池动作；**禁止据此 kill**（T+7 规则：低曝光高转化=搜索不匹配改标题）"
        elif ctr < ctr_med:
            diag = "高曝光低点击 → 检查主图第一眼、标题卖点词、挂价 vs 站内中位（price_gate 口径）"
        elif atc_med is not None and (u or 0) < atc_med:
            diag = "点击正常加购低 → 检查详情/SKU 结构与价格梯度（sku/详情层）"
        else:
            diag = "曝光点击加购均不弱 → 看 T+20 成交/履约；无成交再查最终售价与物流条件"
        lines.append({"ttl_id": r.get("ttl_id"), "offer": r.get("offer_id"),
                      "title": (r.get("title") or "")[:40],
                      "exposure": e, "clicks": c, "add_cart": a,
                      "ctr": round(ctr, 4),
                      "atc": round(u, 4) if u is not None else None,
                      "diagnosis": diag})
    meta = ("SMALL_SAMPLE(n=%d<8)：分位按同批中位数相对划分，结论仅供排序参考，"
            "不得据此下架" % len(recs)) if small else "样本 n=%d，判据=同批中位数相对划分" % len(recs)
    return meta, lines


def cmd_report(a):
    rows = load(a.csv)
    if rows is None:
        return 2
    thr = cadence_threshold()
    today = datetime.date.today().isoformat()
    L = ["# 经营数据评估报告（%s）" % today, "",
         "> 数据源 `%s`；纪律：只输出有数据支持的诊断，缺数据标 INSUFFICIENT_DATA。"
         % os.path.relpath(a.csv, ROOT), "",
         "## 1. 漏斗指标（分母=有值行）", "",
         "| 指标 | 值 | 分母/口径 |", "|---|---|---|"]
    for k, v, d in funnel(rows, thr):
        L.append("| %s | %s | %s |" % (k, v, d))
    L.append("")
    meta, q = quadrants(rows, thr)
    if q:
        L += ["## 2. T+7 四象限诊断", "", meta, "",
              "| ttl_id | 曝光 | 点击 | 加购 | CTR | 诊断（检查方向，非因果承诺） |",
              "|---|---|---|---|---|---|"]
        for x in q:
            L.append("| %s | %g | %g | %g | %s | %s |" % (
                (x["ttl_id"] or "")[:18], x["exposure"], x["clicks"], x["add_cart"],
                x["ctr"], x["diagnosis"]))
        L.append("")
    else:
        L += ["## 2. T+7 四象限诊断", "", "INSUFFICIENT_DATA：无 t7 三列齐全的行（未回填即无诊断，不虚构）。", ""]
    L += ["## 3. 数据可用性审计", ""]
    for col in ("t2_exposure", "t7_exposure", "t7_clicks", "t7_add_cart",
                "t20_orders", "t20_gmv", "verdict"):
        n = sum(1 for r in rows if str(r.get(col) or "").strip())
        L.append("- %s: %d/%d 行有值%s" % (col, n, len(rows),
                                           "" if n else " → 该节指标不可用"))
    L.append("")
    L.append("回填入口：`python3 scripts/backflow.py due`（到期清单）→ `mark`/`sync`；"
             "入池体检 `index`，T+0 三件套 `traffic-due`。")
    text = "\n".join(L) + "\n"
    if a.out and a.out != "-":
        p = a.out if os.path.isabs(a.out) else os.path.join(ROOT, a.out)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        print("[business] 报告 → %s" % p)
    else:
        print(text)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="经营数据评估（只读，不碰 ERP）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("report")
    p.add_argument("--csv", default=BACKFLOW)
    p.add_argument("--out", default="-")
    p.set_defaults(fn=cmd_report)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
