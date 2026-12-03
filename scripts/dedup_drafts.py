#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dedup_drafts.py — 采集箱重复草稿扫描/清理（2026-12-03 P2-5）

治的痛：my20 批 prepublish_guard 抓到 4 条「同一货源ID 在采集箱出现 2 次」
（历史 claim 超时后盲目重试的产物）。prepublish 只报警不处理，人工翻列表定
去留每批 ~5min，而且**发布链路随时可能被它拦停**（闸门 rc=1 → 不发布）。

判定规则（保守）：
  - 同货源ID 多草稿时，**保留 pipeline state 引用的 ttl_id**（那是走完
    edit/闸门的那条），其余标删；
  - state 都不认识的新对（历史遗留）：保留信息更全的一条（SKU 数多 / 更新时间新），
    标 report-only——**没有 state 背书一律不自动删**，交给人；
  - --apply 只删「有 state 背书保留项」的对照组，且打印每条明细。

用法：
  python3 scripts/dedup_drafts.py                # 只报告（默认安全）
  python3 scripts/dedup_drafts.py --apply        # 删可安全判定的重复项
  python3 scripts/dedup_drafts.py --csv x.csv    # 指定列表文件

退出码：0 无重复 / 1 有重复未处理 / 2 输入问题（列缺失等）
"""
import argparse
import csv
import glob
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
LIST_CSV = os.path.join(ROOT, "erp_data", "tiktok_list.csv")


def refresh_list():
    p = subprocess.run([sys.executable, os.path.join(HERE, "erp_client.py"),
                        "ttl-list", "--region", "MY", "--size", "300"],
                       cwd=ROOT, capture_output=True, text=True, timeout=300)
    return p.returncode == 0


def state_ttls():
    """offer_id -> [ttl_id...]（pipeline state 有编辑产出的才算背书；
    同 offer 多批认领会有多条，全部收集）。"""
    out = {}
    for f in glob.glob(os.path.join(ROOT, "erp_data", "_run", "pipeline", "*.json")):
        try:
            with open(f, encoding="utf-8") as fh:
                st = json.load(fh)
            oid, ttl = str(st.get("offer_id") or ""), str(st.get("ttl_id") or "")
            endorsed = bool(st.get("done_stages")) or bool(st.get("detail_file"))
            if oid and ttl and endorsed:
                out.setdefault(oid, []).append(ttl)
        except Exception:
            continue
    return out


def onsale_ttls():
    """backflow.csv 已发布/在售的 ttl_id——**永不删除**（第一优先级，
    高于 state 背书：my20 场景下同 offer 可能有在售老品 + 编辑中新草稿，
    保 state 删其余会误删在售链接，断流量）。"""
    out = set()
    p = os.path.join(ROOT, "erp_data", "backflow.csv")
    if os.path.exists(p):
        with open(p, encoding="utf-8-sig") as fh:
            for r in csv.DictReader(fh):
                t = str(r.get("ttl_id") or "").strip()
                if t:
                    out.add(t)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=LIST_CSV)
    ap.add_argument("--apply", action="store_true", help="删除可安全判定的重复草稿")
    ap.add_argument("--refresh", action="store_true", help="先 ttl-list 刷新")
    a = ap.parse_args()

    if a.refresh or not os.path.exists(a.csv):
        if not refresh_list():
            print("[dedup] ttl-list 刷新失败（token/env?），用现有文件继续"
                  if os.path.exists(a.csv) else "[dedup] 无列表可用")
            if not os.path.exists(a.csv):
                return 2
    rows = list(csv.DictReader(open(a.csv, encoding="utf-8-sig")))
    if not rows or "货源ID" not in rows[0]:
        print("[dedup] 列表缺「货源ID」列，终止")
        return 2

    by_src = {}
    for r in rows:
        by_src.setdefault(str(r["货源ID"]).strip(), []).append(r)
    dups = {k: v for k, v in by_src.items() if len(v) > 1}
    if not dups:
        print("[dedup] ✓ 采集箱 %d 行，无重复货源ID" % len(rows))
        return 0

    stt = state_ttls()
    ons = onsale_ttls()
    del_ids, unsure = [], []
    for oid, group in sorted(dups.items()):
        ids = [str(g.get("ttl_id") or "") for g in group]
        protected = [i for i in ids if i in ons]          # 在售：永不删
        endorsers = stt.get(oid, [])
        keepers = set(protected) | {i for i in ids if i in endorsers}
        drop = [i for i in ids if i not in keepers]
        if keepers and drop:
            del_ids += drop
            print("  %-15s ×%d  保留=%s（%s）→ 删 %s"
                  % (oid, len(ids), sorted(keepers),
                     "在售" if protected else "state背书", drop))
        else:
            unsure.append(oid)
            print("  %-15s ×%d  ids=%s  ⚠ 无在售/state 背书可定去留，人工" % (oid, len(ids), ids))

    print("[dedup] 重复货源 %d 组：可安全删 %d 条，需人工 %d 组"
          % (len(dups), len(del_ids), len(unsure)))
    if not del_ids:
        return 1 if unsure else 0
    if not a.apply:
        print("[dedup] 报告模式（未删除）。确认后加 --apply")
        return 1
    p = subprocess.run([sys.executable, os.path.join(HERE, "erp_client.py"),
                        "ttl-del", "--ids", ",".join(del_ids)],
                       cwd=ROOT, capture_output=True, text=True, timeout=300)
    print(p.stdout.strip() or p.stderr.strip())
    return 0 if p.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
