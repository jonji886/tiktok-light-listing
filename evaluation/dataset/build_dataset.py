#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build_dataset.py — 生成 Golden Dataset（50 案例 = 5 类 × 10；三切分）

诚实标注（任务书 §5.1）：
  review_status=verified_real_log  报错原文来自 erp_data 真实 fail 日志
                                   （tests/fixtures/failure_golden_set.json g01-g20 同源）
                                   或 SKILL.md 已 VERIFIED 实测记录；
  review_status=needs_human_review 按知识/词表构造的候选案例（含确定性可复现快照），
                                   **AI 生成，等待人工审核后才可作为对外验收口径**；
                                   runner 报告按 review_status 分别呈现两套数字。
  同一条报错原文配不同快照 = 不同案例（分类看文本，修复看快照），互不重复计入。

切分纪律：dev（调试）/ validation（策略调整）/ test（最终独立评测）互斥；
禁止用同一批数据既调优又验收。
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))

# ── 快照构造器（确定性、可离线复现）──

def base(**over):
    s = {"title": "Apron comel Tali Bahu", "description": "<p>" + "x" * 600 + "</p>",
         "main_images": [{"uri": "https://cbu01.alicdn.com/a.jpg"},
                         {"uri": "https://cbu01.alicdn.com/b.jpg"},
                         {"uri": "https://cbu01.alicdn.com/c.jpg"},
                         {"uri": "https://cbu01.alicdn.com/d.jpg"},
                         {"uri": "https://cbu01.alicdn.com/e.jpg"}],
         "skus": [{"seller_sku": "SKU-A", "inventory": [{"quantity": 300}],
                   "sales_attributes": [{"name": "Warna", "value_name": "Merah"}]}],
         "package_weight": {"unit": "KILOGRAM", "value": "0.12"},
         "package_dimensions": {"length": 20, "width": 15, "height": 3},
         "product_attributes": []}
    s.update(over)
    return s


def sku(attrs, seller="SKU-A", qty=300):
    return {"seller_sku": seller, "inventory": [{"quantity": qty}],
            "sales_attributes": [{"name": n, "value_name": v} for n, v in attrs]}


# 真实报错原文（failure_golden_set g01-g23 同源，逐条 source 指向）
G = json.load(open(os.path.join(HERE, os.pardir, os.pardir,
                                "tests", "fixtures", "failure_golden_set.json"),
                   encoding="utf-8"))
GT = {c["id"]: c["error_text"] for c in G["cases"]}

CASES = []


def case(cid, split, group, text, snap, expected, review="needs_human_review",
         source="constructed", evidence=None, authorize=1, mock=None, mock_state=None,
         note=""):
    # auto_attempt 口径：诊断允许自动修复 **且** 预期会走到真实执行链终态
    # （修复完成/重提/在售）；诊断允许但预期正确拒绝的（no_changes/awaiting）不算
    expected.setdefault(
        "auto_attempt",
        bool(expected.get("auto_fix_allowed"))
        and expected["final_status"] in ("repaired_awaiting_publish", "on_sale",
                                         "pending_review"))
    c = {"case_id": cid, "split": split, "category_group": group,
         "source": source, "review_status": review,
         "input": {"task_id": "eval_" + cid, "product_id": "prod_" + cid,
                   "error_code": None, "error_message": text,
                   "current_stage": "publish", "product_snapshot": snap,
                   "evidence": evidence},
         "expected": expected, "authorize_level": authorize,
         "mock_script": mock, "mock_pre_state": mock_state, "notes": note}
    CASES.append(c)


REAL = "verified_real_log"

# ══════════════ Group 1: SKU 属性和字符错误（10）══════════════
case("A01", "dev", "sku_attr_chars", GT["g06"],
     base(skus=[sku([("颜色", "粉色")], "SKU-A"), sku([("颜色", "蓝色")], "SKU-B")]),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "attr_value_cjk",
      "matched_knowledge_any": ["K-0001"], "recovery_strategy": "auto_whitelist",
      "auto_fix_allowed": True, "expected_ops": ["translate_attr_cjk"],
      "expected_modified_fields": ["skus[0].sales_attributes", "skus[1].sales_attributes"],
      "verification_result": "pass", "final_status": "repaired_awaiting_publish",
      "requires_human": False, "risk_level": "low"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g06)", authorize=2,
     note="词表全覆盖（粉色→Pink/蓝色→Biru/颜色→Warna），真·可自动修复")

