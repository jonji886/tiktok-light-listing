#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""profile_source.py — 货源语料画像 + 闸门健康表（P2，2026-12-02）

治的病：闸门阈值是**拍**出来的。SKILL.md 自己记了一笔：属性项 <5 就 BLOCK，
历史 47 个品 47 个全 BLOCK，但这 47 个后来全部发布成功——**这道闸门响了 47 次，
47 次都是假警报**。这就是阈值没被数据校准的典型症状：闸门在拦空气，而没人知道。

顺序必须是「先看这批货长什么样，再定闸门卡在哪」，不是反过来：
  ① 语料画像：来源价 / SKU 数 / 主图数 / 干净图数 / 重量档的分布与分位；
  ② 闸门健康：每个原因码的**触发率**（触发次数 / 候选数）；
  ③ 判定：触发率长期 >80% = 阈值过严或素材系统性不合格；<5% = 这道闸几乎不拦东西。

只读、不改任何阈值。调阈值是人的决定，这个脚本只负责把依据摆出来。

用法：
  python3 scripts/profile_source.py                      # 全库画像
  python3 scripts/profile_source.py --run 20261126_my10c # 单批
  python3 scripts/profile_source.py --json erp_data/_run/gate_health.json
退出码：0 成功 / 2 无数据
"""
import argparse
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

# 原因码 → (人话, 归属闸门, 阈值来源)
GATE_OF = {
    "A": ("来源与主图", "select_gate / 主图指纹"),
    "B": ("可发布性", "precheck 四道前置闸（价/SKU/重量）"),
    "C": ("图片判级", "image_gate（多模态）"),
    "D": ("类目与商品卡", "listing_quality_gate / prepublish_guard"),
}


def load_reports(pattern):
    out = []
    for p in sorted(glob.glob(pattern)):
        try:
            d = json.load(open(p, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict):
            out.append((p, d))
    return out


def quantile(xs, q):
    if not xs:
        return None
    ys = sorted(xs)
    i = min(len(ys) - 1, max(0, int(round((len(ys) - 1) * q))))
    return ys[i]


def collect_items(reports):
    """把 ok 与 dropped 里带的 info 摊平成样本（同类字段可能缺失）。"""
    items = []
    for _, d in reports:
        for x in (d.get("ok") or []):
            if isinstance(x, dict):
                items.append(dict(offer_id=str(x.get("offer_id") or ""),
                                  pass_gate=True, info=x.get("info") or {},
                                  clean_total=x.get("clean_total")))
        for x in (d.get("dropped") or []):
            if isinstance(x, dict):
                items.append(dict(offer_id=str(x.get("offer_id") or ""),
                                  pass_gate=False, info=x.get("info") or {},
                                  clean_total=x.get("clean_total"),
                                  reasons=x.get("reasons") or []))
    return items


def corpus_profile(items):
    """语料画像：每个字段给 n（有值数）/ 分位，缺值不填 0。"""
    fields = [("src_min", "来源价 ¥", 1), ("sku_total", "SKU 数", 1),
              ("main_count", "主图数", 1), ("clean_total", "干净图数", 1),
              ("weight_g", "重量 g", 1)]
    out = {}
    for key, label, nd in fields:
        vals = []
        for it in items:
            v = it["info"].get(key) if key != "clean_total" else \
                (it.get("clean_total") if it.get("clean_total") is not None
                 else (it["info"] or {}).get("clean_total"))
            try:
                f = float(v)
            except (TypeError, ValueError):
                continue
            if f > 0:
                vals.append(f)
        if not vals:
            out[key] = dict(label=label, n=0, missing=len(items))
            continue
        out[key] = dict(label=label, n=len(vals), missing=len(items) - len(vals),
                        p10=round(quantile(vals, 0.10), nd),
                        p50=round(quantile(vals, 0.50), nd),
                        p90=round(quantile(vals, 0.90), nd),
                        min=round(min(vals), nd), max=round(max(vals), nd))
    return out


def gate_health(reports):
    """每个原因码的触发次数与触发率。候选总数取报告 total 之和。"""
    cand = 0
    cnt = {}
    for _, d in reports:
        t = d.get("total")
        cand += t if isinstance(t, int) else len(d.get("ok") or []) + len(d.get("dropped") or [])
        for x in (d.get("dropped") or []):
            if not isinstance(x, dict):
                continue
            seen = set()
            for r in (x.get("reasons") or []):
                code = (r or "").split()[0] if r else ""
                if not code or code in seen:
                    continue
                seen.add(code)      # 一个品同一个码只记一次，避免一条原因多行刷高
                cnt[code] = cnt.get(code, 0) + 1
    rows = []
    for code, n in sorted(cnt.items(), key=lambda kv: -kv[1]):
        fam = code[0].upper() if code[:1].isalpha() else "?"
        fam_name, gate = GATE_OF.get(fam, ("其他", "—"))
        rate = (n / cand) if cand else None
        if rate is None:
            verdict = "无分母"
        elif rate >= 0.80:
            verdict = "过严或素材系统性不合格（先查素材，再怀疑阈值）"
        elif rate < 0.05:
            verdict = "几乎不拦（可能在睡觉，确认它到底在防什么）"
        else:
            verdict = "正常区间"
        rows.append(dict(code=code, n=n, rate=round(rate, 4) if rate is not None else None,
                         family=fam_name, gate=gate, verdict=verdict))
    return dict(candidates=cand,
                passed=sum(len(d.get("ok") or []) for _, d in reports),
                reports=len(reports), codes=rows)


def render(prof, gh, title):
    L = ["# 货源画像与闸门健康（P2）｜%s" % title, ""]
    L += ["## ① 语料画像（这批货长什么样）", "",
          "| 字段 | n | 缺值 | p10 | p50 | p90 | min | max |", "|---|---|---|---|---|---|---|---|"]
    for key in ("src_min", "sku_total", "main_count", "clean_total", "weight_g"):
        f = prof.get(key) or {}
        if not f.get("n"):
            L.append("| %s | 0 | %s | — | — | — | — | — |"
                     % (f.get("label", key), f.get("missing", 0)))
            continue
        L.append("| %s | %d | %d | %s | %s | %s | %s | %s |"
                 % (f["label"], f["n"], f["missing"], f["p10"], f["p50"], f["p90"],
                    f["min"], f["max"]))
    L += ["", "## ② 闸门健康（每个原因码拦掉了多少）", "",
          "候选 %d｜过闸 %d｜过闸率 %.1f%%｜报告 %d 份"
          % (gh["candidates"], gh["passed"],
             100.0 * gh["passed"] / gh["candidates"] if gh["candidates"] else 0,
             gh["reports"]), "",
          "| 原因码 | 触发 | 触发率 | 归属 | 判定 |", "|---|---|---|---|---|"]
    for r in gh["codes"]:
        L.append("| %s | %d | %s | %s | %s |"
                 % (r["code"], r["n"],
                    ("%.1f%%" % (100 * r["rate"])) if r["rate"] is not None else "—",
                    r["gate"], r["verdict"]))
    L += ["", "> 触发率高的码优先看：要么阈值错，要么素材系统性问题。"
              "**本脚本不改任何阈值**，只提供依据。"]
    return L


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default="", help="只profile某个批次的报告（默认全库）")
    ap.add_argument("--precheck-dir", default=os.path.join(ROOT, "erp_data", "_run", "precheck"))
    ap.add_argument("--json", default="")
    a = ap.parse_args(argv)

    if a.run:
        pat = os.path.join(ROOT, "erp_data", "_run", a.run, "*.json")
        reports = load_reports(pat)
        pat2 = os.path.join(a.precheck_dir, "%s*.json" % a.run.split("_")[-1])
        reports += load_reports(pat2)
        title = a.run
    else:
        reports = load_reports(os.path.join(a.precheck_dir, "*.json"))
        title = "全库（erp_data/_run/precheck）"

    if not reports:
        print("[profile] ✗ 没有 precheck 报告可取：%s" % a.precheck_dir, file=sys.stderr)
        return 2

    items = collect_items(reports)
    prof = corpus_profile(items)
    gh = gate_health(reports)
    print("\n".join(render(prof, gh, title)))

    if a.json:
        os.makedirs(os.path.dirname(a.json), exist_ok=True)
        json.dump(dict(generated=__import__("time").strftime("%Y-%m-%dT%H:%M:%S"),
                       scope=title, profile=prof, gate_health=gh, items=len(items)),
                  open(a.json, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("\n[profile] json → %s" % os.path.relpath(a.json, ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
