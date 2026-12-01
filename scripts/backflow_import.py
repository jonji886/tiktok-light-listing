#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""罗盘导出文件 → 本地回流（backflow.csv）批量回填（P0-1 数据回流闭环）。

背景：TikTok 商家后台「罗盘 → 商品数据分析 → 详细信息」可导出商品级宽表
（xlsx，实测 2026-11-25）。本脚本只读取**已落盘的导出文件**，不联网、不碰
cookie/签名，把商品级曝光/点击/加购/成交按时点回填进 `erp_data/backflow.csv`。

关联链（实测验证，2026-11-25 MY 店）：
    罗盘「商品 ID」(numIid)
      → 发布后商品列表快照 data.list：numIid → outerId(1688 货源ID)
      → 本地 tiktok_list*.csv：货源ID → ttl_id
      → backflow.csv：ttl_id 主键

时点口径（2026-12-01 改为自动推导）：
    窗口 [start,end] 必须**包含**检查点 due=publish+N（N∈{2,7,20}）才算该时点观测；
    多命中取 due 最靠近窗口终点的那个；不命中 → ad_hoc，**观测照样入账但不进判定**。
    这样"近 30 天累计"不会被误当成 T+7。

三层结构（2026-12-01）：
    观测层  erp_data/obs.jsonl   一行一个 (商品×窗口) 事实，只追加
    视图层  erp_data/backflow.csv 由观测层回填的判定宽表
    本脚本 负责 xlsx 解析 → 观测落账 → 视图回填 → 覆盖率自检

纪律（沿用 backflow）：
  - 只读本地文件；读不到的指标标缺失，绝不填 0 冒充「零曝光/零成交」。
  - 默认 dry-run；--apply 才写盘。已有非空值默认保护不覆盖，--overwrite 才覆盖。
  - `-` / `--` / 空 = 缺失；`0` / `RM0.00` = 真实零值，二者必须区分。
  - 无窗口的文件**拒收**：没有窗口的曝光数字无法归因。

用法：
    python3 scripts/backflow_import.py --file ~/Downloads/product_list.xlsx --region MY
    python3 scripts/backflow_import.py --inbox --region MY --apply      # 批量吃 inbox
    python3 scripts/backflow_import.py --file x.xlsx --sparse-zero --apply
        # 稀疏表判零：未出现在导出里的在售品曝光记 0（INFERRED，默认关）
