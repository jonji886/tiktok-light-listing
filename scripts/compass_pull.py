#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""compass_pull —— 罗盘数据自动回流（B 路径：真浏览器导出，不逆签名）。

为什么是"浏览器 + 落盘"而不是抓接口（2026-12-01 实测结论）：
罗盘接口要 msToken / X-Bogus 签名，逆向路子又脆又容易被风控。但**用真浏览器
点「导出数据」，签名由页面自己算**，根本不用碰。代价是要维护 DOM 选择器，
所以把"点按钮"留给 Agent（mcp__browser__*），把"落盘之后的一切"交给本脚本。

实测链路（2026-12-01，MY 店）：
  goto /compass/product-analysis?shop_region=MY&timeRange=<起>|<止>
    → DOM 出现「导出数据」按钮（=表格渲染完成）
    → 点它：**同步下载**到 ~/Downloads/product_list_<窗口起始日>.xlsx
    → 无异步报告中心、无二次确认

已确认的坑（都写进校验了）：
  ① URL 的 timeRange 与页面控件实际值可能差一天（实测 URL 写 12-02、控件是 12-01）
     → **只信文件表头「数据分析日期」**，URL 只当请求意图；
  ② 文件名用**窗口起始日**，同起始日不同结束日会撞名，重复下载变 (1)
     → 去重靠 sha256，不靠文件名；
  ③ 页面控件仍是上一个窗口时直接点导出，会导出错的区间
     → collect 校验文件窗口 vs pending 窗口，不一致必须显式 --accept-mismatch。

子命令：
  plan     算出窗口 + 打印要访问的 URL + 写 pending 标记（不联网）
  collect  找最新导出 → 校验窗口 → 移到 inbox → 落观测/视图（默认 dry-run）

用法：
  python3 scripts/compass_pull.py plan --region MY --shortcut last7days
  python3 scripts/compass_pull.py collect --region MY --apply
  python3 scripts/compass_pull.py collect --region MY --file ~/Downloads/xxx.xlsx --apply
