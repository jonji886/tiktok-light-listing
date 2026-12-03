#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""site_goods.py — ERP「商品 → TikTok → 站点商品」（已发布/在售商品）客户端。

⚠️ 与 erp_client.py 的「采集箱」是两套东西：
  采集箱 = 发布前草稿（ttl_id）；本脚本 = 平台侧在售商品（numIid = TikTok 商品 ID）。
接口契约见 references/tiktok-api.md 末章，踩坑见 references/erp-pitfalls.md 第十二章。

只读命令（安全）：
  python3 scripts/site_goods.py list --platform tiktok --limit 10
  python3 scripts/site_goods.py detail --num-iid <id> --out erp_data/site_detail_<id>.json
  python3 scripts/site_goods.py log --num-iid <id>
  python3 scripts/site_goods.py status --offer <1688货源ID>     # 真正的「是否在售」判定

⚠️ 三个 ID 别混（2026-11-25 踩过）：
  - offer_id    1688 货源 ID（646441528349）—— logs 的 itemId / 站点商品的 outerId
  - itemCenterNumIid  ERP 内部商品中心 ID（1574...）—— **不能**喂 queryPlatformItemDetail
  - numIid       TikTok 商品 ID（1738...）—— 只有它能查详情；来源是 logs 的 platformItemId
  判在售只能看 productStatus：ACTIVATE/在售 = 真在售；INITIAL = 已创建待审核（不算上架）。

写命令（默认 dry-run，必须显式 --save）：
  python3 scripts/site_goods.py update-desc --num-iid <id> --text-file desc_th.txt
  python3 scripts/site_goods.py update-desc --num-iid <id> --text-file desc_th.txt --save

  --text-file 是当地语言纯文本，用空行分段（→ 逐段包 <p>）。
  ⚠️ 保存 body 必须删 replicatedProducts，否则平台报 Missing SKU details；
  ⚠️ ERP 详情接口有数分钟缓存：--save 后立刻回读常仍是旧值（实测数分钟后才显示新描述），
     别过早判失败；平台侧是否同步仍需回 TikTok 后台人工复核。

上/下架（2026-12-03 契约坐实，ops=UP_SHELF/DOWN_SHELF 从前端包逆向 VERIFIED）：
  python3 scripts/site_goods.py updown --num-iid <id> --ops DOWN_SHELF --seller <shopId>
  默认 dry-run；--save 提交；下架须再加 --yes。详见 cmd_updown 注释与 tiktok-api.md。
