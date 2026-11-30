#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""recovery_tools.py — 确定性修复工具白名单（企业级改造 P3，2026-11-30）

铁律（任务书 §4.4）：
  - 这里只有**纯函数**：吃 v2 商品字典（deepcopy 后返回新字典），吐 {ok, changed,
    reason}；不知道 ERP、不认识 LLM、不读写网络。
  - 白名单封闭：OPS 之外的操作一律不存在。LLM/Planner 只能引用本表操作名，
    永远拿不到"生成代码再执行"的通道。
  - 每个操作的语义门槛写死，**达不到就拒绝修复并说明原因**，绝不"大概改一下"：
      * translate_attr_cjk  只认唯一、已审核映射（i18n 全值命中，或 ms_terms
                            成分词替换后无中文残留）；任何歧义/残留 → 整字段放弃
      * shorten_overlong_value 只认词表短值或纯尺寸规格保形；语义可能变化 → 放弃
      * fill_weight/dims  只吃白名单可信证据源；禁止品类均值/AI 猜测（场景 C）
      * dedupe/cap        纯数学确定性变换，可完全回验
  - 修复必须可复现：操作只依赖 (输入字典, 词表/证据, 本文件常量)。

词表唯一出处：config/i18n（i18n.py）与 config/i18n/ms_terms.csv（ms_terms.py）——
与 precheck/batch_listing 同源 import，杜绝口径漂移（D3 教训的同一哲学）。
"""
import copy
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import i18n          # noqa: E402  全值译名表（唯一出处）
import ms_terms      # noqa: E402  MY 成分词表（唯一出处）
from recovery_diagnose import (SKU_VALUE_MAX_LEN, STOCK_MAX,  # noqa: E402 阈值同源
                               WEIGHT_KG_RANGE, DIMS_CM_RANGE, _CJK)

# 补重量/尺寸可接受的证据源（任务书：只有采集源/ERP/可信业务数据中的真实值）
TRUSTED_EVIDENCE_SOURCES = ("detail_param_table", "supplier_written_confirm",
                            "package_image_ocr", "erp_weight_record")

_SIZE_RE = re.compile(r"^\s*(\d{1,3})\s*[x×*]\s*(\d{1,3})\s*[x×*]\s*(\d{1,3})\s*(cm|mm)?\s*$",
                      re.I)


# ─────────────────────────── 词表翻译（严格） ───────────────────────────

def strict_translate(site, value):
    """一个中文值的确定性译文；不可靠返回 None（→ 转人工），绝不编造。

    命中路径（按序）：
      1. i18n 全值精确命中（人工审核过的整条词条）
      2. MY 站 ms_terms 成分替换：形状/颜色词逐个替换，替换后仍含中文 → 放弃
      3. 纯 ASCII 且 ≤上限 → 原样
    """
    v = str(value or "").strip()
    if not v:
        return None
    if not _CJK.search(v):
        return v if len(v) <= SKU_VALUE_MAX_LEN else None
    hit = i18n.get(site, "spec", src=v)
    if hit and not _CJK.search(hit) and len(hit) <= SKU_VALUE_MAX_LEN:
        return hit
    if str(site or "").upper() == "MY":
        shapes, colors, _attrs = ms_terms.load_terms()
        s = v
        n_replaced = 0
        for zh, ms in shapes:            # 长词优先（load_terms 已排序）
            if zh in s:
                s = s.replace(zh, " %s " % ms)
                n_replaced += 1
        for zh, ms in colors.items():
            if zh in s:
                s = s.replace(zh, " %s " % ms)
                n_replaced += 1
        if n_replaced and not _CJK.search(s):
            out = re.sub(r"\s+", " ", s).strip()
            if out and len(out) <= SKU_VALUE_MAX_LEN:
                return out
    return None


def translate_attr_name(site, name):
    """维度名映射（ERP 不译属性名）。attr 词表命中且无中文才返回，否则 None。"""
    n = str(name or "").strip()
    if not n or not _CJK.search(n):
        return n or None
    hit = i18n.get(site, "attr", src=n)
    if hit and not _CJK.search(hit):
        return hit
    if str(site or "").upper() == "MY":
        _s, _c, attrs = ms_terms.load_terms()
        h2 = attrs.get(n)
        if h2 and not _CJK.search(h2):
            return h2
    return None


# ─────────────────────────── 操作实现（输入 v2 → 新 v2） ───────────────────────────
# 统一返回：{"op":..., "ok":bool, "changed":[{path,before,after}], "reason":str}

def _res(op, changed, reason=""):
    return {"op": op, "ok": bool(changed), "changed": changed, "reason": reason}


def op_translate_attr_cjk(v2, ctx):
    """两阶段：先全量计算映射，任一字段映射不了 → 整体放弃（原子性）。"""
    site = ctx.get("site") or "MY"
    plans, blocked = [], []

    def plan_val(container, fld, path):
        val = str(container.get(fld) or "")
        if not _CJK.search(val):
            return
        out = strict_translate(site, val)
        if out is None:
            blocked.append("%s=%s（词表无唯一映射，转人工）" % (path, val[:40]))
        elif out != val:
            plans.append((lambda: container.__setitem__(fld, out),
                          {"path": path, "before": val, "after": out}))

    for i, sku in enumerate(v2.get("skus") or []):
        for j, at in enumerate(sku.get("sales_attributes") or []):
            nm = str(at.get("name") or "")
            p = "skus[%d].sales_attributes[%d].name" % (i, j)
            if _CJK.search(nm):
                mapped = translate_attr_name(site, nm)
                if mapped and not _CJK.search(mapped):
                    plans.append((lambda m=mapped, a=at: a.__setitem__("name", m),
                                  {"path": p, "before": nm, "after": mapped}))
                else:
                    blocked.append("%s=%s（维度名无审核映射）" % (p, nm))
            if at.get("value_name"):
                plan_val(at, "value_name",
                         "skus[%d].sales_attributes[%d].value_name" % (i, j))
        if sku.get("seller_sku") and _CJK.search(str(sku["seller_sku"])):
            p = "skus[%d].seller_sku" % i
            mapped = i18n.get(site, "spec", src=str(sku["seller_sku"]))
            # 货号必须有审核映射表命中（sku_code_map 同源），无命中不猜
            if mapped and not _CJK.search(mapped):
                plans.append((lambda m=mapped, s=sku: s.__setitem__("seller_sku", m),
                              {"path": p, "before": sku["seller_sku"], "after": mapped}))
            else:
                blocked.append("%s（汉字货号无码表映射）" % p)
    for i, pa in enumerate(v2.get("product_attributes") or []):
        for j, v in enumerate(pa.get("values") or []):
            if v.get("name"):
                plan_val(v, "name",
                         "product_attributes[%d].values[%d].name" % (i, j))
    if blocked:
        return _res("translate_attr_cjk", [],
                    "存在无法唯一映射的中文字段，整体放弃自动修复（禁止机翻凑数）：%s"
                    % "; ".join(blocked[:4]))
    if not plans:
        return _res("translate_attr_cjk", [], "未发现需要翻译的中文字段")
    for setter, _meta in plans:
        setter()
    return _res("translate_attr_cjk", [m for _s, m in plans])


def op_shorten_overlong_value(v2, ctx):
    """只处理「词表短值可替换」或「纯尺寸规格保形」两类；其他一律整体放弃。"""
    plans, blocked = [], []
    for i, sku in enumerate(v2.get("skus") or []):
        for j, at in enumerate(sku.get("sales_attributes") or []):
            vn = str(at.get("value_name") or "")
            if len(vn) <= SKU_VALUE_MAX_LEN:
                continue
            p = "skus[%d].sales_attributes[%d].value_name" % (i, j)
            hit = i18n.get(ctx.get("site") or "MY", "spec", src=vn)
            if hit and 0 < len(hit) <= SKU_VALUE_MAX_LEN:
                plans.append((lambda h=hit, a=at: a.__setitem__("value_name", h),
                              {"path": p, "before": vn[:60], "after": hit}))
                continue
            if not _CJK.search(vn):
                m = _SIZE_RE.match(vn)
                if m:  # 纯尺寸 → 保形标准化（不删信息，仅规范化写法）
                    std = "%sx%sx%s%s" % (m.group(1), m.group(2), m.group(3),
                                          (m.group(4) or "cm").lower())
                    if std != vn:
                        plans.append((lambda s=std, a=at: a.__setitem__("value_name", s),
                                      {"path": p, "before": vn, "after": std}))
                    continue
            blocked.append(p)
    if blocked:
        return _res("shorten_overlong_value", [],
                    "截断可能改变商品语义（%s），转人工定稿" % ", ".join(blocked[:3]))
    if not plans:
        return _res("shorten_overlong_value", [], "无超长值")
    for setter, _meta in plans:
        setter()
    return _res("shorten_overlong_value", [m for _s, m in plans])


def _suffix_unique(vals, base_i, max_len=SKU_VALUE_MAX_LEN, fmt=" %s"):
    """D7 教训代码化：后缀必须预留位置——(t[:max_len-2]+sfx)[:max_len]。"""
    import string
    cur = vals[base_i]
    for c in string.ascii_uppercase:
        cand = (cur[:max_len - 2] + fmt % c)[:max_len]
        if cand not in vals:
            return cand
    return None


def op_dedupe_attr_values(v2, ctx):
    """两阶段：先在值集合上模拟加后缀，全部可解才提交；任一撞车 → 整体不动。"""
    plans = []
    by_name = {}
    for i, sku in enumerate(v2.get("skus") or []):
        for at in (sku.get("sales_attributes") or []):
            by_name.setdefault(at.get("name"), []).append(
                (str(at.get("value_name") or ""), at))
    for name, entries in by_name.items():
        vals = [e[0] for e in entries]
        kept = set()  # 最小改动语义：首个原值保留，后续加后缀（与 seller_sku -2/-3 一致）
        for i, (v, at) in enumerate(entries):
            if vals.count(v) <= 1:
                continue
            if v not in kept:
                kept.add(v)
                continue
            new = _suffix_unique(vals, i)
            if not new:
                return _res("dedupe_attr_values", [],
                            "维度「%s」重复值加后缀仍会撞车，转人工" % name)
            vals[i] = new
            plans.append((lambda n=new, a=at: a.__setitem__("value_name", n),
                          {"path": "skus[].sales_attributes(name=%s)" % name,
                           "before": v, "after": new}))
    if not plans:
        return _res("dedupe_attr_values", [], "无重复属性值")
    for setter, _meta in plans:
        setter()
    return _res("dedupe_attr_values", [m for _s, m in plans])


def op_dedupe_seller_sku(v2, ctx):
    """首个保留原值，后续 -2/-3；全部可解才提交（两阶段）。"""
    skus = v2.get("skus") or []
    codes = [str(s.get("seller_sku") or "") for s in skus]
    plans = []
    for i, code in enumerate(codes):
        if not code or codes.count(code) <= 1:
            continue
        seq = codes[:i].count(code)
        if seq == 0:
            continue
        new = "%s-%d" % (code[:36], seq + 1)
        while codes.count(new) > 0:
            new += "x"
        codes[i] = new
        plans.append((lambda n=new, s=skus[i]: s.__setitem__("seller_sku", n),
                      {"path": "skus[%d].seller_sku" % i,
                       "before": code, "after": new}))
    if not plans:
        return _res("dedupe_seller_sku", [], "货号无重复")
    nonempty = [c for c in codes if c]
    if len(set(nonempty)) != len(nonempty):
        return _res("dedupe_seller_sku", [], "后缀去重仍冲突，转人工")
    for setter, _meta in plans:
        setter()
    return _res("dedupe_seller_sku", [m for _s, m in plans])


def op_cap_stock(v2, ctx):
    cap = int((ctx.get("policy") or {}).get("stock_cap", STOCK_MAX))
    fallback = int((ctx.get("policy") or {}).get("stock_default", 1000))
    changed = []
    for i, sku in enumerate(v2.get("skus") or []):
        for inv in (sku.get("inventory") or []):
            try:
                q = int(inv.get("quantity", 0))
            except (TypeError, ValueError):
                q = -1
            if q < 0 or q > cap:
                changed.append({"path": "skus[%d].inventory.quantity" % i,
                                "before": inv.get("quantity"), "after": fallback})
                inv["quantity"] = fallback
    if not changed:
        return _res("cap_stock", [], "库存均在上限内")
    return _res("cap_stock", changed)


def _weight_from_evidence(evidence):
    if not isinstance(evidence, dict):
        return None, "无可信重量证据源"
    w = evidence.get("weight") or {}
    src = w.get("source")
    if src not in TRUSTED_EVIDENCE_SOURCES:
        return None, "证据源 %r 不在白名单 %s" % (src, TRUSTED_EVIDENCE_SOURCES)
    unit = str(w.get("unit") or "").lower()
    if unit not in ("g", "kg"):
        return None, "证据缺 unit=g|kg——单位不明即值域不可判，禁止猜"
    try:
        val = float(w.get("value"))
    except (TypeError, ValueError):
        return None, "证据值非法"
    kg = val / 1000.0 if unit == "g" else val
    lo, hi = WEIGHT_KG_RANGE
    if not (lo <= kg <= hi):
        return None, "重量 %s%s 超出轻小件业务值域" % (val, unit)
    return kg, ""


def op_fill_weight_from_evidence(v2, ctx):
    pw = v2.get("package_weight")
    cur = None
    if isinstance(pw, dict):
        try:
            cur = float(pw.get("value"))
        except (TypeError, ValueError):
            cur = None
    if cur:
        return _res("fill_weight_from_evidence", [], "已有重量，不覆盖")
    val, why = _weight_from_evidence(ctx.get("evidence"))
    if val is None:
        return _res("fill_weight_from_evidence", [], why + "（场景 C：禁止猜测，转人工）")
    unit = (pw or {}).get("unit", "KILOGRAM")
    new = {"unit": unit, "value": str(round(val, 3))}
    v2["package_weight"] = new
    return _res("fill_weight_from_evidence",
                [{"path": "package_weight", "before": pw, "after": new}])


def op_fill_dims_from_evidence(v2, ctx):
    pd = v2.get("package_dimensions")
    if isinstance(pd, dict) and all(pd.get(k) for k in ("length", "width", "height")):
        return _res("fill_dims_from_evidence", [], "已有尺寸，不覆盖")
    ev = (ctx.get("evidence") or {}).get("dims") or {}
    src = ev.get("source")
    if src not in TRUSTED_EVIDENCE_SOURCES:
        return _res("fill_dims_from_evidence", [],
                    "尺寸证据源 %r 不在白名单（禁止默认 10x10x10，场景 C 同理）" % src)
    lo, hi = DIMS_CM_RANGE
    dims = {}
    for k in ("length", "width", "height"):
        try:
            v = float(ev.get("value", {}).get(k))
        except (TypeError, ValueError, AttributeError):
            return _res("fill_dims_from_evidence", [], "尺寸证据缺 %s" % k)
        if not (lo <= v <= hi):
            return _res("fill_dims_from_evidence", [], "尺寸 %s=%s 超出 %s-%s cm" % (k, v, lo, hi))
        dims[k] = v
    dims["unit"] = "CENTIMETER"
    v2["package_dimensions"] = dims
    return _res("fill_dims_from_evidence",
                [{"path": "package_dimensions", "before": pd, "after": dims}])


def op_dedupe_variant_attr(v2, ctx):
    """[12052550] 结构不一致：删除属性集合与多数派不同的 SKU 之外的猜测——
    本操作只做「全 SKU 属性名补齐为并集、缺失维度补 OTHER 值」这一确定变形；
    结构语义变化大，默认不放进白名单（planner 不会选它，保留给显式人工场景）。"""
    return _res("dedupe_variant_attr", [], "结构对齐需要商品语义判断，永久转人工（LEVEL 1）")


OPS = {
    "translate_attr_cjk": op_translate_attr_cjk,
    "shorten_overlong_value": op_shorten_overlong_value,
    "dedupe_attr_values": op_dedupe_attr_values,
    "dedupe_seller_sku": op_dedupe_seller_sku,
    "cap_stock": op_cap_stock,
    "fill_weight_from_evidence": op_fill_weight_from_evidence,
    "fill_dims_from_evidence": op_fill_dims_from_evidence,
}


# ─────────────────────────── 修复后确定性质检 ───────────────────────────

def recheck(v2, site="MY", market_rules=None):
    """修复后的字段级校验（Executor 必经；与诊断同一套阈值，同源 import）。
    返回 violations 列表；空 = 通过。不调 ERP。"""
    v = []
    for i, sku in enumerate(v2.get("skus") or []):
        for j, at in enumerate(sku.get("sales_attributes") or []):
            p = "skus[%d].sales_attributes[%d]" % (i, j)
            for fld in ("name", "value_name"):
                val = str(at.get(fld) or "")
                if _CJK.search(val):
                    v.append({"code": "CJK_RESIDUE", "path": p + "." + fld,
                              "detail": val[:40]})
            vn = str(at.get("value_name") or "")
            if len(vn) > SKU_VALUE_MAX_LEN:
                v.append({"code": "VALUE_OVERLONG", "path": p + ".value_name",
                          "detail": str(len(vn))})
    names = {}
    for sku in v2.get("skus") or []:
        for at in (sku.get("sales_attributes") or []):
            names.setdefault(at.get("name"), []).append(str(at.get("value_name") or ""))
    for nm, vals in names.items():
        dup = {x for x in vals if vals.count(x) > 1}
        for d in dup:
            v.append({"code": "DUP_VALUE", "path": "sales_attributes(%s)" % nm,
                      "detail": d[:40]})
    codes = [str(s.get("seller_sku") or "") for s in (v2.get("skus") or [])
             if s.get("seller_sku")]
    for d in {c for c in codes if codes.count(c) > 1}:
        v.append({"code": "DUP_SELLER_SKU", "path": "skus[].seller_sku", "detail": d})
    for i, sku in enumerate(v2.get("skus") or []):
        for inv in (sku.get("inventory") or []):
            try:
                if int(inv.get("quantity", 0)) > STOCK_MAX:
                    v.append({"code": "STOCK_OVER", "path": "skus[%d].inventory" % i,
                              "detail": str(inv.get("quantity"))})
            except (TypeError, ValueError):
                v.append({"code": "STOCK_INVALID", "path": "skus[%d].inventory" % i,
                          "detail": str(inv.get("quantity"))})
    pw = v2.get("package_weight")
    ok_w = False
    if isinstance(pw, dict):
        try:
            ok_w = float(pw.get("value") or 0) > 0
        except (TypeError, ValueError):
            ok_w = False
    if not ok_w:
        v.append({"code": "WEIGHT_MISSING", "path": "package_weight",
                  "detail": json.dumps(pw, ensure_ascii=False)[:60]})
    pd = v2.get("package_dimensions")
    if not (isinstance(pd, dict) and all(pd.get(k) for k in ("length", "width", "height"))):
        v.append({"code": "DIMS_MISSING", "path": "package_dimensions", "detail": ""})
    if not str(v2.get("description") or "").strip():
        v.append({"code": "DESC_EMPTY", "path": "description", "detail": ""})
    return v


def apply_ops(v2, ops, ctx):
    """按序应用操作（每个操作在上一轮结果上继续）。返回 (new_v2, results)。
    任一操作未生效（拒绝）不中断其余——Executor 按 results 汇报。"""
    cur = copy.deepcopy(v2)
    results = []
    for op_name in ops:
        fn = OPS.get(op_name)
        if fn is None:
            results.append({"op": op_name, "ok": False, "changed": [],
                            "reason": "操作不在白名单（禁止执行未知操作）"})
            continue
        try:
            r = fn(cur, ctx)
        except Exception as e:  # 修复函数缺陷也必须变成拒绝而不是半写状态
            r = {"op": op_name, "ok": False, "changed": [],
                 "reason": "操作异常（视为拒绝，不回滚半成品）：%s: %s" % (type(e).__name__, e)}
        results.append(r)
    return cur, results
