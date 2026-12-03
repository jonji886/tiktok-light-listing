#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""seed_ledger.py — 种子质量库（2026-12-03 P1-4）

治的痛（20261203_my20 实测）：选图搜种子全靠临时翻 review.json 找"历史干净图多
的品"——最强种子（29 张干净图的波点围裙）是运气翻到的；而 dustcover 历史过闸率
0% 却组了 30 品主波。种子质量决定整轮图搜的天花板：**相似图搜回的品，图集风格
与供应商高度传染**（本批实证：高干净围裙种子 → 后继品 C⑦ 过闸率 35%+；防尘罩
种子 → 同池品几乎全灭于图脏/SKU 不可译）。

账本两层：
  1. item 层（build 回补）：每个进过 pipeline 的 offer 一行——主图、类目、整册
     干净图数、走到哪一步（published/on_sale/killed_why）。
  2. seed 层（record 闭环）：每轮图搜**用哪张种子图**换回多少候选/过几闸。
     make_waves 消费 --raw 时回包带 seed 字段即可对账。

用法：
  python3 scripts/seed_ledger.py build                 # 回补 item 层（幂等，可重跑）
  python3 scripts/seed_ledger.py suggest --kw 围裙 [--top 8]
      # 出图搜前：按 yield 排序的可用种子（on_sale 优先、干净图数次之）
  python3 scripts/seed_ledger.py record --seed URL --round FILE.json --passed n1 --consumed n2
      # 每轮图搜+组波后一行命令闭环 seed 层
  python3 scripts/seed_ledger.py top --seed-file erp_data/seed_stats.csv

输出：
  erp_data/seed_ledger.csv   item 层（build 全量重写）
  erp_data/seed_stats.csv    seed 层（record 累加，append/upsert）
