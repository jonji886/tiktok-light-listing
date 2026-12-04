#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""site_attrs.py — 在售品 productAttributes 批量补写（2026-12-03 P0，属性通道实证打通）

背景（当日实证链）：
  1. card_quality.csv：MY 212/212 在售品平台侧 productAttributes = 0（ATTRS_LT5 全 BLOCK）。
     2026-11-26 口径「不破解属性接口、attrs-warn 放行」的前提是"阈值与能力脱节"——
     2026-12-03 数据推翻：发布成功 ≠ 入池，属性为 0 = 推荐/搜索拿不到品类信号（入池率 0%）。
  2. 单品实验 num_iid=1738774099074712663：updatePlatformItem 写 productAttributes
     → 回执 success → 3 分钟后回读 5/5 生效、状态仍 ACTIVATE（VERIFIED）。
     ⚠ ERP 详情缓存数分钟，写后立即回读=0 属假阴性，必须等 ≥3 分钟再核。

属性来源优先级：
  A. 草稿快照 erp_data/ttl_detail_<ttl_id>.json 的 productCreateRequestV2.product_attributes
     （ERP 采集认领时自带 + 马来语翻译，与货源匹配度最高）
  B. 类目通用默认值集 CATEGORY_DEFAULTS（600427 围裙实测 5/5 被平台接受并回填名称；
     自由文本值平台会转成内部 id，如 Corak "Bunga/rumput/daun" → 7273037700591601410）
  C. 两者都无 → 跳过（宁可不填，不编造类目没有的属性）

守卫：汉字零容忍（[12052250] 教训）、值名 B2B 词不查（属性值是平台枚举，不在标题词表管辖）、
写前备份 detail、默认 dry-run。

用法：
  python3 scripts/site_attrs.py plan --site MY                # 生成执行计划（只读）
  python3 scripts/site_attrs.py plan --site MY --out-plan x.json
  python3 scripts/site_attrs.py apply --plan x.json           # dry-run
  python3 scripts/site_attrs.py apply --plan x.json --save    # 真写（逐品间隔 sleep）
  python3 scripts/site_attrs.py verify --plan x.json          # 写后回读核验（等缓存）