"""
import argparse
import datetime
import json
import os
import shutil
import sys
from urllib.parse import urlencode

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.realpath(os.path.dirname(HERE))
sys.path.insert(0, HERE)

import backflow_import as bi  # noqa: E402
import obs                     # noqa: E402

BASE_URL = "https://seller.tiktokshopglobalselling.com/compass/product-analysis"
PENDING_PATH = os.path.join(ROOT, "erp_data", "_run", "compass_pending.json")
DEFAULT_DOWNLOADS = os.path.join(os.path.expanduser("~"), "Downloads")
FILE_PREFIX = "product_list"

# 预设 → (回溯天数, 页面 shortcut 键)；值取自页面实测：今天/最近7天/最近30天
SHORTCUTS = {
    "today": (0, "today"),
    "last7days": (6, "last7days"),
    "last30days": (29, "last30days"),
}


def build_url(region, start, end, shortcut=""):
    q = {"shop_region": region, "timeRange": "%s|%s" % (start, end)}
    if shortcut:
        q["shortcut"] = shortcut
    return BASE_URL + "?" + urlencode(q)


def _today():
    return datetime.date.today()


def resolve_window(shortcut, start, end, anchor=""):
    """→ (start, end, shortcut_key)。显式起止优先于预设。"""
    if start and end:
        return start, end, ""
    if shortcut not in SHORTCUTS:
        raise SystemExit("[pull] --shortcut 只支持 %s" % "/".join(SHORTCUTS))
    back, key = SHORTCUTS[shortcut]
    base = datetime.date.fromisoformat(anchor) if anchor else _today()
    return (base - datetime.timedelta(days=back)).isoformat(), base.isoformat(), key


# ────────────────────────── plan ──────────────────────────
def cmd_plan(a):
    start, end, key = resolve_window(a.shortcut, a.start, a.end, a.anchor)
    url = build_url(a.region, start, end, key)
    pending = {"region": a.region, "start": start, "end": end, "shortcut": key,
               "url": url, "downloads": a.downloads,
               "created_at": obs.now_iso()}
    if a.write:
        os.makedirs(os.path.dirname(PENDING_PATH), exist_ok=True)
        with open(PENDING_PATH, "w", encoding="utf-8") as f:
            json.dump(pending, f, ensure_ascii=False, indent=1)
    print(json.dumps(pending, ensure_ascii=False, indent=1))
    print("\n[pull] 下一步（Agent 执行）：")
    print("  1) 用已登录的浏览器 goto 上面这个 url")
    print("  2) 等 DOM 出现「导出数据」按钮 → 点它（同步下载到 %s）" % a.downloads)
    print("  3) 跑：python3 scripts/compass_pull.py collect --region %s --apply" % a.region)
    if not a.write:
        print("\n[pull] 未写 pending（加 --write 才写 %s）" % PENDING_PATH)
    return 0


# ────────────────────────── collect ──────────────────────────
def load_pending():
    if not os.path.exists(PENDING_PATH):
        return {}
    try:
        with open(PENDING_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (ValueError, OSError):
        return {}


def find_export(downloads, since_ts=None, explicit=""):
    """找最新的罗盘商品明细导出 → (path, candidates_ignored)。"""
    if explicit:
        return (explicit if os.path.exists(explicit) else None), []
    if not os.path.isdir(downloads):
        return None, []
    cands = []
    for name in os.listdir(downloads):
        low = name.lower()
        if not (low.startswith(FILE_PREFIX) and low.endswith((".xlsx", ".csv"))):
            continue
        path = os.path.join(downloads, name)
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        if since_ts is not None and mtime < since_ts:
            continue
        cands.append((mtime, path))
    if not cands:
        return None, []
    cands.sort(reverse=True)
    return cands[0][1], [p for _, p in cands[1:]]


def _pending_ts(pending):
    try:
        dt = datetime.datetime.strptime(pending.get("created_at", ""), "%Y-%m-%dT%H:%M:%S")
    except (ValueError, TypeError):
        return None
    # 容许 5 分钟时钟/操作偏差
    return dt.timestamp() - 300


def window_mismatch(pending, start, end):
    """文件窗口 vs pending 请求窗口 → 不一致说明串（一致返回空串）。"""
    if not pending or not pending.get("start") or not pending.get("end"):
        return ""
    want = (pending["start"], pending["end"])
    if want == (start, end):
        return ""
    return "文件窗口 %s~%s ≠ 请求窗口 %s~%s" % (start, end, want[0], want[1])


def cmd_collect(a):
    pending = load_pending()
    if pending and not a.region:
        a.region = pending.get("region", "")
    since = _pending_ts(pending) if pending else None
    path, others = find_export(a.downloads, since, a.file)
    if not path:
        print("[pull] 没找到可用的导出文件（%s 下 %s*.xlsx，且 mtime 早于 pending）"
              % (a.downloads, FILE_PREFIX))
        print("[pull] 先在罗盘点「导出数据」，或显式 --file 指定")
        return 2

    w_start, w_end = bi.read_window(path)
    if not (w_start and w_end):
        print("[pull] 拒收：%s 读不到「数据分析日期」窗口" % os.path.basename(path))
        return 3

    mismatch = window_mismatch(pending, w_start, w_end)
    digest = obs.sha256_file(path)
    existing, _ = obs.read_all(a.obs_path)
    dup = any((r.get("file") or {}).get("sha256") == digest for r in existing)

    print("[pull] 文件 %s" % os.path.basename(path))
    print("[pull] 窗口 %s~%s | sha256 %s | 已入账 %s"
          % (w_start, w_end, digest[:12], "是（重复）" if dup else "否"))
    if mismatch:
        print("[pull] ⚠ 窗口不一致：%s" % mismatch)
        print("       （URL 的 timeRange 与控件值可能差一天，实测过；以文件表头为准）")
        if not a.accept_mismatch:
            print("[pull] 中止：确认无误后加 --accept-mismatch 强制接受")
            return 4

    inbox = a.inbox or obs.INBOX_DIR
    if not a.apply:
        print("[pull] dry-run：将移动到 %s 并落账（加 --apply 执行）" % inbox)
        return 0

    os.makedirs(inbox, exist_ok=True)
    dest = os.path.join(inbox, os.path.basename(path))
    if os.path.abspath(dest) != os.path.abspath(path):
        shutil.move(path, dest)
    print("[pull] 已移入 %s" % dest)

    ns = argparse.Namespace(start=w_start, end=w_end, region=a.region, stage="auto",
                            no_obs=False, obs_path=a.obs_path, overwrite=a.overwrite,
                            sparse_zero=a.sparse_zero, apply=True)
    out = bi.ingest_one(dest, ns)
    bi._print_report(out, apply=True)
    if out.get("error"):
        return 5
    print("\n[pull] 完成。查看覆盖率：python3 scripts/obs.py coverage --region %s"
          % (a.region or ""))
    return 0


def main():
    ap = argparse.ArgumentParser(description="罗盘数据回流（B 路径：浏览器导出 + 自动落账）")
    sub = ap.add_subparsers(dest="cmd")
    sub.required = True

    p = sub.add_parser("plan", help="算窗口 + 打印 URL")
    p.add_argument("--region", default="MY")
    p.add_argument("--shortcut", default="last7days", choices=list(SHORTCUTS))
    p.add_argument("--start", default="")
    p.add_argument("--end", default="")
    p.add_argument("--anchor", default="", help="以哪天为'今天'（回放历史用，YYYY-MM-DD）")
    p.add_argument("--downloads", default=DEFAULT_DOWNLOADS)
    p.add_argument("--write", action="store_true", help="写 pending 标记")

    c = sub.add_parser("collect", help="收文件 + 校验 + 落账")
    c.add_argument("--region", default="")
    c.add_argument("--file", default="", help="显式指定导出文件")
    c.add_argument("--downloads", default=DEFAULT_DOWNLOADS)
    c.add_argument("--inbox", default="")
    c.add_argument("--obs-path", default=obs.OBS_PATH)
    c.add_argument("--overwrite", action="store_true")
    c.add_argument("--sparse-zero", action="store_true")
    c.add_argument("--accept-mismatch", action="store_true")
    c.add_argument("--apply", action="store_true")

    args = ap.parse_args()
    if args.cmd == "plan":
        return cmd_plan(args)
    return cmd_collect(args)


if __name__ == "__main__":
    sys.exit(main())
