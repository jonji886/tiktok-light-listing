#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""strategy_gate.py — §8.4「联盟重估」触发硬闸（2026-12-04 P0-1）

治的痛（2026-12-04 诊断 VERIFIED）：
  strategy §8.4 / selection.yaml channel_tradeoff.reevaluate_triggers 定义了三个
  「货架场被证伪」触发条件，但只是文档条款——11-12 首发至 12-04 已 22 天、
  入池率≈0（157/165 EXPOSURE_BELOW_MIN）、157 款在售 0 单，触发早已满足，
  12-03 却仍在继续铺 20 款新品。止损纪律没有机器执行点 = 没有纪律。

语义：
  任一触发满足 且 未完成重估决策 → 退出码 1，禁止开新铺货波次（batch_listing Phase 0）。
  重估完成的定义（两者都要）：
    1. config/selection.yaml channel_tradeoff.affiliate_enabled: true
    2. erp_data/strategy_decisions.jsonl 有决策留痕（--record-decision 写入）
  触发满足但已重估 → 退出码 0，打印聚焦纪律提醒（冻结广撒网，聚焦 3-5 主推款）。

三触发（阈值读 selection.yaml，不硬编码）：
  A 货架场连续 N 天零入池：首发至今 ≥ shelf_zero_index_days 天，且全店任何来源
    （backflow t2/t7 曝光、index_check exposure_7d、obs.jsonl exposure）的最大曝光
    仍 < index_exposure_min。无曝光数据 = UNKNOWN，不冒充满足。
  B T+20 零成交占比 ≥ t20_zero_orders_ratio：只统计 t20_orders 有值的行；
    全空 = UNKNOWN（t20 回流没做本身是另一个缺口，见 backflow due）。
  C 已铺满 target_skus_no_first_order 款且仍无首单：backflow 发布行数 ≥ 阈值
    且 t20_orders 合计 + obs orders 合计 == 0。

用法：
  python3 scripts/strategy_gate.py --site MY            # 检查（只读）
  python3 scripts/strategy_gate.py --site MY --json
  python3 scripts/strategy_gate.py --record-decision "开联盟公开计划20%佣金，冻结广撒网，聚焦防尘罩等3-5主推款"
退出码：0 放行（未触发 或 已重估）/ 1 触发且未重估（阻断）/ 2 数据不足无法判定
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from backflow import (load_config, read_rows, read_index, BACKFLOW,  # noqa: E402
                      today_iso, days_between)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ERP = os.path.join(ROOT, "erp_data")
DECISIONS = os.path.join(ERP, "strategy_decisions.jsonl")
OBS = os.path.join(ERP, "obs.jsonl")


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def load_triggers():
    """扁平正则读 selection.yaml 标量（与 select_gate.load_thresholds 同款口径）。"""
    import re
    txt = open(os.path.join(ROOT, "config", "selection.yaml"), encoding="utf-8").read()
    keys = {
        "shelf_zero_index_days": r"shelf_zero_index_days:\s*(\d+)",
        "t20_zero_orders_ratio": r"t20_zero_orders_ratio:\s*([\d.]+)",
        "target_skus_no_first_order": r"target_skus_no_first_order:\s*(\d+)",
    }
    out = {}
    for k, pat in keys.items():
        m = re.search(pat, txt)
        if not m:
            raise SystemExit("[strategy_gate] selection.yaml 缺 %s，无法判定" % k)
        out[k] = float(m.group(1))
    m = re.search(r"affiliate_enabled:\s*(true|false)", txt)
    out["affiliate_enabled"] = (m.group(1) == "true") if m else False
    return out


