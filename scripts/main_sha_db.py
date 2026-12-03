#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""main_sha_db.py — 主图**字节指纹**跨品库（2026-12-03，重复主图前置屏蔽）。

为什么要有这个模块（实测 VERIFIED 2026-12-03）：
  A② 主图指纹库（used_main_images.json）按 **URL** 匹配——但同款不同供应商
  复用同一张图时 **URL 不同、字节相同**（MY 实测 3 对：734156574542/896207729629、
  679715324548/717954032629、944819953928/709139022161，5 张主图 sha 全部相同，
  URL 分别是 ...2216324997014 与 ...2218798708757 两个供应商的图）。
  URL 匹配对这种「同图不同链」完全失明 → 重复铺货漏网。
  本库 key = content_sha256（图片字节），与 image_gate.scan / pick_mains 已算好的
  字段同源，零额外下载成本。

消费方：
  precheck.py  C 段 pick_mains：挑 5 张时剔除 sha 已被**其他货源**占用的候选；
               剔完不足 5 张 → C⑦ 弃品（换货源，不是硬铺）。过闸后登记本品 sha。
  make_waves.py --prefilter-images：出池前种子主图 sha 命中 → 直接不进波（省一轮 B0）。
  audit 子命令：对全部已落盘 mains.txt 做跨品 sha 聚类（存量重复报告）。

保守性说明（与 URL 库同款缺陷，如实记录）：
  过闸登记发生在发布结果确定前——品后续死在 edit/publish，其 sha 仍留在库，
  可能挡掉一张本可复用的图。代价 = 换一张干净图；收益 = 杜绝重复铺货。
  方向正确，不修。

用法：
  python3 scripts/main_sha_db.py bootstrap     # 从历史 mains.txt+review.json 重建库
  python3 scripts/main_sha_db.py audit         # 跨品重复 sha 报告
  python3 scripts/main_sha_db.py stats
"""
import argparse
import glob
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
os.chdir(ROOT)
sys.path.insert(0, HERE)

DB = "erp_data/used_main_shas.json"   # {sha: offer_id}


def load():
    try:
        return json.load(open(DB, encoding="utf-8"))
    except Exception:
        return {}


def save(db):
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    json.dump(db, open(DB, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def sha_of_file(path):
    try:
        return hashlib.sha256(open(path, "rb").read()).hexdigest()
    except Exception:
        return ""


def check(shas, oid, db=None):
    """候选 sha 集合 → [(sha, owner_oid)] 命中他人（同 oid 自己不算）。"""
    db = db if db is not None else load()
    oid = str(oid)
    return [(s, db[s]) for s in shas if s and db.get(s) and db[s] != oid]


def register(shas, oid, db=None):
    db = db if db is not None else load()
    for s in shas:
        if s:
            db[s] = str(oid)
    return db


def _url_sha_map(review_path):
    out = {}
    try:
        d = json.load(open(review_path, encoding="utf-8"))
    except Exception:
        return out
    for im in d.get("images") or []:
        if im.get("content_sha256") and im.get("url"):
            out[im["url"]] = im["content_sha256"]
    return out


def cmd_bootstrap(args):
    """历史品：pipeline/<oid>/edit/mains.txt × review.json(url→sha) → 登记。"""
    db = load() if args.incremental else {}
    n_ok = n_miss = 0
    for sp in glob.glob("erp_data/_run/pipeline/*/"):
        oid = os.path.basename(sp.rstrip("/"))
        mp = os.path.join(sp, "edit", "mains.txt")
        stf = sp.rstrip("/") + ".json"
        if not (os.path.exists(mp) and os.path.exists(stf)):
            continue
        try:
            ttl = str(json.load(open(stf, encoding="utf-8")).get("ttl_id") or "")
        except Exception:
            ttl = ""
        rev = "erp_data/image_gate/%s/review.json" % ttl
        m = _url_sha_map(rev) if ttl else {}
        if not m:
            n_miss += 1
            continue
        urls = [u.strip() for u in open(mp, encoding="utf-8") if u.strip()]
        shas = [m[u] for u in urls if u in m]
        if shas:
            register(shas, oid, db)
            n_ok += 1
        else:
            n_miss += 1
    save(db)
    print("bootstrap：登记 %d 品（sha 条目 %d），无 review 跳过 %d → %s"
          % (n_ok, len(db), n_miss, DB))
    return 0


def _full_sha_owners():
    """sha → {offer_ids}——从历史 mains.txt × review.json 全量重算。

    不用 DB 文件算：DB 是 sha→单归属（后写覆盖），重复信息在写入时就塌了。
    DB 只服务「新候选是否与他人撞图」的判定；跨品重复**报告**必须走全量映射。
    """
    url2sha = {}
    for f in glob.glob("erp_data/image_gate/*/review.json"):
        try:
            d = json.load(open(f, encoding="utf-8"))
        except Exception:
            continue
        for im in d.get("images") or []:
            if im.get("content_sha256") and im.get("url"):
                url2sha[im["url"]] = im["content_sha256"]
    owners = {}
    for sp in glob.glob("erp_data/_run/pipeline/*/"):
        oid = os.path.basename(sp.rstrip("/"))
        mp = os.path.join(sp, "edit", "mains.txt")
        if not os.path.exists(mp):
            continue
        for u in open(mp, encoding="utf-8").read().split():
            s = url2sha.get(u)
            if s:
                owners.setdefault(s, set()).add(oid)
    return owners


def cmd_audit(args):
    """跨品重复：同一 sha 归属 ≥2 个货源 → 分组报告（重复铺货证据）。"""
    owners = _full_sha_owners()
    if not owners:
        print("无 mains.txt×review.json 数据可算")
        return 1
    dup_shas = {s: o for s, o in owners.items() if len(o) > 1}
    pairs = {}
    for s, o in dup_shas.items():
        ol = sorted(o)
        for i in range(len(ol)):
            for j in range(i + 1, len(ol)):
                pairs.setdefault((ol[i], ol[j]), 0)
                pairs[(ol[i], ol[j])] += 1
    print("重复 sha %d 个，涉及货源对 %d 组：" % (len(dup_shas), len(pairs)))
    for (a, b), n in sorted(pairs.items()):
        print("  %s × %s  同图 %d 张" % (a, b, n))
    if args.json:
        out = [dict(pair=[a, b], shared=n) for (a, b), n in sorted(pairs.items())]
        print(json.dumps(out, ensure_ascii=False))
    return 0 if not pairs else 1


def cmd_stats(args):
    db = load()
    owners = set(db.values())
    print("sha 条目 %d，覆盖货源 %d 个 → %s" % (len(db), len(owners), DB))
    return 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    b = sub.add_parser("bootstrap")
    b.add_argument("--incremental", action="store_true", help="不清空现有库")
    a = sub.add_parser("audit")
    a.add_argument("--json", action="store_true")
    sub.add_parser("stats")
    args = ap.parse_args()
    if args.cmd == "bootstrap":
        return cmd_bootstrap(args)
    if args.cmd == "audit":
        return cmd_audit(args)
    return cmd_stats(args)


if __name__ == "__main__":
    sys.exit(main())
