#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""traffic_checklist.py — T+0 免费流量三件套「后台操作清单」生成器（2026-12-03 P0-3）

为什么是清单而不是自动写：三件套全部在 TikTok 商家后台完成，ERP 无对应写接口
（traffic_actions.csv 只记录"我做了什么动作"，回填靠人工）。175 项逾期 → 把每款
缺的动作 + 后台入口路径 + 分组列成可勾选清单，人工照着做，做完用
`backflow.py traffic --ttl-id ... --new-user-discount true --discount-set-at <日期>` 回填。

四个动作的后台路径（来源标注）：
  新品折扣/早鸟价  商家中心 → 营销工具 → 早鸟价 / 新品折扣（THIRD_PARTY_ONLY 妙手ERP）
  销售加速任务     商家中心 → 商品 → 销售加速器(SKPP)（VERIFIED 官方 seller.tiktokshopglobalselling.com）
  机会词提报       商家中心 → 商品 → 商品机会(商机中心) → 关联词提报（THIRD_PARTY_ONLY 妙手ERP）

只读，不写 ERP。输出 erp_data/traffic_checklist.md + .csv
"""
import csv
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from backflow import read_rows, read_traffic, load_config, BACKFLOW  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ERP = os.path.join(ROOT, "erp_data")

ACTIONS = [
    ("new_user_discount", "新品折扣/早鸟价", "营销工具 → 早鸟价/新品折扣"),
    ("accelerator_task", "销售加速任务", "商品 → 销售加速器(SKPP)"),
    ("opportunity_apply", "机会词提报", "商品 → 商品机会 → 关联词提报"),
]


def is_done(row, key, date_key):
    v = str(row.get(key) or "").strip().lower()
    d = str(row.get(date_key) or "").strip()
    return v in ("true", "1", "yes", "done", "是") and bool(d)


DATE_KEYS = {"new_user_discount": "discount_set_at",
             "accelerator_task": "accelerator_done_at",
             "opportunity_apply": "opportunity_apply_at"}


def main():
    cfg = load_config()
    bf = read_rows(BACKFLOW)
    tr = {str(r.get("ttl_id")): r for r in read_traffic()}
    # 只列 MY（主攻站）；TH 存量维护不投新品
    rows = [r for r in bf if str(r.get("region")) == "MY"]
    groups = {}
    for r in rows:
        tid = str(r.get("ttl_id"))
        tra = tr.get(tid, {})
        missing = [name for key, name, _ in ACTIONS
                   if not is_done(tra, key, DATE_KEYS[key])]
        if not missing:
            continue
        shop = r.get("shop") or "(无店铺)"
        pub = r.get("publish_date") or "(无日期)"
        groups.setdefault((shop, pub), []).append((tid, r.get("title", "")[:40], missing))

    md = ["# T+0 免费流量三件套 — 后台操作清单（MY 站）",
          "",
          "> 生成 %s ｜ 逾期/未完成 %d 款 ｜ 数据源 backflow.csv × traffic_actions.csv"
          % (time.strftime("%Y-%m-%d %H:%M"), sum(len(v) for v in groups.values())),
          "",
          "## 后台入口（每款都要做缺的动作）",
          "| 动作 | TikTok 商家中心路径 | 来源 |",
          "|---|---|---|",
          "| 新品折扣/早鸟价 | 营销工具 → 早鸟价 / 新品折扣 | THIRD_PARTY_ONLY 妙手ERP |",
          "| 销售加速任务 | 商品 → 销售加速器(SKPP) | VERIFIED 官方卖家中心 |",
          "| 机会词提报 | 商品 → 商品机会(商机中心) → 关联词提报 | THIRD_PARTY_ONLY 妙手ERP |",
          "",
          "## 做完回填（每款一条命令）",
          "```bash",
          "python3 scripts/backflow.py traffic --ttl-id <TTL> \\",
          "  --new-user-discount true --discount-set-at 2026-12-04 \\",
          "  --accelerator-task true --accelerator-done-at 2026-12-04 \\",
          "  --opportunity-apply true --opportunity-apply-at 2026-12-04",
          "```",
          "（只勾 true 不填日期 = 按未完成处理，三项都要带日期）",
          ""]
    csv_rows = []
    for (shop, pub), items in sorted(groups.items()):
        md.append("### %s ｜ 上架 %s ｜ %d 款" % (shop, pub, len(items)))
        md.append("")
        md.append("| ttl_id | 标题 | 缺的动作 |")
        md.append("|---|---|---|")
        for tid, title, missing in items:
            md.append("| %s | %s | %s |" % (tid, title, "、".join(missing)))
            csv_rows.append({"ttl_id": tid, "shop": shop, "publish_date": pub,
                             "title": title, "missing": "|".join(missing)})
        md.append("")

    open(os.path.join(ERP, "traffic_checklist.md"), "w", encoding="utf-8").write("\n".join(md))
    with open(os.path.join(ERP, "traffic_checklist.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["ttl_id", "shop", "publish_date", "title", "missing"])
        w.writeheader()
        w.writerows(csv_rows)
    print("[traffic_checklist] MY 未完成三件套 %d 款 / %d 个(店铺×上架日)分组"
          % (len(csv_rows), len(groups)))
    print("  → erp_data/traffic_checklist.md（人工照做）+ .csv（回填核对）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