"""
import argparse
import copy
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

_DEFAULT_BASE = "https://erp.kuaidizs.cn"
# ERP_BASE_URL 可配（.env）；占位/示例值回落默认，见 erp_client.py 同款口径
_env_base = (os.environ.get("ERP_BASE_URL") or "").strip()
BASE = _env_base if _env_base and "example.com" not in _env_base and not _env_base.startswith("<") else _DEFAULT_BASE
HTTP_TIMEOUT = float(os.environ.get("ERP_HTTP_TIMEOUT") or 30)
# 站点商品翻页聚合单请求实测慢（全量 blob），读取上限独立配置（2026-11-27 集中管理）
SITE_TIMEOUT = float(os.environ.get("ERP_SITE_HTTP_TIMEOUT") or 180)
TOKEN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "erp_token.txt")
DEFAULT_SELLER = os.environ.get("TH_SELLER_ID", "<TH_SELLER_ID>")  # 存量 TH 店；从 .env 读，仓库不存真实值
HEADERS = {
    "Content-Type": "application/json;charset=UTF-8",
    "appType": "3",
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
}


# 写操作路径：updatePlatformItem 超时 504 时后端可能已执行（pitfalls 实证），
# 结果未知禁止盲重试，须回读详情确认
SITE_WRITE_PATHS = ("updatePlatformItem", "itemBatchUpDownShelf")


def post(path, body):
    import agentlog
    is_write = any(w in path for w in SITE_WRITE_PATHS)
    action = path.rsplit("/", 1)[-1]
    t0 = time.time()
    if not os.path.exists(TOKEN_FILE):
        sys.exit("[site] 缺 token 文件：先登录 ERP 并用 erp_token_grab.py 落盘")
    tok = open(TOKEN_FILE, encoding="utf-8").read().strip()
    agentlog.set_secret(tok)
    req = urllib.request.Request(BASE + path, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 method="POST")
    for k, v in HEADERS.items():
        req.add_header(k, v)
    req.add_header("qnquerystring", tok)
    try:
        with urllib.request.urlopen(req, timeout=SITE_TIMEOUT) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        # 保持旧行为：ERP 的业务错误体在 HTTPError 里，读出继续解析
        raw = e.read().decode("utf-8", "replace")
    except Exception as e:
        info = agentlog.classify(e, is_write=is_write)
        unk = is_write and info.get("error_type") in ("api_timeout", "network_error",
                                                      "external_service_error")
        agentlog.event(action, status="unknown" if unk else "failed",
                       duration_ms=(time.time() - t0) * 1000,
                       error=dict(info, error_code=type(e).__name__), tool="site_goods",
                       meta={"path": path,
                             "note": "写操作结果未知：nginx 504/超时 ≠ 未执行，必须回读确认" if unk else ""})
        if unk:
            sys.exit(f"[site] 写请求异常(结果未知，禁止盲重试) {path}: {e}")
        sys.exit(f"[site] 网络错误 {path}: {e}")
    try:
        j = json.loads(raw)
    except Exception:
        agentlog.event(action, status="failed", duration_ms=(time.time() - t0) * 1000,
                       error={"error_code": "NON_JSON", "error_type": "data_format_error"},
                       tool="site_goods", meta={"path": path})
        sys.exit(f"[site] 响应非 JSON {path}: {raw[:200]}")
    agentlog.event(action, status="success" if j.get("success", True) else "failed",
                   duration_ms=(time.time() - t0) * 1000, tool="site_goods",
                   meta={"path": path})
    return j


def desc_stats(desc):
    plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", desc or "")).strip()
    paras = len(re.findall(r"<(?:p|div|li|h[1-6])\b[^>]*>\s*[^<\s]", desc or "", re.I))
    return len(plain), paras


def get_detail(num_iid, seller):
    r = post("/item/item/queryPlatformItemDetail",
             {"sellerId": seller, "platform": "tiktok", "numIid": str(num_iid)})
    if r.get("success") is False:
        sys.exit(f"[site] 详情失败: {r.get('errorMessage')}")
    d = (r.get("data") or {}).get("tiktokDetailInfo")
    if not d:
        sys.exit("[site] 详情无 tiktokDetailInfo（商品可能已下架或 numIid 错）")
    return r, d


def cmd_list(a):
    # 翻页聚合：单页 100 条不够（全平台混排 398+），只拉第 1 页会漏在售品、
    # 导致 backflow_import 的 numIid→货源ID 映射缺条目。循环到取完或空页。
    all_rows, page, total = [], 1, 0
    while True:
        r = post("/item/sysItem/queryPlatformItemListWithPage",
                 {"pageNo": page, "pageSize": a.page_size})
        data = r.get("data") or {}
        rows = data.get("list") or []
        if not rows:
            break
        all_rows += rows
        total = int(data.get("total") or 0)
        if len(all_rows) >= total or page >= 20:
            break
        page += 1
    rows = all_rows
    if a.platform:
        rows = [x for x in rows if str(x.get("platform")) == a.platform]
    print(f"[site] total(全平台)={total} 聚合={len(all_rows)} 筛后={len(rows)}")
    for x in rows[:a.limit]:
        print(f"  {x.get('numIid')} | {x.get('outerId')} | {x.get('sellerNick')} | "
              f"{str(x.get('itemAlias'))[:46]}")
    if a.out:
        os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
        payload = {"data": {"list": all_rows, "total": total}, "success": True}
        open(a.out, "w", encoding="utf-8").write(json.dumps(payload, ensure_ascii=False, indent=2))
        print(f"[site] 原始响应（含翻页聚合） → {a.out}")


def cmd_detail(a):
    r, d = get_detail(a.num_iid, a.seller)
    n, p = desc_stats(d.get("description"))
    skus = d.get("skus") or []
    price = (skus[0].get("price") or {}).get("salePrice") if skus else "?"
    print(f"[site] {a.num_iid} | {d.get('productStatus')}/{d.get('productStatusName')} "
          f"| 标题 {str(d.get('title'))[:46]}")
    print(f"       description 纯文本 {n} 字符 / {p} 段 | SKU {len(skus)} 个 | 首价 {price} "
          f"| 类目 {d.get('categoryId')} | 多国家副本 {len(d.get('replicatedProducts') or [])}")
    out = a.out or f"erp_data/site_detail_{a.num_iid}.json"
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    open(out, "w", encoding="utf-8").write(json.dumps(r, ensure_ascii=False, indent=2))
    print(f"[site] 已落盘备份 → {out}")


def cmd_log(a):
    r = post("/item/getPlatItemOperateLog",
             {"pageNo": 1, "pageSize": 20, "numIid": str(a.num_iid),
              "viewType": 1, "logOperateTypeList": [8]})
    rows = (r.get("data") or {}).get("list") or []
    print(f"[site] 编辑日志 {len(rows)} 条")
    for x in rows:
        print(f"  {x.get('gmtCreated')} type={x.get('logOperateType')} "
              f"enable={x.get('enableStatus')} by={x.get('operateName')} content={x.get('content')}")


# ────────────── 上/下架（2026-12-03 逆向坐实，此前"ops 未实测"结论作废）──────────────
# 契约来源（VERIFIED，前端包 erp/1.5.1 CrossShopeeSiteGoods.1b94bbfb.js 模块 2585
# useBatchUpDownShelf + app.js API 总表）：
#   POST /item/item/itemBatchUpDownShelf
#     body = {"list":[{"numIid":..,"sellerId":..,"platform":"tiktok"}], "ops":"UP_SHELF"|"DOWN_SHELF"}
#     ops 枚举：批量上架="UP_SHELF"，批量下架="DOWN_SHELF"（bundle 内 n["批量上架"]="UP_SHELF" 坐实）
#   异步回执：响应 data.cacheKey → POST /item/async/getProgress {"asyncCode":cacheKey}
#     progress>=100 或 success → data.result.dataList[{numIid,isSuccess,errorMessage}]
# 写操作纪律：默认 dry-run；--save 才提交；提交前逐品 detail 落盘备份；
#   下架是破坏性可见操作，--save DOWN_SHELF 必须配 --yes（防手滑）。
UPSHELF = "UP_SHELF"
DOWNSHELF = "DOWN_SHELF"


def shelf_progress(cache_key, timeout=60.0):
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        r = post("/item/async/getProgress", {"asyncCode": cache_key})
        last = r
        d = r.get("data") or {}
        if int(d.get("progress") or 0) >= 100 or d.get("success"):
            return d
        time.sleep(2)
    return (last or {}).get("data") or {}


def cmd_update_title(a):
    """改**在售品**平台标题（2026-12-03 实证必要：ttl_edit --title-only 只改采集箱
    草稿，平台标题不同步——当日实验组 5 款提交 4h 后快照仍旧题，VERIFIED）。
    路径 = queryPlatformItemDetail → 改 tiktokDetailInfo.title → updatePlatformItem
    （与 update-desc 同接口同纪律：删 replicatedProducts、写后等数分钟回读）。
    守卫：汉字零容忍 + title_rules B2B 词 + 长度 25-90（与 ttl_edit 同口径，import 同源）。
    """
    try:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__))))
        import title_rules as TR
        if re.search(r"[\u4e00-\u9fff]", a.title):
            sys.exit("[site] TITLE_CJK: 含汉字，拒绝")
        hits = TR.scan_pub(a.title)
        if hits:
            sys.exit("[site] TITLE_B2B: 含 B2B/地理/促销词 %s（config/title_banned_words.txt）"
                     % [w for w, _ in hits])
    except ImportError:
        pass
    if not 25 <= len(a.title.strip()) <= 90:
        print("[site] ⚠ 标题长度 %d 不在 25-90 建议区间（ttl_edit 同口径），仍继续" % len(a.title.strip()))
    r, d = get_detail(a.num_iid, a.seller)
    old = d.get("title") or ""
    if old == a.title.strip():
        print("[site] 新旧标题相同，无需提交")
        return
    body_d = copy.deepcopy(d)
    body_d.pop("replicatedProducts", None)
    body_d.pop("multiCountrySkuSalesConfig", None)
    body_d["title"] = a.title.strip()
    body = {"sellerId": str(a.seller), "platform": "tiktok",
            "numIid": str(a.num_iid), "tiktokDetailInfo": body_d}
    if a.out:
        open(a.out, "w", encoding="utf-8").write(json.dumps(body, ensure_ascii=False, indent=2))
        print("[site] body → %s" % a.out)
    print("[site] 旧: %s" % old[:70])
    print("[site] 新: %s" % a.title.strip()[:70])
    if not a.save:
        print("[site] dry-run：未提交。确认后加 --save")
        return
    res = post("/item/item/updatePlatformItem", body)
    print("[site] 保存响应: %s" % json.dumps(res, ensure_ascii=False)[:300])
    if not a.no_verify:
        # 只验平台侧标题回读（缓存延迟按 pitfalls 12.3 数分钟，verify-wait 默认 0=先读一次）
        time.sleep(max(0, a.verify_wait))
        _r2, d2 = get_detail(a.num_iid, a.seller)
        print("[site] 回读: %s → %s" % (d2.get("productStatus"), str(d2.get("title"))[:70]))
        if (d2.get("title") or "") != a.title.strip():
            print("[site] ⚠ 回读仍是旧值——ERP 缓存延迟（pitfalls 12.3：数分钟后重查，勿判失败）")


def cmd_updown(a):
    ops = a.ops
    items = []
    for x in (a.num_iid.split(",") if a.num_iid else []):
        x = x.strip()
        if x:
            items.append({"numIid": x, "sellerId": str(a.seller), "platform": "tiktok"})
    if not items:
        sys.exit("[site] --num-iid 必填（逗号分隔）")
    body = {"list": items, "ops": ops}
    print("[site] %s %d 款：%s" % ("下架" if ops == DOWNSHELF else "上架",
                                   len(items), ",".join(i["numIid"] for i in items)))
    if a.out:
        os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
        open(a.out, "w", encoding="utf-8").write(json.dumps(body, ensure_ascii=False, indent=1))
        print("[site] body → %s" % a.out)
    if not a.save:
        print("[site] dry-run：未提交。确认后加 --save%s" % (" --yes" if ops == DOWNSHELF else ""))
        return
    if ops == DOWNSHELF and not a.yes:
        sys.exit("[site] 下架为破坏性操作，--save DOWN_SHELF 必须配 --yes 二次确认")
    # 备份先行（update-desc 同款纪律）：下架前逐品 detail 落盘，可据此回滚上架
    bk = os.path.join("erp_data", "_backup", time.strftime("%Y%m%d_%H%M") + "_before_updown")
    os.makedirs(bk, exist_ok=True)
    for i in items:
        try:
            r, _d = get_detail(i["numIid"], a.seller)
            open(os.path.join(bk, "site_detail_%s.json" % i["numIid"]), "w",
                 encoding="utf-8").write(json.dumps(r, ensure_ascii=False, indent=1))
        except SystemExit as e:
            print("[site] ⚠ 备份失败 %s: %s（继续，但回滚依据缺失）" % (i["numIid"], e))
    res = post("/item/item/itemBatchUpDownShelf", body)
    print("[site] 提交响应: %s" % json.dumps(res, ensure_ascii=False)[:300])
    if res.get("success") is False:
        sys.exit("[site] 提交被拒: %s" % res.get("errorMessage"))
    cache_key = (res.get("data") or {}).get("cacheKey") if isinstance(res.get("data"), dict) else res.get("data")
    if not cache_key:
        print("[site] ⚠ 无 cacheKey，无法轮询进度——按缓存延迟纪律，稍后用 detail 回读核验")
        return
    d = shelf_progress(str(cache_key))
    result = d.get("result") or {}
    dl = result.get("dataList") or []
    ok_n = sum(1 for x in dl if x.get("isSuccess"))
    print("[site] 进度 progress=%s 成功 %d/%d" % (d.get("progress"), ok_n, len(dl) or len(items)))
    for x in dl:
        if not x.get("isSuccess"):
            print("  ✗ %s: %s" % (x.get("numIid"), x.get("errorMessage")))
    if not dl:
        print("[site] （dataList 空 = 全成功或回执未含明细，回读核验为准）")


def cmd_update_desc(a):
    if not os.path.exists(a.text_file):
        sys.exit(f"[site] 文件不存在: {a.text_file}")
    text = open(a.text_file, encoding="utf-8").read().strip()
    if not text:
        sys.exit("[site] 描述文件为空")
    parts = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    import html
    new_desc = "".join(f"<p>{html.escape(p)}</p>" for p in parts)
    # 保留原 description 里的详情图标签（若存在），不要因为只改文本就删图
    _, d = get_detail(a.num_iid, a.seller)
    imgs = re.findall(r"<img[^>]*>", d.get("description") or "")
    if imgs:
        new_desc += "\n" + "\n".join(imgs)
    n, p = desc_stats(new_desc)
    print(f"[site] 新描述 纯文本 {n} 字符 / {p} 段 / 保留详情图 {len(imgs)} 张")
    if n < 500 or p < 2:
        print("[site] ⚠ 未达 config/image_gate.yaml 的描述质量线（≥500 字符 / ≥2 段）")

    body_d = copy.deepcopy(d)
    body_d.pop("replicatedProducts", None)          # 坑 1：否则 Missing SKU details
    body_d.pop("multiCountrySkuSalesConfig", None)
    body_d["description"] = new_desc
    body = {"sellerId": a.seller, "platform": "tiktok",
            "numIid": str(a.num_iid), "tiktokDetailInfo": body_d}
    if a.out:
        open(a.out, "w", encoding="utf-8").write(json.dumps(body, ensure_ascii=False, indent=2))
        print(f"[site] body → {a.out}")
    if not a.save:
        print("[site] dry-run：未提交。确认后加 --save")
        return
    res = post("/item/item/updatePlatformItem", body)
    print(f"[site] 保存响应: {json.dumps(res, ensure_ascii=False)[:400]}")
    time.sleep(2)
    _, after = get_detail(a.num_iid, a.seller)
    n2, p2 = desc_stats(after.get("description"))
    print(f"[site] 回读: 纯文本 {n2} 字符 / {p2} 段 | 状态 {after.get('productStatus')}")
    if n2 < 500 or p2 < 2:
        print("[site] ⚠ 立即回读未体现新描述：实测 ERP 详情有数分钟缓存延迟"
              "（#1 提交后数分钟回读到 1011 字符 / 4 段）。请稍后重跑 detail 复核；"
              "平台侧是否同步仍需回 TikTok 后台确认，不要在此刻下结论")


def cmd_update_images(a):
    """在售品主图替换（2026-11-19 新增，围裙 1→5 场景）。
    --urls 逗号分隔的公网直链（须 prepublish 同一纪律：非 aka 短链、已回读核验）。
    实测路径：ERP updatePlatformItem 换 mainImages[].uri 外链 → 平台重转存。
    已知缓存：ERP 详情数分钟才见新值（与 update-desc 同源教训），勿即时判败。"""
    urls = [u.strip() for u in a.urls.split(",") if u.strip()]
    if not urls:
        sys.exit("[site] --urls 为空")
    for u in urls:
        if not u.startswith("https://"):
            sys.exit(f"[site] 主图必须 https 直链: {u}")
        if "aka.doubaocdn.com" in u:
            sys.exit(f"[site] aka 短链平台取图必败（pitfalls 13.4）: {u}")
    _, d = get_detail(a.num_iid, a.seller)   # d 即 tiktokDetailInfo 本体（update-desc 同源）
    old = d.get("mainImages") or []
    proto = dict(old[0]) if old else {}
    new_imgs = []
    for u in urls:
        m = dict(proto)
        m["uri"] = u
        for k in ("thumbUrls", "imagesId", "id"):
            m.pop(k, None)  # 平台旧图私有字段清掉，重转存由平台侧做
        new_imgs.append(m)
    print(f"[site] 主图 {len(old)} → {len(new_imgs)} 张")
    body_d = copy.deepcopy(d)
    body_d.pop("replicatedProducts", None)          # 同 update-desc：否则 Missing SKU details
    body_d.pop("multiCountrySkuSalesConfig", None)
    body_d["mainImages"] = new_imgs
    body = {"sellerId": a.seller, "platform": "tiktok",
            "numIid": str(a.num_iid), "tiktokDetailInfo": body_d}
    if a.out:
        open(a.out, "w", encoding="utf-8").write(json.dumps(body, ensure_ascii=False, indent=2))
        print(f"[site] body → {a.out}")
    if not a.save:
        print("[site] dry-run：未提交。确认后加 --save")
        return
    res = post("/item/item/updatePlatformItem", body)
    print(f"[site] 保存响应: {json.dumps(res, ensure_ascii=False)[:400]}")
    time.sleep(3)
    _, after = get_detail(a.num_iid, a.seller)
    n2 = len(after.get("mainImages") or [])
    print(f"[site] 立即回读 mainImages={n2} 张")
    if n2 != len(new_imgs):
        print("[site] ⚠ ERP 详情缓存数分钟（update-desc 同款教训）：稍后重跑 detail 复核；"
              "平台侧以 TikTok 后台为准，不要在此刻下结论")


def logs_for_offer(offer_id, days=31):
    """从铺货日志里取该 1688 货源的所有发布记录（含 TikTok 商品 ID）。

    ⚠️ post() 返回的是**整个响应**（含 data/success），不是 data 本身。
    """
    import datetime
    end = datetime.datetime.now()
    start = end - datetime.timedelta(days=days)
    r = post("/item/distribute/queryLogs", {
        "pageNo": 1, "pageSize": 200,
        "toPlatformList": ["tiktok"], "fromPlatformList": ["1688"],
        "startTime": start.strftime("%Y-%m-%d 00:00:00"),
        "endTime": end.strftime("%Y-%m-%d %H:%M:%S")})
    rows = (r.get("data") or {}).get("list") or []
    return [x for x in rows if str(x.get("itemId")) == str(offer_id)]


def cmd_status(a):
    """判「平台侧是否在售」——logs → platformItemId → productStatus。

    退出码：0 在售(ACTIVATE) / 3 已创建但未激活(INITIAL/PENDING 等) /
            4 发布失败或无记录 / 0 且 --json 时由调用方读 JSON 判定。
    """
    hits = logs_for_offer(a.offer)
    out = {"offer_id": a.offer, "log_status": None, "tiktok_id": None,
           "product_status": None, "product_status_name": None,
           "on_sale": False, "error": "", "log_upt": None}
    if not hits:
        out["error"] = "logs 无该货源记录（未发布或超过 31 天）"
        _emit_status(a, out)
        return 4
    latest = max(hits, key=lambda x: str(x.get("uptTime") or x.get("createTime") or ""))
    ext = latest.get("extInfo") or {}
    out["log_status"] = latest.get("status")
    out["log_upt"] = latest.get("uptTime") or latest.get("createTime")
    out["tiktok_id"] = latest.get("platformItemId") or ext.get("TIKTOK_PRODUCT_ID") or None
    out["error"] = latest.get("errorMessage") or ""
    if out["log_status"] != "success":
        _emit_status(a, out)
        return 4
    if not out["tiktok_id"]:
        out["error"] = "发布成功但无 platformItemId"
        _emit_status(a, out)
        return 4
    seller = a.seller or str(latest.get("shopId") or DEFAULT_SELLER)
    try:
        _, d = get_detail(out["tiktok_id"], seller)
    except SystemExit as e:
        out["error"] = str(e)
        _emit_status(a, out)
        return 4
    out["product_status"] = d.get("productStatus")
    out["product_status_name"] = d.get("productStatusName")
    out["on_sale"] = d.get("productStatus") == "ACTIVATE"
    _emit_status(a, out)
    return 0 if out["on_sale"] else 3


def _emit_status(a, out):
    line = ("[status] offer=%s log_status=%s tiktok_id=%s product_status=%s(%s) ON_SALE=%s"
            % (out["offer_id"], out["log_status"], out["tiktok_id"],
               out["product_status"], out["product_status_name"],
               "yes" if out["on_sale"] else "no"))
    print(line)
    if out["error"]:
        print("[status] 备注: %s" % str(out["error"])[:300])
    if a.out:
        os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
        open(a.out, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=False, indent=1))
        print("[status] → %s" % a.out)


def main():
    ap = argparse.ArgumentParser(description="TikTok 站点商品（在售）客户端")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list", help="站点商品列表（只读，全平台混排）")
    p.add_argument("--platform", default="tiktok")
    p.add_argument("--page-size", type=int, default=100)
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--out")

    p = sub.add_parser("detail", help="编辑详情（只读，落盘备份）")
    p.add_argument("--num-iid", required=True)
    p.add_argument("--seller", default=DEFAULT_SELLER)
    p.add_argument("--out")

    p = sub.add_parser("log", help="编辑操作日志（只读）")
    p.add_argument("--num-iid", required=True)

    p = sub.add_parser("update-desc", help="改描述，默认 dry-run，--save 才写")
    p.add_argument("--num-iid", required=True)
    p.add_argument("--text-file", required=True, help="当地语言纯文本，空行分段")
    p.add_argument("--seller", default=DEFAULT_SELLER)
    p.add_argument("--out", help="把 body 落盘")
    p.add_argument("--save", action="store_true")

    p = sub.add_parser("update-images", help="换在售品主图，默认 dry-run，--save 才写（2026-11-19）")
    p.add_argument("--num-iid", required=True)
    p.add_argument("--urls", required=True, help="逗号分隔 https 公网直链（禁 aka 短链，先回读核验）")
    p.add_argument("--seller", default=DEFAULT_SELLER)
    p.add_argument("--out", help="把 body 落盘")
    p.add_argument("--save", action="store_true")

    p = sub.add_parser("update-title", help="改**在售品平台标题**（草稿 edit 不同步平台，2026-12-03 实证）")
    p.add_argument("--num-iid", required=True)
    p.add_argument("--title", required=True, help="当地语/英文新标题")
    p.add_argument("--seller", default=DEFAULT_SELLER)
    p.add_argument("--out", help="把 body 落盘")
    p.add_argument("--save", action="store_true")
    p.add_argument("--no-verify", dest="no_verify", action="store_true")
    p.add_argument("--verify-wait", dest="verify_wait", type=float, default=0)

    p = sub.add_parser("status", help="判平台侧是否在售（logs→platformItemId→productStatus）")
    p.add_argument("--offer", required=True, help="1688 货源 ID")
    p.add_argument("--seller", default=None, help="缺省取日志里的 shopId")
    p.add_argument("--out", help="把判定结果落盘 JSON")

    p = sub.add_parser("updown", help="批量上/下架在售品（默认 dry-run，2026-12-03 契约坐实）")
    p.add_argument("--num-iid", required=True, help="TikTok 商品 ID（逗号分隔）")
    p.add_argument("--ops", choices=[UPSHELF, DOWNSHELF], required=True)
    p.add_argument("--seller", default=DEFAULT_SELLER)
    p.add_argument("--out", help="把 body 落盘")
    p.add_argument("--save", action="store_true", help="真正提交")
    p.add_argument("--yes", action="store_true", help="下架二次确认（DOWN_SHELF + --save 必需）")

    a = ap.parse_args()
    if a.cmd == "status":
        sys.exit(cmd_status(a))
    {"list": cmd_list, "detail": cmd_detail, "log": cmd_log,
     "update-desc": cmd_update_desc, "update-images": cmd_update_images,
     "update-title": cmd_update_title, "updown": cmd_updown}[a.cmd](a)


if __name__ == "__main__":
    main()
