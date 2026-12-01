#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""obs —— 观测账本（append-only JSONL）：把"事实"和"结论"分开。

为什么另起一层（2026-12-01 决策）：
`backflow.csv` 是**宽表视图**，一行一个商品、固定 t2/t7/t20 三列。它把三件
正交的事压在一起：① 观测事实（某窗口看到多少曝光）② 身份映射（商品ID↔货源↔ttl_id）
③ 判定结论（kill/培养/放大）。后果是：一个品只能有 3 个观测点；改了规则无法
重算历史；空单元格分不清"真实零曝光"和"这次没导到这品"。

所以拆成三层：
  obs.jsonl        观测层：一行一个 (商品 × 窗口) 事实，只追加，永不修改
  live 映射         身份层：num_iid ↔ offer_id ↔ ttl_id（由快照/本地列表推导，可重建）
  backflow.csv     判定层：由观测层重算的视图

一条观测长这样（schema=1）：
  {"schema":1,"obs_id":"9f2c1a03:1738635969620837463",
   "num_iid":"1738635969620837463","region":"MY",
   "window":{"start":"2026-11-25","end":"2026-12-01"},
   "metrics":{"exposure":2,"clicks":0,"add_cart":0},
   "file":{"name":"product_list_20261125.xlsx","sha256":"9f2c..."},
   "captured_at":"2026-12-01T15:19:00"}

纪律（与 backflow/backflow_import 同）：
  - metrics 里**只存观测到的键**：`0` 是真零（平台给了 0 次），缺键是没读到。
    绝不把"没读到"写成 0，也不把 0 丢掉。
  - 窗口是观测的一部分，不是元数据：脱离窗口的曝光数字无意义。
  - 一行 = 一个不可变事实；判定随时可从账本重算，账本永不回改。

CLI：
  python3 scripts/obs.py stats                 # 账本概况（按窗口/站点）
  python3 scripts/obs.py coverage --region MY  # 在售 vs 已观测