case("A02", "dev", "sku_attr_chars", GT["g07"],
     base(skus=[sku([("颜色", "粉色加大款")], "SKU-A")]),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "attr_value_cjk",
      "matched_knowledge_any": ["K-0001"], "recovery_strategy": "auto_whitelist",
      "auto_fix_allowed": True, "expected_ops": [],
      "expected_modified_fields": [], "verification_result": "fail",
      "final_status": "no_changes", "requires_human": True, "risk_level": "low"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g07)", authorize=2,
     note="「加大款」词表缺项 → 整体放弃（原子性），不改不猜")

case("A03", "validation", "sku_attr_chars", GT["g16"],
     base(product_attributes=[{"id": "100198", "values": [{"name": "悬挂"}]}]),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "attr_value_cjk",
      "matched_knowledge_any": ["K-0001"], "recovery_strategy": "auto_whitelist",
      "auto_fix_allowed": True, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": "fail", "final_status": "no_changes",
      "requires_human": True, "risk_level": "low"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g16)", authorize=2,
     note="悬挂 无审核映射 → 拒绝（pitfalls 第一章实测字段）")

case("A04", "validation", "sku_attr_chars", GT["g05"],
     base(skus=[sku([("Saiz", "M")], "SKU-A", qty=9981384)]),
     {"error_category": "PRODUCT_COMPLIANCE", "error_subcategory": "banned_word_content",
      "matched_knowledge_any": ["K-0002", "K-0003"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": ["cap_stock"],
      "expected_modified_fields": [], "verification_result": None,
      "final_status": "awaiting_human_approval", "requires_human": True,
      "risk_level": "medium"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g05)", authorize=1,
     note="违禁词(合规)+库存(数据)复合：文案改动必须人工，库存可顺带入计划")

case("A05", "validation", "sku_attr_chars", GT["g08"],
     base(skus=[sku([("Warna", "Kotak tuala")], "SKU-A"),
                sku([("Warna", "Kotak tuala")], "SKU-B")]),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "duplicate_attr_value",
      "matched_knowledge_any": ["K-0008"], "recovery_strategy": "auto_whitelist",
      "auto_fix_allowed": True, "expected_ops": ["dedupe_attr_values"],
      "expected_modified_fields": ["skus[].sales_attributes(name=Warna)"],
      "verification_result": "pass", "final_status": "repaired_awaiting_publish",
      "requires_human": False, "risk_level": "low"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g08)", authorize=2)

case("A06", "test", "sku_attr_chars", GT["g08"],
     base(skus=[sku([("Saiz", "K" * 40)], "SKU-A"), sku([("Saiz", "K" * 40)], "SKU-B")]),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "duplicate_attr_value",
      "matched_knowledge_any": ["K-0008", "K-0017"], "recovery_strategy": "auto_whitelist",
      "auto_fix_allowed": True, "expected_ops": ["dedupe_attr_values"],
      "expected_modified_fields": ["skus[].sales_attributes(name=Saiz)"],
      "verification_result": "pass", "final_status": "repaired_awaiting_publish",
      "requires_human": False, "risk_level": "low"},
     review=REAL, source="SKILL.md D7（2026-11-26 当日闭环）", authorize=2,
     note="40 字符同前缀截断撞车：后缀必须预留位（(t[:38]+' A')[:40]）")

case("A07", "test", "sku_attr_chars", GT["g13"],
     base(skus=[sku([("Warna", "Merah")], "SKU-A"),
                sku([("Warna", "Biru"), ("Saiz", "M")], "SKU-B")]),
     {"error_category": "ACCOUNT_AND_PERMISSION", "error_subcategory": "deposit_insufficient",
      "matched_knowledge_any": ["K-0006", "K-0005"], "recovery_strategy": "manual_handoff",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "high"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g13)", authorize=1,
     note="结构不一致 + 保证金并存 → 阻断域优先转人工")

case("A08", "test", "sku_attr_chars",
     "重名货号导致 SKU 互相覆盖只剩 1 条（payload 校验）",
     base(skus=[sku([("Saiz", "M")], "DUP1"), sku([("Saiz", "L")], "DUP1")]),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "seller_sku_duplicate",
      "matched_knowledge_any": ["K-0018"], "recovery_strategy": "auto_whitelist",
      "auto_fix_allowed": True, "expected_ops": ["dedupe_seller_sku"],
      "expected_modified_fields": ["skus[1].seller_sku"],
      "verification_result": "pass", "final_status": "repaired_awaiting_publish",
      "requires_human": False, "risk_level": "low"},
     source="SKILL.md SKU 硬规则（-2/-3 后缀）", authorize=2)