"""

import argparse
import csv
import glob
import json
import os
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.realpath(os.path.dirname(HERE))
sys.path.insert(0, HERE)

import backflow  # noqa: E402  复用 HEADER / read_rows / write_rows
import obs       # noqa: E402  观测账本（2026-12-01 三层拆分）

ERP_DIR = os.path.join(ROOT, "erp_data")

# 罗盘列名 → 记录键（取「全部」渠道段；同名指标在各渠道段重复出现）
COLUMN_ALIASES = {
    "num_iid": ["商品 ID", "商品ID", "numIid", "item_id"],
    "title": ["商品名", "商品名称", "标题", "itemAlias"],
    "exposure": ["商品曝光次数", "曝光次数", "曝光"],
    "clicks": ["商品点击量", "点击量", "点击"],
    "add_cart": ["加购次数", "加购数"],
    "orders": ["订单数", "SKU 订单数"],
    "gmv": ["GMV", "成交额"],
}

# 时点 → {记录键: backflow.csv 字段}
STAGE_FIELDS = {
    "t2": {"exposure": "t2_exposure"},
    "t7": {"exposure": "t7_exposure", "clicks": "t7_clicks", "add_cart": "t7_add_cart"},
    "t20": {"orders": "t20_orders", "gmv": "t20_gmv"},
}

# 计数字段（回填成整数）；其余按金额/原值
COUNT_KEYS = {"exposure", "clicks", "add_cart", "orders"}

MISSING_TOKENS = {"", "-", "--", "—", "n/a", "na", "null", "none", "/"}


# ────────────────────────── 数值清洗 ──────────────────────────
def parse_number(raw):
    """`-`/`--`/空 → None（缺失）；`0`/`RM0.00` → 0（真实零值）。"""
    if raw is None:
        return None
    s = str(raw).strip()
    if s.lower() in MISSING_TOKENS:
        return None
    for token in ("RM", "MYR", "rm", "￥", "¥", ",", "%", " "):
        s = s.replace(token, "")
    if s.lower() in MISSING_TOKENS:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def fmt_value(key, val):
    if val is None:
        return ""
    if key in COUNT_KEYS:
        return str(int(round(val)))
    return ("%.2f" % val)


# ────────────────────────── 文件解析 ──────────────────────────
def _detect_columns(header_row, group_row):
    """返回 {记录键: 列索引}。优先取「全部」渠道段内的列，找不到退回首次出现。"""
    group = group_row or []
    all_cols = {i for i, g in enumerate(group) if str(g or "").strip() == "全部"}
    cols = {}
    for rec_key, aliases in COLUMN_ALIASES.items():
        picked = None
        if all_cols:
            for i, name in enumerate(header_row):
                if i in all_cols and str(name or "").strip() in aliases:
                    picked = i
                    break
        if picked is None:
            for i, name in enumerate(header_row):
                if str(name or "").strip() in aliases:
                    picked = i
                    break
        if picked is not None:
            cols[rec_key] = picked
    return cols


def _rows_to_records(rows):
    """把二维行数组转成记录列表；自动定位表头行（含「商品 ID」）。"""
    header_idx = None
    for i, row in enumerate(rows):
        joined = {str(c or "").strip() for c in row}
        if {"商品 ID", "商品ID", "numIid"} & joined:
            header_idx = i
            break
    if header_idx is None:
        raise ValueError("未找到含「商品 ID」的表头行，确认是罗盘商品明细导出（不是渠道汇总表）")

    header = rows[header_idx]
    group_row = rows[header_idx - 1] if header_idx > 0 else []
    cols = _detect_columns(header, group_row)
    if "num_iid" not in cols:
        raise ValueError("表头里没有「商品 ID」列")

    records = []
    for row in rows[header_idx + 1:]:
        if not row or len(row) <= cols["num_iid"]:
            continue
        num = str(row[cols["num_iid"]] or "").strip()
        if not num:
            continue
        rec = {"num_iid": num, "title": ""}
        for key, ci in cols.items():
            if key == "num_iid":
                continue
            raw = row[ci] if ci < len(row) else None
            if key == "title":
                rec[key] = str(raw or "").strip()
            else:
                rec[key] = parse_number(raw)
        records.append(rec)
    return records


def read_compass_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = [list(r) for r in csv.reader(f)]
    return _rows_to_records(rows)


def read_compass_xlsx(path):
    """零依赖读取（2026-12-01 改）：原来只走 openpyxl，而本机环境没装，
    xlsx 这条路实际上是断的。现走 xlsx_lite（zipfile+XML），保留 openpyxl
    作为兜底（若将来装了且 xlsx_lite 解析失败）。"""
    try:
        import xlsx_lite
        rows = xlsx_lite.read_rows(path)
        if not rows:
            raise ValueError("空工作簿")
        return _rows_to_records(rows)
    except Exception as exc:  # noqa: BLE001 —— 兜底到 openpyxl，两者都失败才算真失败
        try:
            import openpyxl
        except ImportError:
            raise SystemExit("[import] 读取 .xlsx 失败：%s（且未安装 openpyxl）" % exc)
        wb = openpyxl.load_workbook(path, data_only=True)
        ws = wb.worksheets[0]
        rows2 = [[("" if c is None else c) for c in row]
                 for row in ws.iter_rows(values_only=True)]
        return _rows_to_records(rows2)


def read_compass_file(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".csv":
        return read_compass_csv(path)
    return read_compass_xlsx(path)


# ────────────────────────── ID 映射 ──────────────────────────
def _iter_local_list_csv(erp_dir):
    for f in glob.glob(os.path.join(erp_dir, "**", "tiktok_list*.csv"), recursive=True):
        if not os.path.exists(f):
            continue
        with open(f, encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                yield row


def build_id_map(erp_dir=ERP_DIR):
    """返回 (num_to_ttl, num_to_offer, offer_to_ttl)。"""
    offer_to_ttl = {}
    for row in _iter_local_list_csv(erp_dir):
        offer = str(row.get("货源ID") or "").strip()
        ttl = str(row.get("ttl_id") or "").strip()
        if offer and ttl:
            offer_to_ttl[offer] = ttl

    num_to_offer = {}
    for f in glob.glob(os.path.join(erp_dir, "**", "*.json"), recursive=True):
        try:
            with open(f, encoding="utf-8") as fh:
                data = json.load(fh)
        except (ValueError, OSError):
            continue
        items = []
        if isinstance(data, dict):
            inner = data.get("data")
            if isinstance(inner, dict) and isinstance(inner.get("list"), list):
                items = inner["list"]
            elif isinstance(data.get("list"), list):
                items = data["list"]
        elif isinstance(data, list):
            items = data
        for r in items:
            if not isinstance(r, dict):
                continue
            # 快照常混着 shopee 草稿/采集记录（platform=shopees，8 位 numIid，
            # 其它商户）；只采纳本店 tiktok 平台商品，numIid 为 19 位商品 ID。
            if str(r.get("platform") or "").lower() != "tiktok":
                continue
            num = str(r.get("numIid") or "").strip()
            offer = str(r.get("outerId") or "").strip()
            if num and offer and len(num) >= 15:
                num_to_offer[num] = offer

    num_to_ttl = {
        num: offer_to_ttl[offer]
        for num, offer in num_to_offer.items()
        if offer in offer_to_ttl
    }
    return num_to_ttl, num_to_offer, offer_to_ttl


# ────────────────────────── 回填应用 ──────────────────────────
def apply_import(backflow_rows, records, num_to_ttl, stage,
                 overwrite=False, region=""):
    field_map = STAGE_FIELDS[stage]
    by_ttl = {str(r.get("ttl_id") or ""): r for r in backflow_rows}

    updated, skipped, unmatched = [], [], []
    for rec in records:
        num = rec["num_iid"]
        ttl = num_to_ttl.get(num)
        if not ttl:
            unmatched.append({**rec, "reason": "快照/本地列表未找到该商品 ID"})
            continue
        row = by_ttl.get(ttl)
        if row is None:
            unmatched.append({**rec, "reason": "backflow.csv 无此 ttl_id（先 sync）"})
            continue
        if region and str(row.get("region") or "").strip() != region:
            unmatched.append({**rec, "reason": "站点 %s 不匹配 %s" % (row.get("region"), region)})
            continue

        changes, blocked = {}, []
        for rec_key, bf_field in field_map.items():
            val = rec.get(rec_key)
            if val is None:
                continue  # 缺失不写，不填 0
            existing = str(row.get(bf_field) or "").strip()
            if existing and not overwrite:
                blocked.append(bf_field)
                continue
            changes[bf_field] = fmt_value(rec_key, val)

        if blocked and not changes:
            skipped.append({"ttl_id": ttl, "title": rec["title"], "blocked": blocked})
            continue
        if changes:
            row.update(changes)
            row["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            row["note"] = (str(row.get("note") or "") +
                            " | import:compass-%s %s" % (stage, time.strftime("%Y%m%d"))).strip(" |")
            updated.append({"ttl_id": ttl, "title": rec["title"], "changes": changes})
        else:
            skipped.append({"ttl_id": ttl, "title": rec["title"], "blocked": blocked})

    return {"updated": updated, "skipped": skipped, "unmatched": unmatched}


# ────────────────────────── 观测层接入（2026-12-01）──────────────────────────
def read_window(path):
    """从导出文件表头读「数据分析日期」→ (start, end)；读不到 (None, None)。

    窗口是观测的一部分：脱离窗口的曝光数字无意义，所以窗口读不到的文件
    **不进观测层**（宁可不记，也不记一条没法归因的观测）。
    """
    ext = os.path.splitext(path)[1].lower()
    try:
        import xlsx_lite
    except ImportError:  # pragma: no cover - xlsx_lite 与脚本同目录
        return None, None
    try:
        if ext == ".csv":
            with open(path, encoding="utf-8-sig", newline="") as f:
                return xlsx_lite.parse_window([list(r) for r in csv.reader(f)])
        return xlsx_lite.parse_window(xlsx_lite.read_rows(path))
    except (ValueError, KeyError, OSError, zipfile.BadZipFile):
        return None, None


def resolve_stages(records, num_to_ttl, pub_by_ttl, window, fixed_stage=""):
    """每条记录该落哪个时点 → (groups{stage:[rec]}, adhoc[(rec, 原因)])。

    fixed_stage 非空时不做推导（兼容旧的 --stage t7 手工口径）。
    """
    groups, adhoc = {}, []
    for rec in records:
        if fixed_stage:
            groups.setdefault(fixed_stage, []).append(rec)
            continue
        ttl = num_to_ttl.get(rec["num_iid"])
        pub = pub_by_ttl.get(ttl or "", "")
        st, why = obs.stage_for(pub, window)
        if st == "ad_hoc":
            adhoc.append((rec, "%s（ttl=%s 发布日=%s）" % (why, ttl or "?", pub or "?")))
            continue
        groups.setdefault(st, []).append(rec)
    return groups, adhoc


def apply_sparse_zero(backflow_rows, expected, observed_nums, window, overwrite=False):
    """罗盘是稀疏表：未出现在导出里的在售品 → 窗口内曝光为 0（INFERRED 口径）。

    只写 `*_exposure = 0` 一个字段，不代办点击/加购/订单——那三项是
    "曝光为 0 的必然结果"，写进去只会制造虚假精度。note 里留痕口径来源。
    """
    by_ttl = {str(r.get("ttl_id") or ""): r for r in backflow_rows}
    touched, skipped = [], []
    for it in expected:
        num = it.get("num_iid") or ""
        if num and num in observed_nums:
            continue
        row = by_ttl.get(it["ttl_id"])
        if row is None:
            continue
        st, why = obs.stage_for(row.get("publish_date"), window)
        if st == "ad_hoc":
            continue
        field = "t2_exposure" if st == "t2" else "t7_exposure"
        existing = str(row.get(field) or "").strip()
        if existing and not overwrite:
            skipped.append({"ttl_id": it["ttl_id"], "blocked": field})
            continue
        row[field] = "0"
        row["note"] = (str(row.get("note") or "") +
                       " | sparse-zero:%s~%s(INFERRED)" % window).strip(" |")
        row["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        touched.append({"ttl_id": it["ttl_id"], "field": field, "stage": st,
                        "why": why, "title": row.get("title") or ""})
    return {"touched": touched, "skipped": skipped}


def ingest_one(path, args, obs_records_all=None):
    """单文件全流程：解析 → 窗口 → 观测落账 → 视图回填 → 覆盖率。返回 dict。"""
    name = os.path.basename(path)
    records = read_compass_file(path)
    w_start, w_end = (args.start or None, args.end or None)
    if not (w_start and w_end):
        w_start, w_end = read_window(path)
    if not (w_start and w_end):
        return {"file": name, "error": "读不到「数据分析日期」窗口，拒收（观测必须带窗口）"}
    window = (w_start, w_end)

    num_to_ttl, num_to_offer, offer_to_ttl = build_id_map()
    backflow_rows = backflow.read_rows(backflow.BACKFLOW)
    pub_by_ttl = {str(r.get("ttl_id") or ""): str(r.get("publish_date") or "")
                  for r in backflow_rows}

    digest = obs.sha256_file(path)
    out = {"file": name, "window": window, "records": len(records), "sha256": digest,
           "map": {"num→offer": len(num_to_offer), "offer→ttl": len(offer_to_ttl),
                   "闭环": len(num_to_ttl)},
           "obs_written": 0, "obs_dup": 0, "ad_hoc": [], "updated": [],
           "skipped": [], "unmatched": [], "sparse": {"touched": [], "skipped": []},
           "coverage": {}}

    # ① 观测层：无论时点能不能对上，观测事实都先记下来（窗口+指标都在账本里）
    merged_obs = obs.read_all(args.obs_path)[0]
    if not args.no_obs:
        obs_records = obs.build_records(records, name, digest, window, args.region)
        if args.apply:
            written, dup = obs.append(obs_records, args.obs_path)
            merged_obs = obs.read_all(args.obs_path)[0]
        else:
            written, dup = obs.preview_append(obs_records, args.obs_path)
            seen = {r.get("obs_id") for r in merged_obs}
            merged_obs = merged_obs + [r for r in obs_records
                                       if r.get("obs_id") not in seen]
        out["obs_written"], out["obs_dup"] = written, dup

    # ② 视图层：只有对得上检查点的观测才写 backflow.csv
    groups, adhoc = resolve_stages(records, num_to_ttl, pub_by_ttl, window,
                                   args.stage if args.stage != "auto" else "")
    out["ad_hoc"] = [{"num_iid": r["num_iid"], "why": w} for r, w in adhoc]
    for st, recs in sorted(groups.items()):
        res = apply_import(backflow_rows, recs, num_to_ttl, st,
                           overwrite=args.overwrite, region=args.region)
        out["updated"] += res["updated"]
        out["skipped"] += res["skipped"]
        out["unmatched"] += res["unmatched"]

    # ③ 稀疏零：显式开关，默认只报不写
    identity = obs.load_identity()
    if args.sparse_zero:
        observed_nums = set(obs.by_window(merged_obs, window, args.region))
        expected = obs.expected_items(identity, args.region)
        out["sparse"] = apply_sparse_zero(backflow_rows, expected, observed_nums,
                                          window, overwrite=args.overwrite)

    # ④ 覆盖率：分母是在售快照（全量），不是文件行数、也不是 backflow 行数
    cov = obs.coverage(merged_obs, window, identity, args.region)
    out["coverage"] = {k: cov[k] for k in ("on_sale", "observed", "unobserved")}

    if args.apply:
        backflow.write_rows(backflow_rows, backflow.BACKFLOW)
        out["written_to"] = backflow.BACKFLOW
    return out


def _print_report(out, apply):
    if out.get("error"):
        print("[import] %s → 拒收：%s" % (out["file"], out["error"]))
        return
    print("\n[import] %s | 窗口 %s~%s | 记录 %d | sha256 %s"
          % (out["file"], out["window"][0], out["window"][1],
             out["records"], out["sha256"][:12]))
    print("[import] 映射：商品ID→货源 %d；货源→ttl %d；闭环 %d"
          % (out["map"]["num→offer"], out["map"]["offer→ttl"], out["map"]["闭环"]))
    print("[obs] 新增观测 %d 条｜已存在跳过 %d 条"
          % (out["obs_written"], out["obs_dup"]))
    print("[view] 待写视图 %d 条｜原值保护 %d 条｜未匹配 %d 条｜窗口对不上 %d 条"
          % (len(out["updated"]), len(out["skipped"]),
             len(out["unmatched"]), len(out["ad_hoc"])))
    for u in out["updated"]:
        print("  + %-19s %s %s" % (u["ttl_id"], u["changes"], (u["title"] or "")[:22]))
    if out["ad_hoc"]:
        print("  （窗口对不上的不进判定，观测已入账，可换窗口重算）")
        for a in out["ad_hoc"][:5]:
            print("    ~ %s %s" % (a["num_iid"], a["why"]))
    if out["sparse"]["touched"]:
        print("[sparse] 判零 %d 条（未出现在导出 → 曝光 0，INFERRED）"
              % len(out["sparse"]["touched"]))
    cov = out.get("coverage") or {}
    if cov.get("on_sale"):
        print("[覆盖] 在售 %d｜有观测 %d｜无观测 %d｜%.1f%%"
              % (cov["on_sale"], cov["observed"], cov["unobserved"],
                 100.0 * cov["observed"] / cov["on_sale"]))
    if not apply:
        print("[import] dry-run：未写盘（加 --apply 落盘）")


# ────────────────────────── CLI ──────────────────────────
def main():
    ap = argparse.ArgumentParser(description="罗盘导出 → 观测账本 + backflow 视图")
    ap.add_argument("--file", action="append", default=[],
                    help="罗盘商品明细导出 .xlsx/.csv（可多次给）")
    ap.add_argument("--inbox", nargs="?", const=obs.INBOX_DIR, default="",
                    help="批量处理目录（裸 --inbox 用 %s）" % obs.INBOX_DIR)
    ap.add_argument("--stage", default="auto", choices=["auto", "t2", "t7", "t20"],
                    help="auto=按窗口∩检查点自动推导（推荐）；其余为手工强制时点")
    ap.add_argument("--region", default="", help="只回填该站点（如 MY）")
    ap.add_argument("--start", default="", help="覆盖窗口起点 YYYY-MM-DD（默认读文件表头）")
    ap.add_argument("--end", default="", help="覆盖窗口终点 YYYY-MM-DD")
    ap.add_argument("--apply", action="store_true", help="写盘（默认 dry-run）")
    ap.add_argument("--overwrite", action="store_true", help="覆盖已有非空回填值")
    ap.add_argument("--no-obs", action="store_true", help="只写视图，不落观测账本")
    ap.add_argument("--obs-path", default=obs.OBS_PATH, help="观测账本路径")
    ap.add_argument("--sparse-zero", action="store_true",
                    help="未出现在导出里的在售品判曝光 0（INFERRED 口径，默认关）")
    args = ap.parse_args()

    files = list(args.file or [])
    if args.inbox or not files:
        inbox = args.inbox or obs.INBOX_DIR
        if os.path.isdir(inbox):
            files += sorted(os.path.join(inbox, f) for f in os.listdir(inbox)
                            if f.lower().endswith((".xlsx", ".csv")))
    if not files:
        print("[import] 没有可处理的文件：--file 或把导出丢进 %s" % obs.INBOX_DIR)
        return 2

    for f in files:
        if not os.path.exists(f):
            print("[import] 跳过（不存在）：%s" % f)
            continue
        out = ingest_one(f, args)
        _print_report(out, args.apply)

    if args.apply:
        print("\n[import] 视图已写回 %s" % backflow.BACKFLOW)
        print("[import] 下一步：python3 scripts/backflow.py judge")
    return 0


if __name__ == "__main__":
    sys.exit(main())