"""
import argparse
import datetime
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.realpath(os.path.dirname(HERE))
ERP_DIR = os.path.join(ROOT, "erp_data")
OBS_PATH = os.path.join(ERP_DIR, "obs.jsonl")
INBOX_DIR = os.path.join(ERP_DIR, "inbox")
ONSALE_SNAPSHOT = os.path.join(ERP_DIR, "onsale_snapshot.json")
BACKFLOW = os.path.join(ERP_DIR, "backflow.csv")

SCHEMA = 1
# 观测可能带的指标（顺序即报表顺序）；不含退款率/延迟发货率——罗盘商品表无此字段
METRIC_KEYS = ("exposure", "clicks", "add_cart", "orders", "gmv")

# 回流检查点（天）：发布日为锚
CHECKPOINTS = (2, 7, 20)

# 窗口宽度上限（含首尾）：超过上限的导出**不能当该时点观测**。
# 理由：一个 30 天窗口当然"包含" T+7 那一天，但它的曝光是 30 天累计值，
# 写进 t7_exposure 就是口径污染——这正是旧版最容易犯的错。
MAX_SPAN_DAYS = {2: 3, 7: 9, 20: 14}


def sha256_file(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def now_iso():
    return datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


# ────────────────────────── 读写 ──────────────────────────
def read_all(path=OBS_PATH):
    """读账本 → (records, bad_lines)。坏行不静默吞掉，计数后由调用方决定怎么报。"""
    if not os.path.exists(path):
        return [], 0
    out, bad = [], 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if isinstance(rec, dict) and rec.get("num_iid"):
                out.append(rec)
            else:
                bad += 1
    return out, bad


def preview_append(records, path=OBS_PATH):
    """dry-run 用：不写盘，只算 (将新增, 已存在)。"""
    existing, _ = read_all(path)
    seen = {r.get("obs_id") for r in existing}
    new = [r for r in records if r.get("obs_id") not in seen]
    return len(new), len(records) - len(new)


def append(records, path=OBS_PATH):
    """追加写入，按 obs_id 幂等去重。返回 (written, duplicated)。"""
    if not records:
        return 0, 0
    existing, _ = read_all(path)
    seen = {r.get("obs_id") for r in existing}
    fresh, dup = [], 0
    for r in records:
        oid = r.get("obs_id")
        if oid in seen:
            dup += 1
            continue
        seen.add(oid)
        fresh.append(r)
    if not fresh:
        return 0, dup
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for r in fresh:
            f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())
    return len(fresh), dup


# ────────────────────────── 造观测 ──────────────────────────
def make_obs_id(file_sha, num_iid, window):
    return "%s:%s:%s~%s" % ((file_sha or "")[:8], num_iid, window[0], window[1])


def build_records(rows, file_name, file_sha, window, region,
                  captured_at=None):
    """把 backflow_import 解析出的 records 转成观测行。

    rows: [{"num_iid":..., "exposure":..., "clicks":..., ...}]
    metrics 只收非 None 的键 —— None 表示"该字段缺失"，不是 0。
    """
    captured_at = captured_at or now_iso()
    out = []
    for r in rows:
        num = str(r.get("num_iid") or "").strip()
        if not num:
            continue
        metrics = {}
        for k in METRIC_KEYS:
            v = r.get(k)
            if v is not None:
                metrics[k] = v
        out.append({
            "schema": SCHEMA,
            "obs_id": make_obs_id(file_sha, num, window),
            "num_iid": num,
            "region": region,
            "window": {"start": window[0], "end": window[1]},
            "metrics": metrics,
            "file": {"name": file_name, "sha256": file_sha},
            "captured_at": captured_at,
        })
    return out


# ────────────────────────── 时点推导 ──────────────────────────
def _parse_date(s):
    if not s:
        return None
    s = str(s).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def stage_for(publish_date, window):
    """按「窗口是否覆盖检查点」推导时点 → ('t2'|'t7'|'t20'|'ad_hoc', 说明)。

    规则（确定性，可测）：
      1. 检查点 c ∈ {2,7,20}，到期日 due = publish + c；
      2. 窗口 [start, end] 必须包含 due，才算该时点的一次有效观测；
      3. 窗口宽度不得超过 MAX_SPAN_DAYS[c]——否则 30 天累计会被当成 T+7；
      4. 多命中时取 due 最靠近 window.end 的那个（越晚的检查点信息越多）；
      5. 无命中 → ad_hoc：**不进判定**，而不是硬塞进最近的一档。
    这条纪律的意义：窗口对不上时点就宁可不用，避免把"近 30 天累计"当成 T+7。
    """
    pub = _parse_date(publish_date)
    if pub is None:
        return "ad_hoc", "发布日缺失/不可解析"
    w_start = _parse_date(window[0]) if window else None
    w_end = _parse_date(window[1]) if window else None
    if not (w_start and w_end):
        return "ad_hoc", "窗口缺失"
    span = (w_end - w_start).days + 1
    # 有效观测跨度：商品发布前它不存在，所以真正的统计口径从发布日算起。
    # 例：11-29 发布、窗口 11-25~12-01（7 天）→ 该品实际只被统计了 3 天，可当 T+2；
    #     11-19 发布、窗口 11-02~12-01（30 天）→ 实际累计 13 天，不能当 T+7。
    eff_span = (w_end - max(w_start, pub)).days + 1
    hits = []
    for c in CHECKPOINTS:
        due = pub + datetime.timedelta(days=c)
        if not (w_start <= due <= w_end):
            continue
        limit = MAX_SPAN_DAYS.get(c)
        if limit and eff_span > limit:
            continue
        hits.append((abs((w_end - due).days), c, due))
    if not hits:
        return "ad_hoc", ("窗口 %s~%s（%d 天，本款有效 %d 天）不含检查点，"
                          "或跨度过宽不能当 t2/t7/t20" % (window[0], window[1], span, eff_span))
    hits.sort()
    _, c, due = hits[0]
    return "t%d" % c, "到期日 %s 在窗口内（本款有效 %d 天）" % (due.isoformat(), eff_span)


# ────────────────────────── 查询与覆盖 ──────────────────────────
def by_window(records, window, region=""):
    """取某窗口的观测 → {num_iid: metrics}。同窗口重复导入取最新 file（后写覆盖）。"""
    out = {}
    for r in records:
        w = r.get("window") or {}
        if w.get("start") != window[0] or w.get("end") != window[1]:
            continue
        if region and str(r.get("region") or "") != region:
            continue
        out[str(r["num_iid"])] = r.get("metrics") or {}
    return out


def windows(records):
    return sorted({(r["window"]["start"], r["window"]["end"])
                   for r in records if r.get("window")})


def load_onsale_snapshot(path=ONSALE_SNAPSHOT):
    """→ {offer_id: {"num_iid":..., "on_sale":bool, "product_status":...}}"""
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (ValueError, OSError):
        return {}
    out = {}
    for offer, rec in (data.get("results") or {}).items():
        if not isinstance(rec, dict):
            continue
        out[str(offer)] = {
            "num_iid": str(rec.get("tiktok_id") or ""),
            "on_sale": bool(rec.get("on_sale")),
            "product_status": rec.get("product_status") or "",
        }
    return out


def _load_list_csv(erp_dir):
    """货源ID → {ttl_id, region}：从 erp_data/**/tiktok_list*.csv（本地宽表）。"""
    import csv
    import glob
    out = {}
    for f in glob.glob(os.path.join(erp_dir, "**", "tiktok_list*.csv"), recursive=True):
        try:
            with open(f, encoding="utf-8-sig") as fh:
                for row in csv.DictReader(fh):
                    offer = str(row.get("货源ID") or "").strip()
                    ttl = str(row.get("ttl_id") or "").strip()
                    if offer and ttl:
                        out[offer] = {"ttl_id": ttl,
                                      "region": str(row.get("站点") or "").strip()}
        except OSError:
            continue
    return out


def load_identity(erp_dir=ERP_DIR, snapshot_path=ONSALE_SNAPSHOT,
                  backflow_path=BACKFLOW):
    """身份层：num_iid → {offer_id, ttl_id, region, publish_date, on_sale}。

    为什么需要它：`backflow.csv` 只有部分商品（实测 106 行 vs 在售 162），
    拿它当覆盖率分母会系统性低估分母、把覆盖率算高。真实分母必须来自
    **在售快照**（全量），区域/发布日再从本地宽表与 backflow 补。

    合并优先级：backflow（有发布日，最准）> tiktok_list 宽表（有站点）。
    """
    import csv
    by_offer = _load_list_csv(erp_dir)
    if os.path.exists(backflow_path):
        try:
            with open(backflow_path, encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    offer = str(row.get("offer_id") or "").strip()
                    if not offer:
                        continue
                    rec = by_offer.setdefault(offer, {})
                    if row.get("ttl_id"):
                        rec["ttl_id"] = str(row["ttl_id"]).strip()
                    if row.get("region"):
                        rec["region"] = str(row["region"]).strip()
                    if row.get("publish_date"):
                        rec["publish_date"] = str(row["publish_date"]).strip()
        except OSError:
            pass

    ident = {}
    for offer, snap in load_onsale_snapshot(snapshot_path).items():
        num = snap.get("num_iid") or ""
        if not num:
            continue
        base = by_offer.get(offer, {})
        ident[num] = {
            "num_iid": num, "offer_id": offer,
            "ttl_id": base.get("ttl_id", ""),
            "region": base.get("region", ""),
            "publish_date": base.get("publish_date", ""),
            "on_sale": snap.get("on_sale", False),
        }
    return ident


def expected_items(identity, region="", only_onsale=True):
    """在售基线 → [{num_iid, offer_id, ttl_id, region, publish_date}]。"""
    out = []
    for num, it in identity.items():
        if only_onsale and not it.get("on_sale"):
            continue
        if region and str(it.get("region") or "") != region:
            continue
        out.append({"num_iid": num, "offer_id": it.get("offer_id", ""),
                    "ttl_id": it.get("ttl_id", ""),
                    "region": it.get("region", ""),
                    "publish_date": it.get("publish_date", "")})
    return out


def coverage(records, window, identity, region=""):
    """覆盖率 → dict。分母是**在售快照**（全量），不是导出文件行数、也不是 backflow 行数。"""
    obs_map = by_window(records, window, region)
    items = expected_items(identity, region)
    observed, unobserved, no_id = [], [], []
    for it in items:
        if not it["ttl_id"] and not it["num_iid"]:
            no_id.append(it)
            continue
        if it["num_iid"] and it["num_iid"] in obs_map:
            observed.append(it)
        else:
            unobserved.append(it)
    return {"window": "%s~%s" % window, "region": region,
            "on_sale": len(items), "observed": len(observed),
            "unobserved": len(unobserved), "identity_missing": len(no_id),
            "unobserved_items": unobserved, "observed_map": obs_map}


# ────────────────────────── CLI ──────────────────────────
def cmd_stats(a):
    records, bad = read_all(a.obs)
    print("[obs] 账本 %s" % a.obs)
    if not records:
        print("[obs] 空（尚无观测）")
        return 0
    print("[obs] 观测行 %d | 坏行 %d | 商品 %d | 窗口 %d"
          % (len(records), bad, len({r["num_iid"] for r in records}),
             len(windows(records))))
    for w in windows(records):
        regs = sorted({str(r.get("region") or "") for r in records
                       if (r.get("window") or {}).get("start") == w[0]
                       and (r.get("window") or {}).get("end") == w[1]})
        n = len(by_window(records, w))
        files = sorted({(r.get("file") or {}).get("name") or "?"
                        for r in records if (r.get("window") or {}).get("start") == w[0]})
        print("  %s~%s  商品 %3d  站点 %s  文件 %s"
              % (w[0], w[1], n, ",".join(regs) or "-", ", ".join(files)))
    return 0


def cmd_coverage(a):
    records, _ = read_all(a.obs)
    if not records:
        print("[obs] 账本为空，先导入一份罗盘导出")
        return 2
    ws = windows(records)
    window = (a.start, a.end) if a.start and a.end else ws[-1]
    cov = coverage(records, window, load_identity(), a.region)
    print("[obs] 窗口 %s 站点 %s" % (cov["window"], a.region or "全部"))
    print("[obs] 在售基线 %d | 有观测 %d | 无观测 %d | 覆盖 %.1f%%"
          % (cov["on_sale"], cov["observed"], cov["unobserved"],
             100.0 * cov["observed"] / cov["on_sale"] if cov["on_sale"] else 0.0))
    if cov["identity_missing"]:
        print("[obs] 注：%d 项在售商品缺 ttl/num 映射（不进分母）" % cov["identity_missing"])
    print("[obs] 注：罗盘商品表是稀疏表（只列有曝光的商品，2026-12-01 实测两版互证）——"
          "无观测 ≈ 窗口内零曝光，但属 INFERRED 口径，写盘需显式 --sparse-zero")
    if a.verbose:
        for it in cov["unobserved_items"][:40]:
            print("   无观测 ttl=%s offer=%s num=%s"
                  % (it["ttl_id"], it["offer_id"], it["num_iid"] or "?"))
    return 0


def main():
    ap = argparse.ArgumentParser(description="观测账本（obs.jsonl）")
    sub = ap.add_subparsers(dest="cmd")
    sub.required = False

    s = sub.add_parser("stats", help="账本概况")
    s.add_argument("--obs", default=OBS_PATH)

    c = sub.add_parser("coverage", help="在售 vs 已观测")
    c.add_argument("--obs", default=OBS_PATH)
    c.add_argument("--region", default="")
    c.add_argument("--start", default="")
    c.add_argument("--end", default="")
    c.add_argument("-v", "--verbose", action="store_true")

    args = ap.parse_args()
    if args.cmd == "stats":
        return cmd_stats(args)
    if args.cmd == "coverage":
        return cmd_coverage(args)
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