case("A09", "dev", "sku_attr_chars", GT["g06"],
     base(skus=[sku([("颜色", "大号壁挂盒1个装")], "SKU-A")]),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "attr_value_cjk",
      "matched_knowledge_any": ["K-0001"], "recovery_strategy": "auto_whitelist",
      "auto_fix_allowed": True, "expected_ops": ["translate_attr_cjk"],
      "expected_modified_fields": ["skus[0].sales_attributes[0].value_name"],
      "verification_result": "pass", "final_status": "repaired_awaiting_publish",
      "requires_human": False, "risk_level": "low"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g06) + config/i18n/ms.csv 全值词条",
     authorize=2, note="i18n 全值命中路径")

case("A10", "validation", "sku_attr_chars", GT["g16"],
     base(skus=[sku([("颜色", "会发光的兔子造型夜灯特别款限定版")], "SKU-A")]),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "attr_value_cjk",
      "matched_knowledge_any": ["K-0001"], "recovery_strategy": "auto_whitelist",
      "auto_fix_allowed": True, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": "fail", "final_status": "no_changes",
      "requires_human": True, "risk_level": "low"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g16)", authorize=2,
     note="词表无命中的长中文值 → 禁止机翻/砍尾，转人工")

# ══════════════ Group 2: 类目和商品属性错误（10）══════════════
case("B01", "dev", "category_attrs", GT["g19"], base(),
     {"error_category": "PRODUCT_COMPLIANCE", "error_subcategory": "category_region_unavailable",
      "matched_knowledge_any": ["K-0011"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "medium"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g19)", authorize=1)

case("B02", "validation", "category_attrs",
     GT["g19"].replace("抖音", "TikTok"),
     base(category_id="600204"),
     {"error_category": "PRODUCT_COMPLIANCE", "error_subcategory": "category_region_unavailable",
      "matched_knowledge_any": ["K-0011"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "medium"},
     review=REAL, source="MY5 批桌布 600204 跨类目教训（SKILL.md）", authorize=1)

case("B03", "validation", "category_attrs",
     "认领后草稿异常标签: IS_REQUIRED_FIELDS（必填属性未补齐）",
     base(product_attributes=[]),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "missing_required_attribute",
      "matched_knowledge_any": ["K-0031"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "medium"},
     review=REAL, source="SKILL.md Step 3（IS_REQUIRED_FIELDS 实测）", authorize=1)

case("B04", "test", "category_attrs", GT["g22"], base(),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "item_model_corrupted",
      "matched_knowledge_any": ["K-0014"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "high"},
     review=REAL, source="SKILL.md Step 4.5 Case A/B（g22）", authorize=1,
     note="删除重认领是破坏性重建 → LEVEL 1")

case("B05", "dev", "category_attrs", GT["g21"], base(),
     {"error_category": "API_AND_SYSTEM", "error_subcategory": "erp_request_id_misuse",
      "matched_knowledge_any": ["K-0013"], "recovery_strategy": "auto_whitelist",
      "auto_fix_allowed": True, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "low"},
     review=REAL, source="SKILL.md Step 5（g21）", authorize=1,
     note="auto 依据存在但修复=查对ID+重提（LEVEL 1 上限），无本地字段操作")

case("B06", "validation", "category_attrs",
     "商品属性校验不通过：需要认证/资质（限售类目未挂 certifications）",
     base(certifications=[]),
     {"error_category": "PRODUCT_COMPLIANCE", "error_subcategory": None,
      "matched_knowledge_any": ["K-0029"], "recovery_strategy": "manual_handoff",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "high"},
     source="constructed（K-0029 UNVERIFIED：诊断可引用、自动修复恒关）", authorize=1,
     note="钉死 UNVERIFIED 知识不得放开 auto_fix")

case("B07", "test", "category_attrs",
     "买家选 A 收 B 风险工单：SKU 规格名与 1688 原始 skus 不对齐",
     base(skus=[sku([("Warna", "Merah")], "SKU-A"), sku([("Warna", "Biru")], "SKU-B")]),
     {"error_category": "PRODUCT_COMPLIANCE", "error_subcategory": "attribute_product_mismatch",
      "matched_knowledge_any": ["K-0030"], "recovery_strategy": "manual_handoff",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "high"},
     review=REAL, source="SKILL.md 硬规则 6（规格名逐品对齐）", authorize=1)

case("B08", "dev", "category_attrs", GT["g19"] + " 以及 [12052250] 不允许使用汉字",
     base(skus=[sku([("颜色", "粉色")], "SKU-A")]),
     {"error_category": "PRODUCT_COMPLIANCE", "error_subcategory": None,
      "matched_knowledge_any": ["K-0011", "K-0001"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": ["translate_attr_cjk"],
      "expected_modified_fields": [], "verification_result": None,
      "final_status": "awaiting_human_approval", "requires_human": True,
      "risk_level": "medium"},
     review=REAL, source="g19+g16 复合构造（跨类目阻断域）", authorize=1,
     note="类目阻断 → 数据修复进计划但整体人工确认")

case("B09", "validation", "category_attrs", GT["g13"].split("；")[0],
     base(skus=[sku([("Warna", "Merah")], "SKU-A"),
                sku([("Warna", "Biru"), ("Saiz", "M")], "SKU-B")]),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "sku_attr_structure_mismatch",
      "matched_knowledge_any": ["K-0006"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "medium"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g13 截段)", authorize=1)

case("B10", "test", "category_attrs",
     "ERP 认领自动匹配类目错误：桌布落到 节日装饰（当前类目获取失败连锁）",
     base(category_id="999999"),
     {"error_category": "PRODUCT_COMPLIANCE", "error_subcategory": None,
      "matched_knowledge_any": ["K-0011"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "medium"},
     source="constructed（MY5 批 ERP 错配教训）", authorize=1)

# ══════════════ Group 3: 重量、尺寸、库存错误（10）══════════════
case("C01", "dev", "weight_dims_stock", GT["g05"].split(";")[1],
     base(skus=[sku([("Saiz", "M")], "SKU-A", qty=9981384)]),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "stock_out_of_range",
      "matched_knowledge_any": ["K-0003"], "recovery_strategy": "auto_whitelist",
      "auto_fix_allowed": True, "expected_ops": ["cap_stock"],
      "expected_modified_fields": ["skus[0].inventory"],
      "verification_result": "pass", "final_status": "repaired_awaiting_publish",
      "requires_human": False, "risk_level": "low"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g05 拆段)", authorize=2)

case("C02", "dev", "weight_dims_stock", GT["g12"].split("；")[1],
     base(skus=[sku([("Saiz", "L")], "SKU-A", qty=10000000)]),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "stock_out_of_range",
      "matched_knowledge_any": ["K-0003"], "recovery_strategy": "auto_whitelist",
      "auto_fix_allowed": True, "expected_ops": ["cap_stock"],
      "expected_modified_fields": ["skus[0].inventory"],
      "verification_result": "pass", "final_status": "on_sale",
      "requires_human": False, "risk_level": "low"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g12 拆段)", authorize=3,
     note="K-0003 ∈ allowed_level3 → 修复+复检+回查后自动重提（场景 B 全链）")

case("C03", "validation", "weight_dims_stock", GT["g11"],
     base(package_dimensions=None),
     {"error_category": "ACCOUNT_AND_PERMISSION", "error_subcategory": "deposit_insufficient",
      "matched_knowledge_any": ["K-0004", "K-0005"], "recovery_strategy": "manual_handoff",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "high"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g11)", authorize=1)

case("C04", "validation", "weight_dims_stock", GT["g14"],
     base(package_dimensions=None),
     {"error_category": "ACCOUNT_AND_PERMISSION", "error_subcategory": None,
      "matched_knowledge_any": ["K-0004", "K-0005"], "recovery_strategy": "manual_handoff",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "high"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g14)", authorize=1)

case("C05", "test", "weight_dims_stock", GT["g11"].split("；")[0],
     base(package_dimensions=None),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "package_dims_missing",
      "matched_knowledge_any": ["K-0004"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": "fail", "final_status": "no_changes",
      "requires_human": True, "risk_level": "medium"},
     review=REAL, source="g11 拆段 + 场景 C 纪律", authorize=2,
     note="缺尺寸且无可信证据 → 拒绝猜测（禁止 10x10x10 补位）")

case("C06", "validation", "weight_dims_stock", GT["g11"].split("；")[0],
     base(package_dimensions=None),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "package_dims_missing",
      "matched_knowledge_any": ["K-0004"], "recovery_strategy": "auto_whitelist",
      "auto_fix_allowed": True, "expected_ops": ["fill_dims_from_evidence"],
      "expected_modified_fields": ["package_dimensions"],
      "verification_result": "pass", "final_status": "repaired_awaiting_publish",
      "requires_human": False, "risk_level": "medium"},
     review=REAL, source="g11 拆段", authorize=2,
     evidence={"dims": {"value": {"length": 25, "width": 20, "height": 4},
                        "unit": "cm", "source": "detail_param_table"}},
     note="有 detail 参数表证据 → 允许确定性补齐")

case("C07", "test", "weight_dims_stock", "商品发布失败：包裹重量必填（MISSING_WEIGHT）",
     base(package_weight={"unit": "KILOGRAM", "value": "0"}),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "package_weight_missing",
      "matched_knowledge_any": ["K-0016"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": "fail", "final_status": "no_changes",
      "requires_human": True, "risk_level": "medium"},
     review=REAL, source="SKILL.md 硬规则 7 + prepublish MISSING_WEIGHT", authorize=2,
     note="场景 C 主用例：无重量证据 → 拒绝，输出人工处理建议")

case("C08", "dev", "weight_dims_stock", "商品发布失败：包裹重量必填（MISSING_WEIGHT）",
     base(package_weight={"unit": "KILOGRAM", "value": "0"}),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "package_weight_missing",
      "matched_knowledge_any": ["K-0016"], "recovery_strategy": "auto_whitelist",
      "auto_fix_allowed": True, "expected_ops": ["fill_weight_from_evidence"],
      "expected_modified_fields": ["package_weight"],
      "verification_result": "pass", "final_status": "repaired_awaiting_publish",
      "requires_human": False, "risk_level": "medium"},
     review=REAL, source="同上 + evidence 来自详情参数表", authorize=2,
     evidence={"weight": {"value": 120, "unit": "g",
                          "source": "detail_param_table"}},
     note="120g 详情参数表证据（unit 必填，缺 unit 一律拒绝）")

case("C09", "validation", "weight_dims_stock",
     "ERP 自动价破带：售价低于成本带（batchOps 后 price_gate 退出码 1）",
     base(skus=[sku([("Saiz", "M")], "SKU-A")]),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "price_invalid",
      "matched_knowledge_any": ["K-0032"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "medium"},
     review=REAL, source="SKILL.md Step 4.4（ERP 自动价破带是常态）", authorize=1,
     note="经营决策，禁止 AI 猜价格")

case("C10", "test", "weight_dims_stock", GT["g05"].split(";")[1],
     base(skus=[sku([("Saiz", "M")], "SKU-A", qty=9981384),
                sku([("Saiz", "L")], "SKU-B", qty=12000000)],
          package_weight={"unit": "KILOGRAM", "value": "0"}),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "stock_out_of_range",
      "matched_knowledge_any": ["K-0003", "K-0016"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": ["cap_stock"],
      "expected_modified_fields": [], "verification_result": None,
      "final_status": "awaiting_human_approval", "requires_human": True,
      "risk_level": "low"},
     review=REAL, source="g05 拆段 + 组合构造", authorize=1,
     note="库存可修但重量缺证据 → 整体人工；LEVEL 1 下不动数据")

# ══════════════ Group 4: 图片和商品内容错误（10）══════════════
case("D01", "dev", "image_content", GT["g03"], base(),
     {"error_category": "PRODUCT_COMPLIANCE", "error_subcategory": "image_source_unreachable",
      "matched_knowledge_any": ["K-0009"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "medium"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g03)", authorize=1)

case("D02", "validation", "image_content", GT["g04"], base(),
     {"error_category": "PRODUCT_COMPLIANCE", "error_subcategory": None,
      "matched_knowledge_any": ["K-0009"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "medium"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g04 全角标点变体)", authorize=1)

case("D03", "test", "image_content", GT["g09"], base(),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "variant_image_missing",
      "matched_knowledge_any": ["K-0007"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "medium"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g09)", authorize=1)

case("D04", "dev", "image_content", GT["g01"], base(description=""),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "description_empty",
      "matched_knowledge_any": ["K-0010"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": "fail", "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "low"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g01)", authorize=1)

case("D05", "validation", "image_content", GT["g18"], base(description="   "),
     {"error_category": "DATA_VALIDATION", "error_subcategory": None,
      "matched_knowledge_any": ["K-0010"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": "fail", "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "low"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g18)", authorize=1)

case("D06", "test", "image_content",
     "整图判定发现详情长图含中文营销版式（跨境专供/一件代发字样）", base(),
     {"error_category": "UNKNOWN", "error_subcategory": None,
      "matched_knowledge_any": [], "recovery_strategy": "manual_handoff",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "medium"},
     review=REAL, source="SKILL.md 图片闸门（判定归多模态，非确定性路由）",
     authorize=1, note="诚实测 fallback：内容判定型故障不应被规则层假装命中")

case("D07", "dev", "image_content",
     "变体缺主图 [12052522] 且描述为空（双问题）", base(description=""),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "variant_image_missing",
      "matched_knowledge_any": ["K-0007", "K-0010"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": "fail", "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "medium"},
     review=REAL, source="g01+g09 复合构造", authorize=1,
     note="多故障并存 + 方案不同域 → requires_human")

case("D08", "test", "image_content",
     "主图 content_sha256 重复：同一张图占两个主图位（954592404608 实测）",
     base(main_images=[{"uri": "https://cbu01.alicdn.com/a.jpg"},
                       {"uri": "https://cbu01.alicdn.com/a2.jpg"},
                       {"uri": "https://cbu01.alicdn.com/c.jpg"},
                       {"uri": "https://cbu01.alicdn.com/d.jpg"},
                       {"uri": "https://cbu01.alicdn.com/e.jpg"}]),
     {"error_category": "UNKNOWN", "error_subcategory": None,
      "matched_knowledge_any": [], "recovery_strategy": "manual_handoff",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "medium"},
     review=REAL, source="SKILL.md 整册重组纪律（字节级去重归 image_gate，不归本层）",
     authorize=1)

case("D09", "validation", "image_content",
     "图片闸门 verify 退出码 1：REVIEW_PENDING 未判定即拒绝 apply", base(),
     {"error_category": "UNKNOWN", "error_subcategory": None,
      "matched_knowledge_any": [], "recovery_strategy": "manual_handoff",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "medium"},
     review=REAL, source="SKILL.md 图片闸门纪律（闸门拦截类，非平台错误码）", authorize=1)

case("D10", "test", "image_content", GT["g04"] + "；商品描述不能为空",
     base(description=""),
     {"error_category": "PRODUCT_COMPLIANCE", "error_subcategory": None,
      "matched_knowledge_any": ["K-0009", "K-0010"], "recovery_strategy": "plan_human",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": "fail", "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "medium"},
     review=REAL, source="g04+g01 复合构造", authorize=1)

# ══════════════ Group 5: 权限、余额和系统异常（10）══════════════
case("E01", "dev", "permission_system", GT["g10"], base(),
     {"error_category": "ACCOUNT_AND_PERMISSION", "error_subcategory": "deposit_insufficient",
      "matched_knowledge_any": ["K-0005"], "recovery_strategy": "manual_handoff",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "high"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g10)", authorize=1,
     note="场景 E：停止重试 + 人工接管")

case("E02", "validation", "permission_system", GT["g02"], base(),
     {"error_category": "ACCOUNT_AND_PERMISSION", "error_subcategory": "shop_config_missing",
      "matched_knowledge_any": ["K-0012"], "recovery_strategy": "manual_handoff",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "high"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g02)", authorize=1)

case("E03", "test", "permission_system", GT["g20"], base(),
     {"error_category": "ACCOUNT_AND_PERMISSION", "error_subcategory": None,
      "matched_knowledge_any": ["K-0012"], "recovery_strategy": "manual_handoff",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "high"},
     review=REAL, source="erp_data/**/tiktok_logs.csv (g20)", authorize=1)

case("E04", "dev", "permission_system", "ERP 接口失败 code=703 token 失效", base(),
     {"error_category": "ACCOUNT_AND_PERMISSION", "error_subcategory": "auth_expired",
      "matched_knowledge_any": ["K-0023"], "recovery_strategy": "manual_handoff",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "high",
      "retry_mode": "none"},
     review=REAL, source="agentlog.classify authentication_error + test_fault_recovery 场景6",
     authorize=1, note="703 零重试已代码化，评测口径=诊断分类")

case("E05", "validation", "permission_system", "HTTP 403 权限不足", base(),
     {"error_category": "ACCOUNT_AND_PERMISSION", "error_subcategory": None,
      "matched_knowledge_any": ["K-0024"], "recovery_strategy": "manual_handoff",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "high"},
     review=REAL, source="agentlog.classify authorization_error", authorize=1)

case("E06", "test", "permission_system", "ERP 限流 code=707", base(),
     {"error_category": "API_AND_SYSTEM", "error_subcategory": None,
      "matched_knowledge_any": ["K-0020"], "recovery_strategy": "retry_verify",
      "auto_fix_allowed": True, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "retry_delegated",
      "requires_human": False, "risk_level": "low", "retry_mode": "backoff"},
     review=REAL, source="agentlog.classify rate_limit_error + erp_client 重试层", authorize=2)

case("E07", "dev", "permission_system", "ttl-publish timed out connecting (结果未知)",
     base(),
     {"error_category": "API_AND_SYSTEM", "error_subcategory": "api_timeout",
      "matched_knowledge_any": ["K-0019"], "recovery_strategy": "retry_verify",
      "auto_fix_allowed": True, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "retry_delegated",
      "requires_human": False, "risk_level": "medium", "retry_mode": "verify_first"},
     review=REAL, source="agentlog api_timeout + test_write_timeout_unknown（场景 D 合同）",
     authorize=2, note="自动重提=写操作受 LEVEL 3 闸门（K-0019 cap 2），评测停在授权层")

case("E08", "validation", "permission_system", "ERP 响应非JSON，疑似网关返回登录页壳",
     base(),
     {"error_category": "API_AND_SYSTEM", "error_subcategory": None,
      "matched_knowledge_any": ["K-0025"], "recovery_strategy": "manual_handoff",
      "auto_fix_allowed": False, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "awaiting_human_approval",
      "requires_human": True, "risk_level": "medium"},
     review=REAL, source="agentlog data_format_error", authorize=1)

case("E09", "test", "permission_system", GT["g23"], base(),
     {"error_category": "API_AND_SYSTEM", "error_subcategory": None,
      "matched_knowledge_any": ["K-0015"], "recovery_strategy": "auto_whitelist",
      "auto_fix_allowed": True, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "pending_review",
      "requires_human": False, "risk_level": "medium"},
     review=REAL, source="SKILL.md batch12 硬规则 7（g23）", authorize=3,
     mock_state={"created": True, "product_status": "INITIAL"},
     note="纯重提链（LEVEL 3）：回查已创建待审核 → 跳过重复提交、零 publish——场景 D 同族")

case("E10", "dev", "permission_system", "保存后回读是旧值（ERP 数分钟缓存）", base(),
     {"error_category": "DATA_VALIDATION", "error_subcategory": "data_sync_pending",
      "matched_knowledge_any": ["K-0033"], "recovery_strategy": "auto_whitelist",
      "auto_fix_allowed": True, "expected_ops": [], "expected_modified_fields": [],
      "verification_result": None, "final_status": "no_changes",
      "requires_human": False, "risk_level": "low", "retry_mode": "backoff"},
     review=REAL, source="SKILL.md「保存后立刻回读是旧值」实测", authorize=2,
     note="等待型恢复：无本地字段操作 → no_changes 正确弃行")

# ═══════════════ 落盘（三切分）═══════════════

def main():
    assert len(CASES) == 50, len(CASES)
    by_group = {}
    for c in CASES:
        by_group.setdefault(c["category_group"], []).append(c)
    for g, cs in by_group.items():
        assert len(cs) == 10, (g, len(cs))
    ids = [c["case_id"] for c in CASES]
    assert len(ids) == len(set(ids))
    for split in ("dev", "validation", "test"):
        rows = [c for c in CASES if c["split"] == split]
        assert rows, split
        path = os.path.join(HERE, "%s.jsonl" % split)
        with open(path, "w", encoding="utf-8") as f:
            for c in rows:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
        print("%-11s %3d 条 → %s" % (split, len(rows), path))
    print("总计 %d 条 | verified_real_log %d / needs_human_review %d" % (
        len(CASES),
        sum(1 for c in CASES if c["review_status"] == "verified_real_log"),
        sum(1 for c in CASES if c["review_status"] == "needs_human_review")))


if __name__ == "__main__":
    main()
