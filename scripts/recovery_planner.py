#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""recovery_planner.py — 修复计划生成器（企业级改造 P3；与 Executor 职责分离）

Planner 只回答四个问题（任务书 §4.4），**一个字节都不写**：
  1. 改哪些字段（operations + target_paths，来自白名单操作对快照的 dry-run 预览）
  2. 修改依据（basis_knowledge：知识记录 ID，可溯源）
  3. 修改前后预期结果（用 recovery_tools 纯函数在副本上真实演算，不是文案）
  4. 需要什么级别的人工确认（level / level_ceiling / escalation）

等级规则（默认 LEVEL 1 的落地）：
  level_ceiling = min(知识记录 permission_level_max, 分类上限, 诊断上限)
  level         = min(level_ceiling, policy.default_level)   # 默认 1
  升级由 Executor 拿 authorize_level 再校验（且 level≥3 需 policy.allowed_level3_knowledge
  覆盖全部操作依据 + publish_gate 全绿 + 显式授权）。
"""
import argparse
import copy
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import agentlog  # noqa: E402
import jsonschema_lite as js  # noqa: E402
import failure_knowledge as fk  # noqa: E402
import recovery_tools as rt  # noqa: E402
import recovery_diagnose as rd  # noqa: E402

POLICY_PATH = os.path.join(ROOT, "config", "recovery_policy.json")

PLAN_SCHEMA = {
    "type": "object",
    "required": ["plan_id", "task_id", "level", "level_ceiling", "mode",
                 "operations", "requires_human_approval", "basis_knowledge",
                 "versions", "verification_plan"],
    "properties": {
        "plan_id": {"type": "string"},
        "task_id": {"type": "string"},
        "product_id": {"type": ["string", "null"]},
        "level": {"enum": [0, 1, 2, 3]},
        "level_ceiling": {"enum": [0, 1, 2, 3]},
        "mode": {"enum": ["diagnose_only", "manual_handoff", "retry",
                          "repair_only", "repair_and_republish"]},
        "operations": {"type": "array", "items": {"type": "object",
                     "required": ["op_id", "op", "rationale"],
                     "properties": {
                         "op_id": {"type": "string"},
                         "op": {"enum": sorted(rt.OPS.keys())},
                         "target_paths": {"type": "array", "items": {"type": "string"}},
                         "rationale": {"type": "string"},
                         "basis_knowledge": {"type": "array", "items": {"type": "string"}},
                         "expected_before": {"type": "array"},
                         "expected_after": {"type": "array"},
                     }}},
        "requires_human_approval": {"type": "boolean"},
        "auto_publish_allowed": {"type": "boolean"},
        "basis_knowledge": {"type": "array", "items": {"type": "string"}},
        "verification_plan": {"type": "array", "items": {"type": "string"}},
        "retry_policy": {"type": "object"},
        "escalation": {"type": "object"},
        "versions": {"type": "object", "required": ["knowledge_version", "policy_version"]},
        "notes": {"type": "string"},
    },
}


def load_policy(path=None):
    with open(path or POLICY_PATH, encoding="utf-8") as f:
        return json.load(f)


def policy_version(path=None):
    try:
        with open(path or POLICY_PATH, "rb") as f:
            return "rp-" + hashlib.sha256(f.read()).hexdigest()[:8]
    except OSError:
        return "rp-missing"


# 操作 ↔ 快照缺陷存在性判定（不存在的缺陷不进计划——防止"对着没病的地方开刀"）
_OP_DETECT = {
    "translate_attr_cjk": lambda v2, ev: any(
        rd._CJK.search(str(fld or ""))
        for sku in (v2.get("skus") or [])
        for at in (sku.get("sales_attributes") or [])
        for fld in (at.get("name"), at.get("value_name")))
        or any(rd._CJK.search(str(s.get("seller_sku") or ""))
               for s in (v2.get("skus") or []))
        or any(rd._CJK.search(str(x.get("name") or ""))
               for pa in (v2.get("product_attributes") or [])
               for x in (pa.get("values") or [])),
    "shorten_overlong_value": lambda v2, ev: any(
        len(str(at.get("value_name") or "")) > rd.SKU_VALUE_MAX_LEN
        for sku in (v2.get("skus") or [])
        for at in (sku.get("sales_attributes") or [])),
    "dedupe_attr_values": lambda v2, ev: any(
        len({str(a.get("value_name") or "") for a in skus})
        < len(skus)
        for skus in [[a for s in (v2.get("skus") or [])
                      for a in (s.get("sales_attributes") or [])
                      if a.get("name") == nm] for nm in
                     {a.get("name") for s in (v2.get("skus") or [])
                      for a in (s.get("sales_attributes") or [])}]),
    "dedupe_seller_sku": lambda v2, ev: (lambda c: len(c) != len(set(c)))(
        [str(s.get("seller_sku") or "") for s in (v2.get("skus") or [])
         if s.get("seller_sku")]),
    "cap_stock": lambda v2, ev: any(
        isinstance(inv, dict) and (inv.get("quantity") is None or
        not str(inv.get("quantity")).isdigit() or
        int(inv.get("quantity")) > rd.STOCK_MAX or int(inv.get("quantity")) < 0)
        for s in (v2.get("skus") or []) for inv in (s.get("inventory") or [])),
    "fill_weight_from_evidence": lambda v2, ev: (
        not _has_weight(v2)) and bool(((ev or {}).get("weight") or {}).get("value")),
    "fill_dims_from_evidence": lambda v2, ev: (
        not _has_dims(v2)) and bool(((ev or {}).get("dims") or {}).get("value")),
}


def _has_weight(v2):
    pw = v2.get("package_weight")
    if isinstance(pw, dict):
        try:
            return float(pw.get("value") or 0) > 0
        except (TypeError, ValueError):
            return False
    return False


def _has_dims(v2):
    pd = v2.get("package_dimensions")
    return isinstance(pd, dict) and all(pd.get(k) for k in ("length", "width", "height"))


def _kb_records(ids, records):
    by = {r["knowledge_id"]: r for r in records}
    return [by[i] for i in ids if i in by]


def build_plan(diagnosis, snapshot=None, evidence=None, policy=None, records=None):
    policy = policy or load_policy()
    records = records if records is not None else fk.load()
    cat = diagnosis.get("error_category", "UNKNOWN")
    kb_ids = [k for k in diagnosis.get("matched_knowledge", [])]
    recs = _kb_records(kb_ids, records)
    strategy = diagnosis.get("recovery_strategy", "manual_handoff")

    ceiling_candidates = [int(r.get("permission_level_max", 0)) for r in recs] or [0]
    if not recs:
        ceiling_candidates = [0]
    ceiling = min(ceiling_candidates + [
        int(policy["category_max_level"].get(cat, 0)),
        int(diagnosis.get("permission_level_cap", 0))])
    if cat in policy.get("always_manual_categories", []) or strategy == "manual_handoff":
        ceiling = min(ceiling, 0 if cat == "ACCOUNT_AND_PERMISSION" else 1)
    level = min(ceiling, int(policy.get("default_level", 1)))

    ctx = {"site": diagnosis.get("site") or (snapshot or {}).get("_site") or "MY",
           "evidence": evidence, "policy": policy}
    v2 = rd._v2_of(snapshot) if snapshot is not None else None

    ops_plan, escalations = [], []
    if v2 is not None and strategy not in ("manual_handoff",):
        avail = set()
        for r in recs:
            if fk.effective_auto_fix(r):
                for op in r.get("fix_operations", []):
                    if op in rt.OPS:
                        avail.add((op, r["knowledge_id"]))
        for op, kid in sorted(avail):
            detect = _OP_DETECT.get(op)
            if not detect or not detect(v2, evidence):
                if op.startswith("fill_") and detect:
                    escalations.append("%s：缺可信证据（%s），拒绝猜测" % (op, kid))
                continue
            preview_v2 = copy.deepcopy(v2)
            r = rt.OPS[op](preview_v2, ctx)
            if not r["ok"]:
                escalations.append("%s：%s" % (op, r["reason"]))
                continue
            ops_plan.append({
                "op_id": "%s::%s" % (op, hashlib.sha256(json.dumps(
                    r["changed"], ensure_ascii=False, sort_keys=True
                ).encode()).hexdigest()[:8]),
                "op": op,
                "basis_knowledge": [kid],
                "rationale": next((x["root_cause"] for x in recs
                                   if x["knowledge_id"] == kid), kid),
                "target_paths": sorted({c["path"] for c in r["changed"]}),
                "expected_before": r["changed"],
                "expected_after": [{k: c[k] for k in ("path", "after")}
                                   for c in r["changed"]],
            })
    # 去重同一 op 多依据
    seen = {}
    for o in ops_plan:
        key = o["op"]
        if key in seen:
            seen[key]["basis_knowledge"] += [b for b in o["basis_knowledge"]
                                             if b not in seen[key]["basis_knowledge"]]
        else:
            seen[key] = o
    ops_plan = list(seen.values())

    # mode 表达「能力上限」；实际执行等级由 Executor 按 authorize_level≤ceiling 决定
    resubmit_only = strategy == "auto_whitelist" and any(
        "resubmit_force" in (r.get("fix_operations") or [])
        for r in recs if fk.effective_auto_fix(r))
    if strategy == "retry_verify":
        mode = "retry"
    elif cat == "ACCOUNT_AND_PERMISSION" or strategy == "manual_handoff":
        mode = "manual_handoff"
    elif ops_plan and ceiling >= 2 and strategy == "auto_whitelist" \
            and _l3_ok(ops_plan, policy, recs) and ceiling >= 3:
        mode = "repair_and_republish"
    elif not ops_plan and resubmit_only and ceiling >= 3 and all(
            r["knowledge_id"] in policy.get("allowed_level3_knowledge", [])
            for r in recs if "resubmit_force" in (r.get("fix_operations") or [])):
        mode = "repair_and_republish"   # 纯重提链（如 K-0015：无本地字段可修）
    elif ops_plan or escalations:
        mode = "repair_only"
    else:
        mode = "diagnose_only"

    plan = {
        "plan_id": "plan-" + hashlib.sha256(json.dumps(
            [diagnosis.get("task_id"), [o["op_id"] for o in ops_plan], mode,
            diagnosis.get("knowledge_version")], ensure_ascii=False,
            sort_keys=True).encode()).hexdigest()[:16],
        "task_id": diagnosis.get("task_id") or "adhoc",
        "product_id": diagnosis.get("product_id"),
        "level": level,
        "level_ceiling": ceiling,
        "mode": mode,
        "operations": ops_plan,
        "requires_human_approval": bool(mode in ("manual_handoff", "diagnose_only")
                                        or level < 2
                                        or escalations
                                        or not diagnosis.get("auto_fix_allowed", False)),
        "auto_publish_allowed": bool(mode == "repair_and_republish"),
        "basis_knowledge": kb_ids,
        "verification_plan": list(diagnosis.get("verification_plan") or []),
        "retry_policy": dict(diagnosis.get("retry_policy") or
                             {"mode": "none", "max_attempts": 0,
                              "verify_before_retry": False}),
        "escalation": {"reason": "; ".join(escalations[:4]) or
                       ("账户/合规域，人工接管" if mode == "manual_handoff" else ""),
                       "recommended_human_actions": [
                           s for r in recs for s in r.get("solution", [])][:4]},
        "versions": {"knowledge_version": diagnosis.get("knowledge_version") or fk.version(),
                     "policy_version": policy.get("version", ""),
                     "prompt_version": diagnosis.get("prompt_version")},
        "notes": diagnosis.get("notes", ""),
    }
    if mode == "retry":
        plan["verification_plan"] = plan["verification_plan"] or \
            ["先查远端状态（logs/ttl-list/site_goods）", "确认未生效才允许重提（attempt+1）"]
        plan["requires_human_approval"] = plan["retry_policy"].get(
            "verify_before_retry", True) is False or plan["requires_human_approval"]
    return plan


def _l3_ok(ops_plan, policy, recs):
    allowed = set(policy.get("allowed_level3_knowledge", []))
    used = {b for o in ops_plan for b in o["basis_knowledge"]}
    return bool(used) and used <= allowed


def validate(plan):
    return js.validate(plan, PLAN_SCHEMA)


def cmd_plan(a):
    diag = json.load(open(a.diagnosis, encoding="utf-8"))
    snap = json.load(open(a.snapshot, encoding="utf-8")) if a.snapshot else None
    ev = json.load(open(a.evidence, encoding="utf-8")) if a.evidence else None
    plan = build_plan(diag, snapshot=snap, evidence=ev)
    errs = validate(plan)
    if errs:
        for e in errs:
            print("SCHEMA-ERR %s" % e, file=sys.stderr)
        return 2
    out = json.dumps(plan, ensure_ascii=False, indent=1)
    if a.out and a.out != "-":
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(out + "\n")
        print("[plan] %s → %s" % (plan["plan_id"], a.out))
    else:
        print(out)
    try:
        agentlog.event("recovery_plan", stage="plan", tool="recovery_planner",
                       status="success", product_id=diag.get("product_id"),
                       ctx={"knowledge_version": plan["versions"]["knowledge_version"],
                            "policy_version": plan["versions"]["policy_version"]})
    except Exception:
        pass
    return 0 if not plan["requires_human_approval"] else 1


def cmd_validate(a):
    plan = json.load(open(a.file, encoding="utf-8"))
    errs = validate(plan)
    for e in errs:
        print("[FAIL] %s" % e)
    return 0 if not errs else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="修复计划生成（只计划不执行）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--diagnosis", required=True, help="诊断 JSON 文件")
    p.add_argument("--snapshot", help="商品快照 JSON（v2 或 ttl_detail）")
    p.add_argument("--evidence", help="可信证据 JSON（weight/dims）")
    p.add_argument("--out", default="-")
    p.set_defaults(fn=cmd_plan)
    v = sub.add_parser("validate")
    v.add_argument("--file", required=True)
    v.set_defaults(fn=cmd_validate)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
