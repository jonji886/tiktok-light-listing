#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""metrics.py — 效能指标统一口径（L0 交付 / L1 效率 / L2 质量 / L3 成本）

为什么要有这个脚本（第一性原理）：
  「提效」= 分母(基线) − 分子(现状)，缺分母就只是「现在耗时多少」，不是提效。
  本脚本把散落在 tiktok_logs.csv / timing 账本 / onsale 快照 / cost 账本里的
  数字，收成一张**每个指标都有分母**的表；取不到的标 INSUFFICIENT_DATA，
  不清零、不外推、不用旧快照顶替。

四层口径 + 一层人机协作（详见 config/metrics.yaml 注释）：
  L0 交付  首次发布成功率、最终成功率、端到端在售率（平台 ACTIVATE / 发布 success）
  L1 效率  批次墙钟、脚本实占、agent 空转、分钟/品、人工基线对比（提效倍数）
  L2 质量  返工率、返工耗时、发布失败原因分布（快的同时有没有变糙）
  L3 成本  ¥/品（LinkFox 点 + 百炼次 + Aidge 张，单价见 config/metrics.yaml）
  HIR 人机  人工介入次数/品、人工在环分钟/品（2026-11-30 新增）

为什么加 HIR：L1 只说明「机器跑多快」，HIR 才说明「人还得插手几次」。
一个 0 次人工介入的流水线和一个每品都要点两次的流水线，墙钟可以一样，价值差一倍。

文档同步（数字不靠人记）：
  python3 scripts/doc_consistency.py write   # 把现算值回写到 README/docs 的绑定点
  python3 scripts/doc_consistency.py check   # CI：不一致即退出码 1

用法：
  python3 scripts/metrics.py report                # markdown 到 stdout
  python3 scripts/metrics.py report --json         # 机读
  python3 scripts/metrics.py report --out erp_data/_run/metrics_report.md
  python3 scripts/metrics.py baseline record --kind manual --items 3 --minutes 58
  python3 scripts/metrics.py baseline list
  python3 scripts/metrics.py baseline guide        # 人工基线怎么测（30 分钟版）
  python3 scripts/metrics.py rework add --offer 123 --minutes 8 --reason D6 --batch 20261126_my10c
  python3 scripts/metrics.py cost record --run 20261126_my10b --linkfox-image 12 --bailian 3 --aidge-images 0
  python3 scripts/metrics.py onsale                # 在售快照摘要（离线）
  python3 scripts/metrics.py gate                  # L0 阈值门禁（退出码 1 = 不达标）

纪律：
  - 全离线：只读本地 CSV/JSONL/JSON，不联网、不碰 token；
  - 在售率需 onsale 快照，由 `verify_batch.py --all --json erp_data/onsale_snapshot.json` 生成；
  - 分母 < min_sample 标 SMALL_SAMPLE；无分母标 INSUFFICIENT_DATA；两者都不当结论用。