"""
import argparse
import csv
import glob
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
LEDGER = os.path.join(ROOT, "erp_data", "seed_ledger.csv")
STATS = os.path.join(ROOT, "erp_data", "seed_stats.csv")
PIPE_DIR = os.path.join(ROOT, "erp_data", "_run", "pipeline")
GATE_DIR = os.path.join(ROOT, "erp_data", "image_gate")
BACKFLOW = os.path.join(ROOT, "erp_data", "backflow.csv")

LEDGER_HDR = ["offer_id", "ttl_id", "leaf_cat", "main_image", "clean_total",
              "stage", "status", "killed_why", "updated"]
# passed=gates 口径（precheck 过闸）；waves_out=组波口径（make_waves 自动记）。
# 两层分开：种子→候选→入波→过闸是漏斗，混一个数就会自欺。
STATS_HDR = ["seed_url", "seed_offer", "rounds", "consumed", "waves_out",
             "passed", "pass_rate", "last_used"]


def _leaf_cat(detail_file):
    """detail JSON → 类目树叶子名。读不到返回 ''（新认领的品 toCategoryNameTree
    常为「系统自动匹配中」，此时回落标题词，由 suggest 端按 kw 过滤兜底）。"""
    try:
        with open(detail_file, encoding="utf-8") as fh:
            d = json.load(fh)
        cp = str(d.get("toCategoryNameTree") or "")
        parts = [x.strip() for x in cp.replace(">", ",").split(",") if x.strip()]
        if parts and "系统自动匹配" not in parts[-1]:
            return parts[-1]
        v2 = d["reqInfo"]["tikTokItemModel"]["productCreateRequestV2"]
        t = v2.get("title") or ""
        sys.path.insert(0, os.path.join(ROOT, "config"))
        import category_map as CM
        hs = CM.hits(t, "")
        return hs[0][1].split(">")[-1] if hs else ""
    except Exception:
        return ""


def _clean_total(ttl_id):
    p = os.path.join(GATE_DIR, str(ttl_id), "review.json")
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as fh:
            r = json.load(fh)
        return sum(1 for im in (r.get("images") or []) if im.get("verdict") == "L3_keep")
    except Exception:
        return None


def _first_main(ttl_id):
    p = os.path.join(GATE_DIR, str(ttl_id), "review.json")
    try:
        with open(p, encoding="utf-8") as fh:
            r = json.load(fh)
        for im in (r.get("images") or []):
            if "main" in (im.get("channels") or []) and im.get("url"):
                return im["url"]
    except Exception:
        pass
    return ""


def cmd_build(_args):
    onsale = set()
    if os.path.exists(BACKFLOW):
        with open(BACKFLOW, encoding="utf-8-sig") as fh:
            for r in csv.DictReader(fh):
                if str(r.get("offer_id") or "").strip():
                    onsale.add(str(r["offer_id"]).strip())
    rows, now = [], time.strftime("%Y-%m-%d %H:%M")
    for sp in sorted(glob.glob(os.path.join(PIPE_DIR, "*.json"))):
        try:
            with open(sp, encoding="utf-8") as fh:
                st = json.load(fh)
        except Exception:
            continue
        oid = str(st.get("offer_id") or os.path.basename(sp)[:-5])
        ttl = str(st.get("ttl_id") or "")
        stage = str(st.get("stage") or "")
        ct = _clean_total(ttl) if ttl else None
        if oid in onsale:
            status, why = "on_sale", ""
        elif stage in ("published", "publish", "done"):
            status, why = "published", ""
        elif ct is not None and ct < 5:
            status, why = "killed", "C⑦图册不足(%d)" % ct
        elif stage == "detail":
            status, why = "killed_or_stalled", "止于detail"
        elif stage in ("edit_dry", "approved"):
            status, why = "drafted", ""
        else:
            status, why = "other", stage
        df = st.get("detail_file") or ""
        rows.append({"offer_id": oid, "ttl_id": ttl, "leaf_cat": _leaf_cat(df),
                     "main_image": _first_main(ttl), "clean_total":
                     "" if ct is None else ct,
                     "stage": stage, "status": status, "killed_why": why,
                     "updated": now})
    with open(LEDGER, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=LEDGER_HDR)
        w.writeheader()
        w.writerows(rows)
    from collections import Counter
    c = Counter(r["status"] for r in rows)
    print("[seed_ledger] build：item 层 %d 行 → %s（%s）"
          % (len(rows), LEDGER, ", ".join("%s=%d" % kv for kv in c.most_common())))
    return 0


def cmd_suggest(args):
    if not os.path.exists(LEDGER):
        print("[seed_ledger] 先跑 build")
        return 2
    rows = list(csv.DictReader(open(LEDGER, encoding="utf-8-sig")))
    kw = (args.kw or "").strip()
    pool = [r for r in rows if r.get("main_image") and
            (not kw or kw in (r.get("leaf_cat") or "") or kw in (r.get("killed_why") or ""))]
    if kw:
        # leaf_cat 双向包含匹配（「围裙」↔叶名「围裙」；「防尘罩」↔「防尘罩」）；
        # 老品 leaf_cat 解析不出时不硬滤——排序里在售+干净图数仍会把好种子顶上来。
        strict = [r for r in pool if kw in (r.get("leaf_cat") or "")
                  or (r.get("leaf_cat") or "") in kw]
        pool = strict or pool
    # 排序：在售 > 干净图数 > 更新
    def key(r):
        return (r["status"] == "on_sale",
                int(r["clean_total"]) if str(r["clean_total"]).isdigit() else 0,
                r["updated"])
    pool.sort(key=key, reverse=True)
    print("[seed_ledger] 种子候选（kw=%s，共 %d，取前 %d）——图搜按此顺序用：" %
          (kw or "全部", len(pool), args.top))
    for r in pool[:args.top]:
        print("  %-16s 干净%-3s %-10s %s\n      %s"
              % (r["offer_id"], r["clean_total"] or "?", r["status"],
                 r["leaf_cat"], r["main_image"]))
    return 0


def cmd_record(args):
    seed = args.seed.strip()
    if not seed:
        print("[seed_ledger] --seed 必填（回包 JSON 的 seed 字段同值）")
        return 2
    seed_offer = ""
    if os.path.exists(LEDGER):
        for r in csv.DictReader(open(LEDGER, encoding="utf-8-sig")):
            if r.get("main_image") == seed:
                seed_offer = r["offer_id"]
                break
    rows = list(csv.DictReader(open(STATS, encoding="utf-8-sig"))) if os.path.exists(STATS) else []
    hit = next((r for r in rows if r.get("seed_url") == seed), None)
    wo = getattr(args, "waves_out", 0) or 0
    if hit:
        hit["rounds"] = str(int(hit["rounds"]) + 1)
        hit["consumed"] = str(int(hit["consumed"]) + args.consumed)
        hit["waves_out"] = str(int(hit.get("waves_out") or 0) + wo)
        hit["passed"] = str(int(hit["passed"]) + args.passed)
        hit["pass_rate"] = "%.2f" % (int(hit["passed"]) / max(1, int(hit["consumed"])))
        hit["last_used"] = time.strftime("%Y-%m-%d")
        if seed_offer and not hit.get("seed_offer"):
            hit["seed_offer"] = seed_offer
    else:
        rows.append({"seed_url": seed, "seed_offer": seed_offer, "rounds": "1",
                     "consumed": str(args.consumed), "waves_out": str(wo),
                     "passed": str(args.passed),
                     "pass_rate": "%.2f" % (args.passed / max(1, args.consumed)),
                     "last_used": time.strftime("%Y-%m-%d")})
    with open(STATS, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=STATS_HDR)
        w.writeheader()
        w.writerows(rows)
    row = next((r for r in rows if r.get("seed_url") == seed), None)
    print("[seed_ledger] record：seed=%s… rounds=%s consumed=%s waves_out=%s passed=%s → %s"
          % (seed[:40], row["rounds"], row["consumed"], row["waves_out"],
             row["passed"], STATS))
    return 0


def auto_record(seed_url, consumed=0, waves_out=0):
    """make_waves 侧自动入账（免人敲命令）：只累 rounds/consumed/waves_out。
    passed 由 record --passed 在过闸后回填。seed_url 空/异常静默——账本
    永远不能把组波主流程带崩。
    注意：这里用 SimpleNamespace，**不能**在函数里写 `class _A: x=consumed`——
    类体命名空间不回落函数局部作用域，会 NameError（首版踩过，被 except 吞掉，
    表现为 auto_record 永远 False）。"""
    try:
        if not seed_url:
            return False
        from types import SimpleNamespace
        cmd_record(SimpleNamespace(seed=seed_url, consumed=consumed,
                                   waves_out=waves_out, passed=0))
        return True
    except Exception:
        return False


def cmd_top(_args):
    if not os.path.exists(STATS):
        print("[seed_ledger] 还没有 seed 层记录（每轮图搜后 record）")
        return 0
    rows = list(csv.DictReader(open(STATS, encoding="utf-8-sig")))
    rows.sort(key=lambda r: (float(r["pass_rate"]), int(r["passed"])), reverse=True)
    for r in rows:
        print("  %s… rounds=%s consumed=%s passed=%s rate=%s (%s)"
              % (r["seed_url"][:52], r["rounds"], r["consumed"], r["passed"],
                 r["pass_rate"], r["seed_offer"] or "offer?"))
    return 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    s = sub.add_parser("suggest")
    s.add_argument("--kw", default="")
    s.add_argument("--top", type=int, default=8)
    r = sub.add_parser("record")
    r.add_argument("--seed", required=True)
    r.add_argument("--round", default="", help="本轮回包 JSON（信息性）")
    r.add_argument("--consumed", type=int, default=0)
    r.add_argument("--passed", type=int, default=0)
    r.add_argument("--waves-out", dest="waves_out", type=int, default=0)
    sub.add_parser("top")
    a = ap.parse_args()
    return {"build": cmd_build, "suggest": cmd_suggest,
            "record": cmd_record, "top": cmd_top}[a.cmd](a)


if __name__ == "__main__":
    sys.path.insert(0, HERE)
    sys.exit(main())