def read_obs(site):
    rows = []
    if not os.path.exists(OBS):
        return rows
    for line in open(OBS, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if site and str(r.get("region") or "").upper() != site.upper():
            continue
        rows.append(r)
    return rows


def evaluate(site, today=None):
    today = today or today_iso()
    cfg = load_config()
    tg = load_triggers()
    thr = float(cfg["index_exposure_min"])
    bf = [r for r in read_rows(BACKFLOW)
          if not site or str(r.get("region") or "").upper() == site.upper()]
    ix = [r for r in read_index()
          if not site or str(r.get("region") or "").upper() == site.upper()]
    obs = read_obs(site)

    pubs = [str(r.get("publish_date") or "").strip() for r in bf
            if str(r.get("publish_date") or "").strip()]
    first_pub = min(pubs) if pubs else ""
    age_days = days_between(first_pub, today) if first_pub else 0

    exposures = []
    for r in bf:
        for k in ("t2_exposure", "t7_exposure"):
            v = _num(r.get(k))
            if v is not None:
                exposures.append(v)
    for r in ix:
        v = _num(r.get("exposure_7d"))
        if v is not None:
            exposures.append(v)
    for r in obs:
        v = _num((r.get("metrics") or {}).get("exposure"))
        if v is not None:
            exposures.append(v)
    max_exp = max(exposures) if exposures else None

    # A：连续 N 天零入池
    if max_exp is None:
        a_status, a_detail = "UNKNOWN", "无任何曝光观测数据（先做罗盘回流/入池体检）"
    elif age_days >= tg["shelf_zero_index_days"] and max_exp < thr:
        a_status = "SATISFIED"
        a_detail = ("首发 %s 至今 %d 天 ≥ %d，全店最大曝光 %g < %g（%d 条观测）→ 货架场零入池"
                    % (first_pub, age_days, int(tg["shelf_zero_index_days"]),
                       max_exp, thr, len(exposures)))
    else:
        a_status = "NOT_MET"
        a_detail = ("天数 %d/%d，最大曝光 %g（线 %g）"
                    % (age_days, int(tg["shelf_zero_index_days"]),
                       max_exp if max_exp is not None else -1, thr))

    # B：T+20 零成交占比
    t20 = [_num(r.get("t20_orders")) for r in bf]
    t20 = [v for v in t20 if v is not None]
    if not t20:
        b_status, b_detail = "UNKNOWN", "t20_orders 全空（T+20 回流未执行，另案缺口）"
    else:
        ratio = sum(1 for v in t20 if v == 0) / len(t20)
        if ratio >= tg["t20_zero_orders_ratio"]:
            b_status = "SATISFIED"
            b_detail = "T+20 零成交占比 %.0f%% ≥ %.0f%%（n=%d）" % (
                ratio * 100, tg["t20_zero_orders_ratio"] * 100, len(t20))
        else:
            b_status = "NOT_MET"
            b_detail = "T+20 零成交占比 %.0f%%（n=%d）" % (ratio * 100, len(t20))

    # C：铺满 N 款无首单
    orders_t20 = sum(v for v in t20)
    orders_obs = sum(_num((r.get("metrics") or {}).get("orders")) or 0 for r in obs)
    total_orders = orders_t20 + orders_obs
    n_pub = len(pubs)
    if n_pub >= tg["target_skus_no_first_order"] and total_orders == 0:
        c_status = "SATISFIED"
        c_detail = "已发布 %d 款 ≥ %d，订单合计 0（t20=%g + obs=%g）" % (
            n_pub, int(tg["target_skus_no_first_order"]), orders_t20, orders_obs)
    elif n_pub < tg["target_skus_no_first_order"]:
        c_status = "NOT_MET"
        c_detail = "已发布 %d/%d 款，订单 %g" % (n_pub, int(tg["target_skus_no_first_order"]), total_orders)
    else:
        c_status = "NOT_MET"
        c_detail = "已发布 %d 款，订单合计 %g > 0（已破零）" % (n_pub, total_orders)

    triggers = {"A_shelf_zero_index": {"status": a_status, "detail": a_detail},
                "B_t20_zero_orders": {"status": b_status, "detail": b_detail},
                "C_target_no_first_order": {"status": c_status, "detail": c_detail}}
    any_sat = any(t["status"] == "SATISFIED" for t in triggers.values())
    all_unknown = all(t["status"] == "UNKNOWN" for t in triggers.values())

    decisions = []
    if os.path.exists(DECISIONS):
        for line in open(DECISIONS, encoding="utf-8"):
            line = line.strip()
            if line:
                try:
                    decisions.append(json.loads(line))
                except ValueError:
                    pass
    reevaluated = bool(decisions) and tg["affiliate_enabled"]

    if any_sat and not reevaluated:
        rc, verdict = 1, "BLOCKED"
    elif all_unknown and not pubs:
        rc, verdict = 2, "NO_DATA"
    else:
        rc, verdict = 0, ("PASS_REEVALUATED" if any_sat else "PASS_NOT_TRIGGERED")
    return {"site": site, "today": today, "verdict": verdict, "rc": rc,
            "triggers": triggers, "affiliate_enabled": tg["affiliate_enabled"],
            "decision_count": len(decisions),
            "last_decision": decisions[-1] if decisions else None}


def record_decision(text, site):
    ev = evaluate(site)
    rec = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "site": site,
           "decision": text, "trigger_snapshot": ev["triggers"],
           "affiliate_enabled": ev["affiliate_enabled"]}
    os.makedirs(ERP, exist_ok=True)
    with open(DECISIONS, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print("[strategy_gate] 决策已留痕 → %s" % DECISIONS)
    if not ev["affiliate_enabled"]:
        print("[strategy_gate] ⚠ selection.yaml affiliate_enabled 仍为 false："
              "重估完成需要「决策留痕 + 开关打开」两者齐备，闸门仍会阻断。")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", default="MY")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--today", default="", help="测试用：覆盖今天日期 YYYY-MM-DD")
    ap.add_argument("--record-decision", default="",
                    help="重估决策留痕（须用户明确决策后执行），写入 strategy_decisions.jsonl")
    a = ap.parse_args()
    if a.record_decision:
        return record_decision(a.record_decision, a.site.upper())
    ev = evaluate(a.site.upper(), today=a.today or None)
    if a.json:
        print(json.dumps(ev, ensure_ascii=False, indent=1))
    else:
        print("=== §8.4 联盟重估触发闸（%s，%s）===" % (ev["site"], ev["today"]))
        for k, t in ev["triggers"].items():
            mark = {"SATISFIED": "✗ 触发", "NOT_MET": "· 未达", "UNKNOWN": "? 缺数据"}[t["status"]]
            print("  %s %-26s %s" % (mark, k, t["detail"]))
        print("  affiliate_enabled=%s，决策留痕 %d 条" % (ev["affiliate_enabled"], ev["decision_count"]))
        if ev["verdict"] == "BLOCKED":
            print("\n✗ 货架场已被证伪（触发满足）且未完成重估 → 禁止开新铺货波次。")
            print("  出路（strategy §8.4）：开联盟公开计划 + 聚焦 3-5 主推款 + 补存量三件套/属性。")
            print("  用户明确决策后留痕：python3 scripts/strategy_gate.py --record-decision \"<决策>\"")
            print("  并确认 config/selection.yaml channel_tradeoff.affiliate_enabled: true")
        elif ev["verdict"] == "PASS_REEVALUATED":
            print("\n✓ 触发已满足但重估已完成（联盟已开+决策留痕）。")
            print("  聚焦纪律：冻结广撒网铺货，新品只为主推款方向服务；存量先补三件套/属性/提报。")
        elif ev["verdict"] == "NO_DATA":
            print("\n? 无发布/曝光数据，无法判定（先 backflow.py sync）")
        else:
            print("\n✓ 触发未满足，按现行策略继续（反向纪律：不跟风改策略）。")
    return ev["rc"]


if __name__ == "__main__":
    sys.exit(main())