"""
import argparse
import copy
import glob
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import site_goods as SG  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ERP = os.path.join(ROOT, "erp_data")
CJK = re.compile(r"[\u4e00-\u9fff]")

# 600427 围裙：2026-12-03 单品实验 5/5 VERIFIED 被平台接受（回读带官方属性名）
# id 语义（平台回读）：100856=Lengan Baju(袖长) 100701=Bahan(材质) 100443=Ciri(功能)
#                      100198=Corak(图案) 100841=Poket(口袋)
CATEGORY_DEFAULTS = {
    "600427": [
        {"id": "100856", "values": [{"id": "1004396"}]},        # Tiada Lengan 无袖
        {"id": "100701", "values": [{"id": "1000037"}]},        # Kanvas 帆布
        {"id": "100443", "values": [{"id": "1000330"}]},        # Kalis air 防水
        {"id": "100198", "values": [{"name": "Bunga/rumput/daun"}]},  # 花草图案（自由文本→平台转id）
        {"id": "100841", "values": [{"id": "1004332"}]},        # Dengan Poket 带口袋
    ],
}


def find_v2(obj):
    if isinstance(obj, dict):
        if "productCreateRequestV2" in obj:
            return obj["productCreateRequestV2"]
        for v in obj.values():
            r = find_v2(v)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = find_v2(v)
            if r is not None:
                return r
    return None


def draft_attrs(ttl_id):
    """来源 A：草稿快照的 product_attributes（可能为 JSON 字符串）。"""
    f = os.path.join(ERP, "ttl_detail_%s.json" % ttl_id)
    if not os.path.exists(f):
        return None
    try:
        d = json.load(open(f, encoding="utf-8"))
    except Exception:
        return None
    v2 = find_v2(d)
    if isinstance(v2, str):
        try:
            v2 = json.loads(v2)
        except Exception:
            return None
    if not isinstance(v2, dict):
        return None
    pa = v2.get("product_attributes") or []
    return pa if pa else None


def sanitize(attrs):
    """汉字零容忍 + 结构收敛（只留 id/values[].id|name）。"""
    blob = json.dumps(attrs, ensure_ascii=False)
    if CJK.search(blob):
        return None, "属性含汉字（[12052250] 风险）"
    out = []
    for a in attrs:
        aid = str(a.get("id") or "").strip()
        vals = []
        for v in (a.get("values") or []):
            nv = {}
            if v.get("id"):
                nv["id"] = str(v["id"])
            elif v.get("name"):
                nv["name"] = str(v["name"]).strip()
            if nv:
                vals.append(nv)
        if aid and vals:
            out.append({"id": aid, "values": vals})
    return (out or None), None


def cmd_plan(a):
    # 在售品映射链：sg list(numIid/sellerId/outerId) × onsale_snapshot(ACTIVATE)
    sg_f = a.sg or os.path.join(ERP, "_run", "sg_all_20261203_final.json")
    snap_f = a.snapshot or os.path.join(ERP, "onsale_snapshot.json")
    sg = json.load(open(sg_f, encoding="utf-8"))["data"]["list"]
    snap = json.load(open(snap_f, encoding="utf-8"))["results"]
    onsale_offers = {k for k, v in snap.items() if v.get("on_sale")}
    num_by_offer = {}
    for it in sg:
        num_by_offer[str(it.get("outerId"))] = (str(it["numIid"]), str(it["sellerId"]))

    import csv
    bf_by_offer = {}
    bf_path = os.path.join(ERP, "backflow.csv")
    if os.path.exists(bf_path):
        for r in csv.DictReader(open(bf_path, encoding="utf-8-sig")):
            bf_by_offer[str(r.get("offer_id"))] = r

    plan, skipped = [], []
    for off in sorted(onsale_offers):
        bfrow = bf_by_offer.get(off, {})
        region = bfrow.get("region") or ""
        if a.site and region and region != a.site:
            skipped.append({"offer_id": off, "why": "region=%s 非 %s" % (region, a.site)})
            continue
        if off not in num_by_offer:
            skipped.append({"offer_id": off, "why": "sg list 无此货源（numIid 映射缺失）"})
            continue
        num, seller = num_by_offer[off]
        ttl = str(bfrow.get("ttl_id") or "") or None
        src, attrs = None, None
        if ttl:
            attrs = draft_attrs(ttl)
            if attrs:
                src = "draft"
        if not attrs:
            attrs = None  # 类目默认值要等 detail 拿到 categoryId 才能选 → apply 阶段再定
        attrs, err = (sanitize(attrs) if attrs else (None, None))
        if attrs and err:
            skipped.append({"offer_id": off, "num_iid": num, "why": err})
            continue
        plan.append({"offer_id": off, "num_iid": num, "seller_id": seller,
                     "ttl_id": ttl or "", "attrs_source": src or "category_default",
                     "attrs": attrs})
    out = a.out_plan or os.path.join(ERP, "_run", "attr_plan_%s.json" % time.strftime("%Y%m%d"))
    json.dump({"generated": time.strftime("%Y-%m-%d %H:%M:%S"),
               "plan": plan, "skipped": skipped}, open(out, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    n_draft = sum(1 for p in plan if p["attrs_source"] == "draft")
    print("[site_attrs] 计划 %d 款（草稿属性 %d / 类目默认 %d）| 跳过 %d → %s"
          % (len(plan), n_draft, len(plan) - n_draft, len(skipped), out))
    for s in skipped[:10]:
        print("  跳过:", s["offer_id"], s["why"][:60])
    return 0


def resolve_attrs(item, detail_cat):
    """草稿属性优先；不足 5 项时用类目默认集补齐（同 id 冲突保留草稿值）。"""
    cat = str(detail_cat or "")
    draft = item.get("attrs") or []
    if len(draft) >= 5:
        return draft, item.get("attrs_source")
    defaults = CATEGORY_DEFAULTS.get(cat) or []
    merged = list(draft)
    have = {str(x["id"]) for x in merged}
    for d in defaults:
        if str(d["id"]) not in have:
            merged.append(d)
            have.add(str(d["id"]))
        if len(merged) >= 5:
            break
    merged, err = sanitize(merged)
    if not merged:
        return None, err
    src = ("draft+%d" % len(draft)) if draft else "category_default"
    return merged, src + ":" + cat


def cmd_apply(a):
    doc = json.load(open(a.plan, encoding="utf-8"))
    plan = doc["plan"]
    if a.limit:
        plan = plan[: a.limit]
    bk_dir = os.path.join(ERP, "_backup", time.strftime("%Y%m%d_%H%M") + "_site_attrs")
    ok, fail, skip = 0, 0, 0
    for i, item in enumerate(plan, 1):
        num, seller = item["num_iid"], item["seller_id"]
        try:
            r, d = SG.get_detail(num, seller)
        except SystemExit as e:
            print("[%d/%d] %s 详情失败: %s" % (i, len(plan), num, str(e)[:60]))
            fail += 1
            continue
        os.makedirs(bk_dir, exist_ok=True)
        open(os.path.join(bk_dir, "detail_%s.json" % num), "w",
             encoding="utf-8").write(json.dumps(r, ensure_ascii=False))
        cur = d.get("productAttributes") or []
        if len(cur) >= 5:
            print("[%d/%d] %s 已有 %d 项属性，跳过" % (i, len(plan), num, len(cur)))
            skip += 1
            continue
        attrs, src = resolve_attrs(item, d.get("categoryId"))
        if not attrs:
            print("[%d/%d] %s cat=%s 无草稿属性且无类目默认集 → 跳过（宁缺毋造）"
                  % (i, len(plan), num, d.get("categoryId")))
            skip += 1
            continue
        body_d = copy.deepcopy(d)
        body_d.pop("replicatedProducts", None)
        body_d.pop("multiCountrySkuSalesConfig", None)
        body_d["productAttributes"] = attrs
        body = {"sellerId": seller, "platform": "tiktok",
                "numIid": num, "tiktokDetailInfo": body_d}
        print("[%d/%d] %s 写 %d 项属性（%s）%s"
              % (i, len(plan), num, len(attrs), src, "" if a.save else "dry-run"))
        if not a.save:
            continue
        try:
            res = SG.post("/item/item/updatePlatformItem", body)
        except SystemExit as e:
            # 网络错误 = 写结果未知。纪律：禁止盲重试，记 UNKNOWN 交 verify 回读核验，继续下一款
            print("   ⚠ 写结果未知（网络）: %s → 交 verify 回读，不盲重试" % str(e)[:80])
            fail += 1
            continue
        if res.get("success") is False:
            print("   ✗", str(res.get("errorMessage"))[:120])
            fail += 1
        else:
            ok += 1
        time.sleep(a.sleep)
    print("[site_attrs] apply 完成：写成功 %d / 失败 %d / 跳过 %d（备份 %s）"
          % (ok, fail, skip, bk_dir))
    print("[site_attrs] ⚠ ERP 详情缓存数分钟——用 verify 子命令回读核验，不要即时判败")
    return 0 if not fail else 1


def cmd_verify(a):
    doc = json.load(open(a.plan, encoding="utf-8"))
    plan = doc["plan"]
    if a.limit:
        plan = plan[: a.limit]
    good, bad, pending = [], [], []
    for item in plan:
        try:
            _r, d = SG.get_detail(item["num_iid"], item["seller_id"])
        except SystemExit:
            pending.append(item["num_iid"])
            continue
        pa = d.get("productAttributes") or []
        (good if len(pa) >= 5 else (pending if len(pa) == 0 else bad)).append(
            {"num_iid": item["num_iid"], "n": len(pa), "status": d.get("productStatus")})
        time.sleep(0.3)
    print("[verify] ≥5项 %d | 1-4项 %d | 0项(可能缓存未到/写入被丢弃) %d"
          % (len(good), len(bad), len(pending)))
    for x in bad[:10]:
        print("  部分:", x)
    for x in pending[:10]:
        print("  零:", x)
    # 状态守卫：任何非 ACTIVATE 都要暴露
    for x in good + bad + pending:
        if isinstance(x, dict) and x.get("status") not in (None, "ACTIVATE"):
            print("  ⚠ 状态异常:", x)
    return 0


def main():
    ap = argparse.ArgumentParser(description="在售品属性批量补写")
    sub = ap.add_subparsers(dest="cmd")
    sub.required = True
    p = sub.add_parser("plan")
    p.add_argument("--site", default="MY")
    p.add_argument("--sg", default="")
    p.add_argument("--snapshot", default="")
    p.add_argument("--out-plan", default="")
    a = sub.add_parser("apply")
    a.add_argument("--plan", required=True)
    a.add_argument("--limit", type=int, default=0)
    a.add_argument("--sleep", type=float, default=1.0)
    a.add_argument("--save", action="store_true")
    v = sub.add_parser("verify")
    v.add_argument("--plan", required=True)
    v.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    sys.exit({"plan": cmd_plan, "apply": cmd_apply, "verify": cmd_verify}[args.cmd](args))


if __name__ == "__main__":
    main()