"""
import argparse
import csv
import glob
import json
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CFG_PATH = os.path.join(ROOT, "config", "metrics.yaml")
sys.path.insert(0, HERE)

DEFAULT_PATHS = {
    "logs": "erp_data/tiktok_logs.csv",
    "backflow": "erp_data/backflow.csv",
    "onsale_snapshot": "erp_data/onsale_snapshot.json",
    "timing_dir": "erp_data/_run/timing",
    "baseline": "erp_data/baseline.csv",
    "cost_ledger": "erp_data/_run/cost.jsonl",
    "rework": "erp_data/rework.csv",
    "trace_dir": "erp_data/_run/trace",
    "category_eval": "erp_data/_run/category_eval.json",
    "reconciliation": "erp_data/_run/reconciliation.json",
    "gate_health": "erp_data/_run/gate_health.json",
}

BASELINE_HEADER = ["date", "kind", "items", "minutes", "minutes_per_item", "operator", "note"]
REWORK_HEADER = ["date", "batch", "offer_id", "minutes", "reason", "note"]


# ── 配置（扁平 key: value，无 PyYAML 依赖）─────────────────────────────────
def load_cfg(path=None):
    d = {}
    p = path or CFG_PATH
    if not os.path.exists(p):
        return d
    for line in open(p, encoding="utf-8"):
        s = line.strip()
        if not s or s.startswith("#") or ":" not in s:
            continue
        k, v = s.split(":", 1)
        v = v.strip()
        if "#" in v and not v.endswith('"'):
            v = v.split("#", 1)[0].strip()
        d[k.strip()] = v
    return d


def cstr(cfg, key, default=""):
    v = cfg.get(key)
    return default if v in (None, "") else v


def cnum(cfg, key, default=0.0):
    try:
        return float(cfg.get(key, default))
    except (TypeError, ValueError):
        return default


def cint(cfg, key, default=0):
    try:
        return int(float(cfg.get(key, default)))
    except (TypeError, ValueError):
        return default


def cpath(cfg, key):
    return os.path.join(ROOT, cstr(cfg, "paths." + key, DEFAULT_PATHS[key]))


# ── 通用工具 ────────────────────────────────────────────────────────────────
def read_csv(path, header=None):
    """读 CSV；文件不存在返回 []（由调用方判 INSUFFICIENT_DATA，不静默造数）。"""
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def append_csv(path, header, row):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=header)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in header})


def read_jsonl(path):
    if not os.path.exists(path):
        return []
    out = []
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def union_len(intervals):
    """区间并集长度：嵌套不重复计，并发不虚增（与 timing_report 同口径）。"""
    if not intervals:
        return 0.0
    iv = sorted(intervals)
    total, cs, ce = 0.0, iv[0][0], iv[0][1]
    for s, e in iv[1:]:
        if s > ce:
            total += ce - cs
            cs, ce = s, e
        elif e > ce:
            ce = e
    return total + (ce - cs)


def M(layer, name, num, den, unit="", note="", min_sample=20, den_label="全部"):
    """一条指标。num/den 任一缺失 → INSUFFICIENT_DATA；den < min_sample → SMALL_SAMPLE。

    num 为 None 也算缺（2026-11-30：HIR 的「在环分钟」在没有 wait_minutes 时是未知，
    不是 0）；否则 float(None) 会直接抛 TypeError。
    """
    if den in (None, 0) or num is None:
        return dict(layer=layer, name=name, value=None, num=num, den=den, unit=unit,
                    status="INSUFFICIENT_DATA", note=note or "无分母（数据未采集）",
                    den_label=den_label)
    v = float(num) / float(den)
    st = "OK" if den >= min_sample else "SMALL_SAMPLE"
    return dict(layer=layer, name=name, value=v, num=num, den=den, unit=unit,
                status=st, note=note, den_label=den_label)


def MR(layer, name, value, unit="", note="", samples=0, den_label="样本", fro=""):
    """预计算值（比值/中位数之类不需要再除的），n 按样本数报，不伪装成分母。"""
    if value is None:
        return dict(layer=layer, name=name, value=None, num=0, den=0, unit=unit,
                    status="INSUFFICIENT_DATA", note=note, den_label=den_label)
    st = "OK" if samples >= 3 else ("SMALL_SAMPLE" if samples else "SINGLE_SAMPLE")
    return dict(layer=layer, name=name, value=float(value), num=round(float(value), 4),
                den=samples, unit=unit, status=st, note=note, den_label=den_label,
                fro=fro or "%d %s" % (samples, den_label))


def fmt_metric(m):
    if m["value"] is None:
        val = "INSUFFICIENT_DATA"
    elif m["unit"] == "%":
        val = "%.1f%%" % (100 * m["value"])
    elif m["unit"] == "min":
        val = "%.2f" % m["value"]
    elif m["unit"] == "cny":
        val = "¥%.4f" % m["value"]
    elif m["unit"] == "x":
        val = "%.2f×" % m["value"]
    else:
        val = "%.3f" % m["value"]
    if m.get("fro"):
        return val, m["fro"]
    if m.get("num") is None:
        return val, "—"
    fro = "—" if m["den"] in (None, 0) else "%s/%s %s" % (m["num"], m["den"], m["den_label"])
    return val, fro


# ── L0 交付 ────────────────────────────────────────────────────────────────
def load_publish_logs(path):
    """货源级发布记录：{offer: [{status, time, fail_reason, shop}]}，按时间升序。"""
    rows = read_csv(path)
    by = {}
    for r in rows:
        oid = (r.get("货源ID") or "").strip()
        if not oid:
            continue
        by.setdefault(oid, []).append(dict(
            status=(r.get("状态") or "").strip(),
            time=(r.get("发布时间") or "").strip(),
            fail=(r.get("失败原因") or "").strip(),
            shop=(r.get("店铺") or "").strip()))
    for k in by:
        by[k].sort(key=lambda x: x["time"])
    return by


def snapshot_on_sale(cfg):
    """读在售快照 → (dict offer→row, meta)。缺失返回 ({}, None)。"""
    p = cpath(cfg, "onsale_snapshot")
    if not os.path.exists(p):
        return {}, None
    try:
        d = json.load(open(p, encoding="utf-8"))
    except ValueError:
        return {}, None
    res = d.get("results") or {}
    return res, d


def l0(cfg, logs_path=None):
    by = load_publish_logs(logs_path or cpath(cfg, "logs"))
    total = len(by)
    first_ok = sum(1 for o, rs in by.items() if rs and rs[0]["status"] == "success")
    final_ok = sum(1 for o, rs in by.items() if any(x["status"] == "success" for x in rs))
    retried = sum(1 for o, rs in by.items() if len(rs) > 1)
    ms = cint(cfg, "min_sample", 20)

    snap, meta = snapshot_on_sale(cfg)
    got_snap = bool(snap)
    snap_note = ""
    if meta:
        snap_note = "快照 %s" % (meta.get("generated") or "?")
        try:
            age_h = (time.time() - time.mktime(time.strptime(meta["generated"][:19],
                                                             "%Y-%m-%dT%H:%M:%S"))) / 3600.0
            if age_h > cnum(cfg, "l0.snapshot_max_age_h", 72):
                snap_note = "⚠ 快照已过期 %.0fh（重新生成）" % age_h
        except (KeyError, ValueError, TypeError):
            pass

    out = [M("L0", "首次发布成功率", first_ok, total, "%",
             "首次提交即 success 的货源 / 有发布记录的货源（本地 CSV 口径）", ms, "货源"),
           M("L0", "最终发布成功率", final_ok, total, "%",
             "含重试后 success 的货源 / 有发布记录的货源", ms, "货源")]

    # 在售率：统一用快照做分子分母（同一时点、同一范围），不与 CSV 混比。
    # 分母 = 发布 success 且状态可判定的货源；查询失败（网络/无回包）算 UNKNOWN，不进分母。
    snap_ctx = dict(total=0, success=0, on_sale=0, decided=0, unknown=[], status={})
    if got_snap:
        vals = snap.values()
        succ = [v for v in vals if (v.get("log_status") == "success")]
        decided = [v for v in succ if v.get("product_status")]
        unknown = [v for v in succ if not v.get("product_status")]
        on = sum(1 for v in decided if v.get("on_sale"))
        st = {}
        for v in vals:
            k = v.get("product_status") or ("LOG_FAIL" if v.get("log_status") != "success" else "UNKNOWN")
            st[k] = st.get(k, 0) + 1
        snap_ctx = dict(total=len(list(vals)), success=len(succ), on_sale=on,
                        decided=len(decided),
                        unknown=[str(k) for k, v in snap.items()
                                 if v.get("log_status") == "success"
                                 and not v.get("product_status")], status=st)
        out.append(M("L0", "端到端在售率", on, len(decided), "%",
                     "平台 ACTIVATE / 发布 success 且可判定；%s" % (snap_note or "快照"),
                     ms, "在售/可判定"))
        out.append(M("L0", "在售状态可判定率", len(decided), len(succ), "%",
                     "可判定状态 / 发布 success；查询失败=UNKNOWN，不算失败",
                     ms, "可判定/成功"))
    else:
        out.append(M("L0", "端到端在售率", None, 0, "%",
                     "无快照：python3 scripts/verify_batch.py --all --json "
                     "erp_data/onsale_snapshot.json", ms))
    ctx = dict(total_offers=total, first_ok=first_ok, final_ok=final_ok,
               retried=retried, on_sale=snap_ctx["on_sale"] if got_snap else None,
               snapshot=bool(got_snap), snapshot_note=snap_note,
               snap=snap_ctx, fail_reasons={})
    for o, rs in by.items():
        for x in rs:
            if x["status"] != "success" and x["fail"]:
                k = x["fail"][:60]
                ctx["fail_reasons"][k] = ctx["fail_reasons"].get(k, 0) + 1
    return out, ctx


# ── L1 效率 ────────────────────────────────────────────────────────────────
def _auto_items(rows):
    """自动推断该批次品数：只认 publish 阶段带 offer_id 的记录（driver 批量发布不带）。"""
    oids = {str((r.get("meta") or {}).get("offer_id") or "") for r in rows
            if "publish" in (r.get("module") or "")}
    oids.discard("")
    return len(oids)


def scan_runs(cfg):
    """逐个账本算墙钟/脚本实占/空转/品数，带异常剔除。返回 (rows, excluded_map)。"""
    tdir = cpath(cfg, "timing_dir")
    max_span = cnum(cfg, "l1.max_span_s", 7200)
    max_wall = cnum(cfg, "l1.max_run_wall_s", 28800)
    min_items = cint(cfg, "l1.min_items", 3)
    runs, excluded = [], {}
    for f in sorted(glob.glob(os.path.join(tdir, "*.jsonl"))):
        run = os.path.basename(f)[:-6]
        if run.startswith("_") or ".rejected" in run:
            continue                      # 隔离/剔除留档不进统计
        rows = read_jsonl(f)
        if not rows:
            continue
        kept = [r for r in rows if r.get("dur", 0) <= max_span and
                (r.get("t1", 0) >= r.get("t0", 0))]
        bad = len(rows) - len(kept)
        if not kept:
            continue
        excluded[run] = bad
        wall = max(r["t1"] for r in kept) - min(r["t0"] for r in kept)
        busy = union_len([(r["t0"], r["t1"]) for r in kept if r.get("dur", 0) > 0])
        items = cint(cfg, "run.items.%s" % run, 0) or _auto_items(kept)
        valid = wall <= max_wall and items >= min_items
        runs.append(dict(
            run=run, records=len(kept), excluded=bad, wall_s=round(wall, 1),
            busy_s=round(busy, 1), gap_s=round(max(wall - busy, 0), 1),
            items=items, valid=valid,
            wall_per_item=(round(wall / 60.0 / items, 2) if items else None),
            busy_per_item=(round(busy / 60.0 / items, 2) if items else None),
            idle_share=(round(100.0 * max(wall - busy, 0) / wall, 1) if wall > 0 else None),
            invalid_reason=("" if valid else
                            ("墙钟超阈值" if wall > max_wall else "品数不足或未知"))))
    return runs, excluded


def load_baseline(cfg):
    return read_csv(cpath(cfg, "baseline"))


def l1(cfg, prefer_run=""):
    runs, excluded = scan_runs(cfg)
    valid = [r for r in runs if r["valid"]]
    base = load_baseline(cfg)

    def pick(kind):
        rs = [b for b in base if (b.get("kind") or "") == kind and b.get("minutes_per_item")]
        return rs[-1] if rs else None

    man, aut = pick("manual"), pick("auto")
    manual_mpi = float(man["minutes_per_item"]) if man else None
    if aut:
        auto_mpi, auto_src = float(aut["minutes_per_item"]), "baseline 登记（auto）"
    else:
        sel = next((r for r in valid if prefer_run and r["run"] == prefer_run), None)
        if sel and sel["wall_per_item"]:
            auto_mpi, auto_src = sel["wall_per_item"], "批次 %s 墙钟/品" % sel["run"]
        elif valid:
            vals = [r["wall_per_item"] for r in valid if r["wall_per_item"]]
            auto_mpi, auto_src = (round(statistics.median(vals), 2) if vals else None,
                                  "有效批次墙钟/品中位数（n=%d）" % len(vals))
        else:
            auto_mpi, auto_src = None, "无有效批次"

    ms = cint(cfg, "min_sample", 3)
    out = []
    if manual_mpi and auto_mpi:
        out.append(M("L1", "单品行耗时（vs 人工）", auto_mpi, manual_mpi, "min",
                     "现状 %s；基线 %s（人工 %s 品 %.0f min）"
                     % (auto_src, man.get("date", "?"), man.get("items"), float(man.get("minutes", 0))),
                     ms, "基线分钟/品"))
        out.append(M("L1", "提效倍数（vs 人工）", manual_mpi, auto_mpi, "x",
                     "基线单耗 / 现状单耗；≥1 为提效", 3, "现状分钟/品"))
        out.append(M("L1", "节省工时占比", manual_mpi - auto_mpi, manual_mpi, "%",
                     "(基线单耗 − 现状单耗) / 基线单耗", 3, "基线分钟/品"))
    else:
        miss = []
        if not manual_mpi:
            miss.append("人工基线未测（跑 `metrics.py baseline guide`）")
        if not auto_mpi:
            miss.append("无有效自动批次")
        out.append(M("L1", "单品行耗时（vs 人工）", None, 0, "min", "；".join(miss), 3))
        out.append(M("L1", "提效倍数（vs 人工）", None, 0, "x", "缺基线或缺现状", 3))

    # 内部 A/B：不依赖人工基线，只证明编排改造本身的收益（同目标同批次口径）
    b_run, f_run = cstr(cfg, "ab.base_run", ""), cstr(cfg, "ab.fast_run", "")
    rb = next((r for r in runs if r["run"] == b_run and r["wall_per_item"]), None)
    rf = next((r for r in runs if r["run"] == f_run and r["wall_per_item"]), None)
    if rb and rf:
        out.append(MR("L1", "编排提速倍数（内部 A/B）",
                      rb["wall_per_item"] / rf["wall_per_item"], "x",
                      "%s：%s %.2f → %s %.2f min/品（墙钟口径）"
                      % (cstr(cfg, "ab.label", "A/B"), b_run, rb["wall_per_item"],
                         f_run, rf["wall_per_item"]), 2, "对比批次",
                      fro="%.2f ÷ %.2f min/品" % (rb["wall_per_item"], rf["wall_per_item"])))

    med = None
    if valid:
        med = statistics.median([r["wall_per_item"] for r in valid if r["wall_per_item"]])
        out.append(MR("L1", "有效批次单耗中位数", med, "min",
                      "仅 valid 批次，剔除异常跨度与品数未知批次", len(valid), "批"))
    ctx = dict(runs=runs, excluded=excluded, manual_baseline=man, auto_baseline=aut,
               auto_mpi=auto_mpi, auto_src=auto_src, manual_mpi=manual_mpi,
               median_mpi=med, valid_runs=len(valid),
               ab=dict(base=b_run, fast=f_run,
                       base_mpi=(rb["wall_per_item"] if rb else None),
                       fast_mpi=(rf["wall_per_item"] if rf else None),
                       label=cstr(cfg, "ab.label", "")))
    return out, ctx


# ── L2 质量 ────────────────────────────────────────────────────────────────
def l2(cfg, l0ctx):
    rew = read_csv(cpath(cfg, "rework"))
    runs, _ = scan_runs(cfg)
    items_by_run = {r["run"]: r["items"] for r in runs if r["items"]}
    ms = cint(cfg, "min_sample", 20)

    # 按批次归集：只有 batch 已知且该批品数已知时才进分母（不拿未知品数硬除）
    per_batch = {}
    for r in rew:
        b = (r.get("batch") or "未标注").strip()
        d = per_batch.setdefault(b, dict(offers=set(), minutes=0.0, reasons={}))
        oid = (r.get("offer_id") or "").strip()
        if oid:
            d["offers"].add(oid)
        try:
            d["minutes"] += float(r.get("minutes") or 0)
        except ValueError:
            pass
        k = (r.get("reason") or "未标注").strip() or "未标注"
        d["reasons"][k] = d["reasons"].get(k, 0) + 1

    # 分母 = 全部「品数已知」批次的累计品数（不是只算有返工的批次，否则率被抬高）
    den = sum(items_by_run.values())
    num = sum(len(d["offers"]) for b, d in per_batch.items() if items_by_run.get(b))
    mins = round(sum(d["minutes"] for b, d in per_batch.items() if items_by_run.get(b)), 2)

    out = [M("L2", "返工率", num, den, "%",
             "人工返工品数 / 品数已知批次累计品数（%d 批）；若批次间有同品重发，分母偏大、率偏保守"
             % len(items_by_run), ms, "返工/品"),
           M("L2", "返工耗时/品", mins, den, "min",
             "返工人工分钟 / 品数已知批次累计品数", ms, "分钟/品")]
    pub_total = l0ctx.get("total_offers") or 0
    out.append(M("L2", "发布失败率", pub_total - l0ctx.get("first_ok", 0), pub_total, "%",
                 "1 − 首次发布成功率（同 L0 分母）", ms, "货源"))
    ctx = dict(rework_offers=num, rework_minutes=mins, denominator=den,
               per_batch={b: dict(offers=sorted(d["offers"]), minutes=round(d["minutes"], 1),
                                  items=items_by_run.get(b, 0), reasons=d["reasons"])
                          for b, d in per_batch.items()},
               rework_by_reason={})
    for d in per_batch.values():
        for k, v in d["reasons"].items():
            ctx["rework_by_reason"][k] = ctx["rework_by_reason"].get(k, 0) + v
    return out, ctx


# ── L3 成本 ────────────────────────────────────────────────────────────────
def price_table(cfg):
    pt = cnum(cfg, "price.linkfox_point_cny", 0.0077)
    return [
        ("LinkFox dld/productSearch（词搜）", "%.4f 元/次" % (pt * cnum(cfg, "price.linkfox_search_points", 9)),
         "VERIFIED 2026-11-20 消耗记录页"),
        ("LinkFox alibaba1688/imageSearch（图搜）", "%.4f 元/次" % (pt * cnum(cfg, "price.linkfox_image_points", 5)),
         "VERIFIED 2026-11-20 消耗记录页"),
        ("LinkFox OAuth（authorizeUrl/authorizedStores）",
         "%.4f 元/次" % (pt * cnum(cfg, "price.linkfox_oauth_points", 10)),
         "THIRD_PARTY_ONLY（Nexscope 文档口径）"),
        ("LinkFox alibaba1688/sku", "未计价（扣费 UNKNOWN）", "UNKNOWN —— 下批核对消耗记录页"),
        ("百炼 find_product", "%.3f 元/次" % cnum(cfg, "price.bailian_call_cny", 0.058),
         "VERIFIED MCP 广场计费标准页"),
        ("Aidge 擦字 NonObjectRemoveElements", "%.3f 元/张" % cnum(cfg, "price.aidge_erase_cny", 0.025),
         "VERIFIED replay-log 实测"),
    ]


def cost_of_row(cfg, r):
    pt = cnum(cfg, "price.linkfox_point_cny", 0.0077)
    c = 0.0
    c += float(r.get("linkfox_search") or 0) * cnum(cfg, "price.linkfox_search_points", 9) * pt
    c += float(r.get("linkfox_image") or 0) * cnum(cfg, "price.linkfox_image_points", 5) * pt
    c += float(r.get("linkfox_oauth") or 0) * cnum(cfg, "price.linkfox_oauth_points", 10) * pt
    c += float(r.get("linkfox_sku") or 0) * cnum(cfg, "price.linkfox_sku_points", 0) * pt
    c += float(r.get("bailian") or 0) * cnum(cfg, "price.bailian_call_cny", 0.058)
    c += float(r.get("aidge_images") or 0) * cnum(cfg, "price.aidge_erase_cny", 0.025)
    return c


def l3(cfg):
    rows = read_jsonl(cpath(cfg, "cost_ledger"))
    runs, _ = scan_runs(cfg)
    items_by_run = {r["run"]: r["items"] for r in runs if r["items"]}
    total = sum(cost_of_row(cfg, r) for r in rows)
    offers = {(r.get("offer_id") or "") for r in rows if (r.get("offer_id") or "")}
    per_run = {}
    for r in rows:
        run = r.get("run") or "未标注"
        per_run[run] = per_run.get(run, 0.0) + cost_of_row(cfg, r)
    den = len(offers) if offers else (sum(v for k, v in items_by_run.items() if k in per_run) or 0)
    out = [M("L3", "工具成本/品", total if rows else None, den if rows else 0, "cny",
             "LinkFox 点 + 百炼次 + Aidge 张；无成本账本则为 O 成本口径未建",
             cint(cfg, "min_sample", 5), "品"),
           M("L3", "批次工具成本", total if rows else None, 1 if rows else 0, "cny",
             "全部已记账批次的合计（记录 %d 条）" % len(rows), 1, "批")]
    return out, dict(records=len(rows), total_cny=round(total, 4), per_run=per_run,
                     prices=price_table(cfg))


# ── HIR 人机协作 ───────────────────────────────────────────────────────────
def hir(cfg):
    """人工介入成本：决定「这套东西能不能替人」的指标，不是「跑多快」。

    口径（分母统一为「有轨迹的任务数」，即一个 task = 一个货源）：
      人工介入次数/品 = human_approve 事件数 / 任务数
      人工在环分钟/品 = Σ meta.wait_minutes / 任务数
    数据源：erp_data/_run/trace/*.jsonl（publish_one 在 CP1/CP2 授权时写入）。
    纪律：老事件没有 wait_minutes 不算 0，不进分子，单列 missing_wait 计数。
    """
    d = cpath(cfg, "trace_dir")
    files = sorted(glob.glob(os.path.join(d, "*.jsonl")))
    tasks, approves, waits, nowait = set(), 0, 0.0, 0
    for p in files:
        for r in read_jsonl(p):
            tid = r.get("task_id")
            if tid:
                tasks.add(tid)
            if r.get("action") == "human_approve":
                approves += 1
                w = (r.get("meta") or {}).get("wait_minutes")
                if isinstance(w, (int, float)):
                    waits += float(w)
                else:
                    nowait += 1
    n = len(tasks)
    ms = cint(cfg, "hir.min_samples", 3)
    zero_note = ""
    if n and not approves:
        zero_note = "⚠ 0 次介入 ≠ 全自动：这批任务走 driver 直发，没经过 CP1/CP2（见 README 已知限制）；"
    out = [M("HIR", "人工介入次数/品", approves if n else None, n, "",
             zero_note + "CP1/CP2 授权事件数 / 有轨迹任务数", ms, "任务"),
           M("HIR", "人工在环分钟/品", round(waits, 2) if (n and waits) else None, n, "min",
             "Σ wait_minutes / 任务数；%d 条授权事件缺时长（老埋点）不入分子" % nowait,
             ms, "任务")]
    return out, dict(trace_files=len(files), tasks=n, approves=approves,
                     wait_minutes=round(waits, 2), missing_wait=nowait)


# ── L4/L5/L6 可辩护性（P0 映射 / P1 对账 / P2 闸门，2026-12-02）───────────
# 这三层的原始数据由独立脚本算好落 JSON，metrics 只读不重算——避免两份口径。
def _read_json(path):
    if not path:
        return None
    try:
        return json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return None


def l4(cfg):
    """类目映射：错误率是门禁指标，弃权率是人工成本，两者不许合成一个「准确率」。"""
    d = _read_json(cpath(cfg, "category_eval"))
    m = (d or {}).get("metrics") or {}
    n = m.get("n") or 0
    out = [M("L4", "类目映射错误率", m.get("wrong"), n, "%",
             "给了建议且 ID 不符 / 全部｜门禁=gate.category_error_rate（防退化底线）", 50, "样本"),
           M("L4", "类目映射覆盖率", m.get("hit"), n, "%",
             "给建议 / 全部；弃权不算错，但吃人工", 50, "样本"),
           M("L4", "类目映射弃权率", m.get("abstain"), n, "%",
             "歧义 + 无叶子 + 未收录 / 全部", 50, "样本"),
           M("L4", "类目映射Top-1", m.get("correct"), m.get("hit"), "%",
             "猜对 / 给建议（不含弃权）", 50, "建议")]
    return out, dict(n=n, invalid=len((d or {}).get("invalid_map_entries") or []),
                     map_size=(d or {}).get("map_size"),
                     generated=(d or {}).get("generated"))


def l5(cfg):
    """批次对账：合格批次率 + 每批静默丢行数。丢行比失败危险，所以单列。"""
    d = _read_json(cpath(cfg, "reconciliation")) or {}
    tot = d.get("runs_total") or 0
    okn = d.get("runs_ok") or 0
    unexp = d.get("unexplained")
    out = [M("L5", "对账批次合格率", okn, tot, "%",
             "恒等式全成立的批次数 / 有 driver 日志的批次数", 5, "批次"),
           M("L5", "每批静默丢行", unexp, tot, "个/批",
             "UNEXPLAINED 差额数 / 批次数；目标 0", 5, "批次")]
    return out, dict(runs=tot, ok=okn, unexplained=unexp,
                     generated=d.get("generated"))


def l6(cfg):
    """闸门健康：过闸率 + 两个主闸的拦截率。不判对错，只给依据。"""
    d = _read_json(cpath(cfg, "gate_health")) or {}
    gh = d.get("gate_health") or {}
    cand = gh.get("candidates") or 0
    codes = {c.get("code"): c for c in (gh.get("codes") or [])}
    c7 = codes.get("C⑦") or {}
    b5 = codes.get("B⑤") or {}
    out = [M("L6", "候选过闸率", gh.get("passed"), cand, "%",
             "过闸 / 候选（109 份 precheck 报告合计）", 50, "候选"),
           M("L6", "图片闸门拦截率C7", c7.get("n"), cand, "%",
             "抽样预杀 / 候选；当前最大淘汰源", 50, "候选"),
           M("L6", "价格闸门拦截率(B⑤)", b5.get("n"), cand, "%",
             "来源价低于门槛 / 候选", 50, "候选")]
    return out, dict(candidates=cand, passed=gh.get("passed"),
                     reports=gh.get("reports"), generated=d.get("generated"))


# ── 渲染 ────────────────────────────────────────────────────────────────────
def build(cfg, prefer_run=""):
    l0m, l0c = l0(cfg)
    l1m, l1c = l1(cfg, prefer_run)
    l2m, l2c = l2(cfg, l0c)
    l3m, l3c = l3(cfg)
    hm, hc = hir(cfg)
    l4m, l4c = l4(cfg)
    l5m, l5c = l5(cfg)
    l6m, l6c = l6(cfg)
    return dict(generated=time.strftime("%Y-%m-%dT%H:%M:%S"),
                layers={"L0": l0m, "L1": l1m, "L2": l2m, "L3": l3m,
                        "L4": l4m, "L5": l5m, "L6": l6m, "HIR": hm},
                ctx=dict(l0=l0c, l1=l1c, l2=l2c, l3=l3c, l4=l4c, l5=l5c, l6=l6c, hir=hc))


def render_md(rep, cfg):
    c = rep["ctx"]
    L = ["# 效能指标报告（L0 交付 / L1 效率 / L2 质量 / L3 成本 / "
         "L4 映射 / L5 对账 / L6 闸门 / HIR 人机协作）", "",
         "> 生成 %s｜口径单一来源 `config/metrics.yaml`｜"
         "纪律：每项带分母，无数据标 INSUFFICIENT_DATA，不清零不外推。" % rep["generated"], ""]
    names = {"L0": "L0 交付（能不能稳定交付）", "L1": "L1 效率（人效提了多少）",
             "L2": "L2 质量（快的同时有没有变糙）", "L3": "L3 成本（一遍铺货花多少钱）",
             "L4": "L4 映射（类目建议准不准）", "L5": "L5 对账（有没有静默丢行）",
             "L6": "L6 闸门（阈值拦的是不是真问题）",
             "HIR": "HIR 人机协作（人工还得插手多少次）"}
    for k in ("L0", "L1", "L2", "L3", "L4", "L5", "L6", "HIR"):
        L += ["## " + names[k], "", "| 指标 | 值 | 分子/分母 | n | 状态 | 口径/备注 |",
              "|---|---|---|---|---|---|"]
        for m in rep["layers"][k]:
            val, fro = fmt_metric(m)
            L.append("| %s | %s | %s | %s | %s | %s |"
                     % (m["name"], val, fro, m["den"] or 0, m["status"], m["note"] or ""))
        L.append("")

    l0c = c["l0"]
    L += ["### L0 明细", "",
          "- 本地发布日志（最近 100 条）有记录货源：**%d**；首次 success %d、含重试 success %d、发生重试 %d"
          % (l0c["total_offers"], l0c["first_ok"], l0c["final_ok"], l0c["retried"]),
          "- 在售快照：%s" % (l0c["snapshot_note"] or "**未生成**"
                          "（`python3 scripts/verify_batch.py --all --json erp_data/onsale_snapshot.json`）"), ""]
    sc = l0c.get("snap") or {}
    if sc.get("total"):
        L += ["- 快照覆盖 **%d** 个货源（近 31 天日志，比本地 CSV 宽，两者不可混比）；"
              "发布 success %d、状态可判定 %d、在售 %d"
              % (sc["total"], sc["success"], sc["decided"], sc["on_sale"]),
              "- 状态分布：" + "；".join("%s=%d" % (k, v)
                                   for k, v in sorted(sc["status"].items(), key=lambda x: -x[1]))]
        if sc.get("unknown"):
            L.append("- UNKNOWN（详情查询失败，未计入分母）：%s" % ", ".join(sc["unknown"]))
        L.append("")
    if l0c["fail_reasons"]:
        L.append("| 发布失败原因（原文截断 60 字） | 次数 |")
        L.append("|---|---|")
        for k, v in sorted(l0c["fail_reasons"].items(), key=lambda x: -x[1])[:8]:
            L.append("| %s | %d |" % (k.replace("|", "丨"), v))
        L.append("")

    L += ["### L1 批次趋势（异常跨度已剔除）", "",
          "| 批次 | 记录 | 剔除 | 墙钟 | 脚本实占 | agent空转 | 品数 | 分钟/品 | 有效 |",
          "|---|---|---|---|---|---|---|---|---|"]
    for r in sorted(c["l1"]["runs"], key=lambda x: x["run"]):
        L.append("| %s | %d | %d | %.1fmin | %.1fmin | %.1f%% | %s | %s | %s |"
                 % (r["run"], r["records"], r["excluded"], r["wall_s"] / 60.0,
                    r["busy_s"] / 60.0, r["idle_share"] or 0, r["items"] or "?",
                    ("%.2f" % r["wall_per_item"]) if r["wall_per_item"] else "—",
                    "✓" if r["valid"] else "✗ " + (r["invalid_reason"] or "")))
    L.append("")
    L.append("> 列口径：「剔除」= 单条 span 超 `l1.max_span_s`（默认 2h）的记录数；"
             "「✗ 墙钟超阈值」= 批内有跨天未闭合记录（整批不进均值）；"
             "「品数 ?」= 该批未在 `config/metrics.yaml → run.items` 登记且账本无 offer_id，min/品 不可算。")
    L.append("")
    ab = c["l1"].get("ab") or {}
    if ab.get("base_mpi") and ab.get("fast_mpi"):
        L.append("- 内部 A/B（不含人工基线）：%s → **%.2f×**（%s %.2f → %s %.2f min/品，%s）"
                 % (ab.get("label") or "A/B", ab["base_mpi"] / ab["fast_mpi"],
                    ab["base"], ab["base_mpi"], ab["fast"], ab["fast_mpi"], "墙钟口径"))
    if c["l1"]["manual_mpi"]:
        L.append("- 人工基线：%.2f min/品（%s，%s 品 %.0f 分钟，%s）"
                 % (c["l1"]["manual_mpi"], c["l1"]["manual_baseline"].get("date", "?"),
                    c["l1"]["manual_baseline"].get("items"),
                    float(c["l1"]["manual_baseline"].get("minutes") or 0),
                    c["l1"]["manual_baseline"].get("note", "")))
    else:
        L.append("- 人工基线：**未测**（`metrics.py baseline guide` 有 30 分钟执行卡）"
                 " → 提效倍数（vs 人工）不可算，只能报「现在多快」")
    L.append("- 现状口径：%s" % (c["l1"]["auto_src"] or "无"))
    L.append("")

    pb = (c["l2"].get("per_batch") or {})
    if pb:
        L += ["### L2 返工明细（按批次）", "",
              "| 批次 | 批品数 | 返工品 | 返工分钟 | 原因 |", "|---|---|---|---|---|"]
        for b, d in sorted(pb.items()):
            L.append("| %s | %s | %d | %.1f | %s |"
                     % (b, d["items"] or "?", len(d["offers"]), d["minutes"],
                        "；".join("%s×%d" % (k, v) for k, v in d["reasons"].items())))
        L += ["", "> 返工数据来源：`erp_data/rework.csv`（可手工补录，或发布后 "
              "`metrics.py rework add --offer <货源ID> --minutes N --reason D6`）。", ""]

    L += ["### L3 单价表（改价必须更新 metrics.yaml 并注明来源级别）", "",
          "| 项目 | 单价 | 来源 |", "|---|---|---|"]
    for n, p, s in c["l3"]["prices"]:
        L.append("| %s | %s | %s |" % (n, p, s))
    L += ["", "> 成本账本记录 %d 条；无记录时 ¥/品 标 INSUFFICIENT_DATA —— "
          "MCP 调用未记账是历史缺口，**不可回填**（页面级消耗记录无法拆到单品）。"
          "参照锚点：一整批选品检索（~8 任务）≈ ¥0.56（VERIFIED，"
          "`erp_data/linkfox/README.md`），仅作量级参照，非本批实测。"
          % c["l3"]["records"], ""]
    return "\n".join(L)


# ── 子命令 ──────────────────────────────────────────────────────────────────
GUIDE = """# 人工基线执行卡（30 分钟，只需一次）

目的：拿到「不用这套 Skill，手工做同一件事要多久」的分母。没有它，4× 提效无法论证。

## 前置
- 挑 3 个 1688 家居货源（与自动化批次同类：围裙/收纳/清洁工具，单价 ¥3–15）
- 手机或秒表计时，全程别用本 Skill 的脚本（可以用 ERP 网页端，这才是「人工」的定义）

## 必记的 5 个时点（累加即总时长）
1. 选品定款（从看到货源到达成"就要这个"）：____ min ×3
2. 采集进公共采集箱：____ min ×3
3. 认领到店铺：____ min ×3
4. 二次编辑（标题/描述/主图/擦字/SKU/定价）：____ min ×3
5. 发布 + 回后台确认在售：____ min ×3

## 登记
python3 scripts/metrics.py baseline record --kind manual --items 3 --minutes <总分钟> \\
    --operator <你的名字> --note "3 品全流程手工，含选品；不含达人/广告"

## 口径纪律（写进 note，别省）
- 只算「到平台在售」，不算选品调研、不算货代沟通；
- 中途卡住的时间**要算**（那才是真实人工成本）；
- 3 品取总分钟 / 3 得 min/品，不要挑最快的那个报。

## 红线
- 不要用「行业宣传口径」当自己的基线：妙手「单店 20 款至少大半天」≈15–20 min/品、
  马帮「一人一天几十上百 SKU」都是**第三方宣传**，只能做参照（THIRD_PARTY_ONLY），
  不能写进你自己的提效等式。
"""


def cmd_baseline(a):
    cfg = load_cfg()
    p = cpath(cfg, "baseline")
    if a.action == "guide":
        print(GUIDE)
        return 0
    if a.action == "list":
        rows = read_csv(p)
        if not rows:
            print("[metrics] 无基线记录（%s）；先跑 baseline guide" % p)
            return 0
        print("%-12s %-8s %6s %8s %10s %s" % ("date", "kind", "items", "minutes", "min/品", "note"))
        for r in rows:
            print("%-12s %-8s %6s %8s %10s %s" % (r.get("date"), r.get("kind"), r.get("items"),
                                                  r.get("minutes"), r.get("minutes_per_item"),
                                                  (r.get("note") or "")[:40]))
        return 0
    # record
    if not a.items or not a.minutes:
        print("[metrics] record 需要 --items 与 --minutes", file=sys.stderr)
        return 2
    row = dict(date=a.date or time.strftime("%Y-%m-%d"), kind=a.kind, items=a.items,
               minutes=a.minutes, minutes_per_item=round(float(a.minutes) / float(a.items), 2),
               operator=a.operator or "", note=a.note or "")
    append_csv(p, BASELINE_HEADER, row)
    print("[metrics] 基线已登记 %s/%s %s 品 %.0f min → %.2f min/品"
          % (row["date"], row["kind"], row["items"], float(row["minutes"]),
             row["minutes_per_item"]))
    return 0


def _emit_timing_mark(**meta):
    """返工同时打一个 timing 点（有活动批次才打，避免凭空造 run 文件）。"""
    cur = os.path.join(ROOT, "erp_data", "_run", ".current_run")
    if not (os.environ.get("TT_RUN") or os.path.exists(cur)):
        return False
    try:
        import timing
        timing.mark("rework", **meta)
        return True
    except Exception:
        return False


def cmd_rework(a):
    cfg = load_cfg()
    p = cpath(cfg, "rework")
    if a.action == "list":
        rows = read_csv(p)
        if not rows:
            print("[metrics] 无返工记录（%s）" % p)
            return 0
        for r in rows:
            print("%-12s %-18s %-14s %5s min  %-6s %s"
                  % (r.get("date"), r.get("batch"), r.get("offer_id"), r.get("minutes"),
                     r.get("reason"), (r.get("note") or "")[:30]))
        return 0
    if not a.offer:
        print("[metrics] rework add 需要 --offer", file=sys.stderr)
        return 2
    row = dict(date=a.date or time.strftime("%Y-%m-%d"), batch=a.batch or "", offer_id=a.offer,
               minutes=a.minutes or 0, reason=a.reason or "未标注", note=a.note or "")
    append_csv(p, REWORK_HEADER, row)
    _emit_timing_mark(offer=row["offer_id"], minutes=row["minutes"], reason=row["reason"])
    print("[metrics] 返工已记录 %s %s %s min（%s）" % (row["date"], row["offer_id"],
                                                row["minutes"], row["reason"]))
    return 0


def cmd_cost(a):
    cfg = load_cfg()
    p = cpath(cfg, "cost_ledger")
    if a.action == "list":
        rows = read_jsonl(p)
        if not rows:
            print("[metrics] 无成本记录（%s）" % p)
            for n, pr, s in price_table(cfg):
                print("  %-46s %-18s %s" % (n, pr, s))
            return 0
        for r in rows:
            print("%-12s %-18s %-14s ¥%.4f" % (r.get("run"), r.get("offer_id") or "-",
                                               "-", cost_of_row(cfg, r)))
        return 0
    row = dict(ts=time.strftime("%Y-%m-%dT%H:%M:%S"), run=a.run or "", offer_id=a.offer or "",
               linkfox_search=a.linkfox_search, linkfox_image=a.linkfox_image,
               linkfox_oauth=a.linkfox_oauth, linkfox_sku=a.linkfox_sku,
               bailian=a.bailian, aidge_images=a.aidge_images, note=a.note or "")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print("[metrics] 成本已记账：%s %s → ¥%.4f" % (row["run"], row["offer_id"] or "-",
                                             cost_of_row(cfg, row)))
    return 0


def cmd_onsale(a):
    cfg = load_cfg()
    snap, meta = snapshot_on_sale(cfg)
    if not snap:
        print("[metrics] 无在售快照 %s → 在售率 INSUFFICIENT_DATA\n"
              "  生成：python3 scripts/verify_batch.py --all --json erp_data/onsale_snapshot.json"
              % cpath(cfg, "onsale_snapshot"))
        return 0
    vals = list(snap.values())
    succ = [v for v in vals if v.get("log_status") == "success"]
    decided = [v for v in succ if v.get("product_status")]
    on = sum(1 for v in decided if v.get("on_sale"))
    st = {}
    for v in vals:
        k = v.get("product_status") or ("LOG_FAIL" if v.get("log_status") != "success" else "UNKNOWN")
        st[k] = st.get(k, 0) + 1
    print("[metrics] 快照 %s｜%d 个货源（近 31 天日志）" % (meta.get("generated", "?"), len(vals)))
    print("   在售率（可判定口径）= %d/%d = %.1f%%   ← 与 report 的 L0 一致"
          % (on, len(decided), 100.0 * on / max(len(decided), 1)))
    print("   在售/全部货源      = %d/%d = %.1f%%   （含发布失败与查询未知，仅作对照）"
          % (on, len(vals), 100.0 * on / max(len(vals), 1)))
    for k, v in sorted(st.items(), key=lambda x: -x[1]):
        print("   %-20s %d" % (k, v))
    return 0


def cmd_gate(a):
    cfg = load_cfg()
    l0m, _ = l0(cfg)
    fp = next(m for m in l0m if m["name"] == "首次发布成功率")
    thr = cnum(cfg, "gate.publish_first_pass_rate", 0.95)
    if fp["value"] is None:
        print("[metrics][GATE-WARN] L0 无分母，跳过门禁")
        return 0
    ok = fp["value"] >= thr
    print("[metrics][%s] 首次发布成功率 %.1f%% %s 阈值 %.1f%%（n=%d）"
          % ("GATE-OK" if ok else "GATE-FAIL", 100 * fp["value"],
             "≥" if ok else "<", 100 * thr, fp["den"]))
    return 0 if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="效能指标（L0/L1/L2/L3）")
    sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("report", help="四层指标报告")
    r.add_argument("--json", action="store_true")
    r.add_argument("--out", default="")
    r.add_argument("--run", default="", help="指定批次作为「现状」口径")
    b = sub.add_parser("baseline", help="人工基线登记/查看/执行卡")
    b.add_argument("action", choices=["record", "list", "guide"])
    b.add_argument("--kind", default="manual", choices=["manual", "auto"])
    b.add_argument("--items", type=int, default=0)
    b.add_argument("--minutes", type=float, default=0)
    b.add_argument("--operator", default="")
    b.add_argument("--note", default="")
    b.add_argument("--date", default="")
    w = sub.add_parser("rework", help="返工登记")
    w.add_argument("action", choices=["add", "list"])
    w.add_argument("--offer", default="")
    w.add_argument("--minutes", type=float, default=0)
    w.add_argument("--reason", default="")
    w.add_argument("--batch", default="")
    w.add_argument("--note", default="")
    w.add_argument("--date", default="")
    c = sub.add_parser("cost", help="工具成本记账")
    c.add_argument("action", choices=["record", "list"])
    c.add_argument("--run", default="")
    c.add_argument("--offer", default="")
    c.add_argument("--linkfox-search", type=int, default=0)
    c.add_argument("--linkfox-image", type=int, default=0)
    c.add_argument("--linkfox-oauth", type=int, default=0)
    c.add_argument("--linkfox-sku", type=int, default=0)
    c.add_argument("--bailian", type=int, default=0)
    c.add_argument("--aidge-images", type=int, default=0)
    c.add_argument("--note", default="")
    sub.add_parser("onsale", help="在售快照摘要")
    sub.add_parser("gate", help="L0 门禁")
    a = ap.parse_args(argv)

    if a.cmd == "report":
        rep = build(load_cfg(), a.run)
        md = render_md(rep, load_cfg())
        if a.json:
            print(json.dumps(rep, ensure_ascii=False, indent=1))
        else:
            print(md)
        if a.out:
            os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
            open(a.out, "w", encoding="utf-8").write(md)
            if not a.json:
                print("\n[metrics] → %s" % a.out)
        return 0
    if a.cmd == "baseline":
        return cmd_baseline(a)
    if a.cmd == "rework":
        return cmd_rework(a)
    if a.cmd == "cost":
        return cmd_cost(a)
    if a.cmd == "onsale":
        return cmd_onsale(a)
    if a.cmd == "gate":
        return cmd_gate(a)
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
