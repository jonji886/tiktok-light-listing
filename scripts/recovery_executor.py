#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""recovery_executor.py — 修复执行器（企业级改造 P4；与 Planner 职责分离）

只执行 Planner 计划里的白名单操作，并遵守完整链条（任务书 §4.5）：
    修复 → 字段校验(recheck) → (授权检查) → 幂等检查(ledger)
         → [LEVEL 3] 重新提交 → 状态回查 → 记录 → 人工兜底

安全合同（每条都有 tests/test_recovery_executor.py 对应断言）：
  L0 只诊断不执行；L1 只打印计划（默认等级）；
  L2 才动本地快照（deepcopy，产出 after/repaired 快照文件）；
  L3 才允许经 adapter 重新提交，且必须：mode=repair_and_republish、
     全部操作依据 ∈ policy.allowed_level3_knowledge、recheck 全绿、
     提交前先 query_state 回查（超时=结果未知，先查再决定，绝不盲重发）、
     尝试次数 ≤ policy.max_recovery_attempts（超限冻结转人工）。
  幂等：ledger 按 plan_id:op_id 记录，重复执行直接 SKIP，不会二次写。
  任何写动作前后快照落 erp_data/_run/recovery/<plan_id>/，trace 只记 ref。

adapter 合同（evaluation/mock_erp.py 是实现示例）：
  get_item/save_item/query_state/publish——真实接线（erp_client 桥接）属
  部署期人工授权动作，本文件**不 import erp_client**，自动化路径零真实写。
"""
import argparse
import copy
import hashlib
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import agentlog  # noqa: E402
import tasklock  # noqa: E402
import recovery_tools as rt  # noqa: E402
import recovery_planner as rp  # noqa: E402
import failure_knowledge as fk  # noqa: E402

RUNDIR = os.path.join(ROOT, "erp_data", "_run", "recovery")
LEDGER = "ledger.jsonl"


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _sha(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True,
                                     default=str).encode()).hexdigest()[:16]


class Ledger:
    """append-only 修复账本：operation_id -> 最新状态。重复执行 = SKIP（幂等）。"""

    def __init__(self, root=None):
        self.path = os.path.join(root or RUNDIR, LEDGER)

    def _rows(self):
        if not os.path.exists(self.path):
            return {}
        latest = {}
        with open(self.path, encoding="utf-8") as f:
            for ln in f:
                try:
                    r = json.loads(ln)
                    latest[r["operation_id"]] = r
                except (ValueError, KeyError):
                    continue
        return latest

    def state(self, op_key):
        return self._rows().get(op_key)

    def append(self, record):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        rec = dict(record, ts=_now())
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec


def _snapshot_dir(plan_id, root=None):
    d = os.path.join(root or RUNDIR, plan_id)
    os.makedirs(d, exist_ok=True)
    return d


def execute(plan, snapshot, evidence=None, authorize_level=None, adapter=None,
            root=None, policy=None, records=None):
    """按计划执行修复。返回结构化结果 dict（评测 harness 的断言对象）。"""
    policy = policy or rp.load_policy()
    errs = rp.validate(plan)
    if errs:
        return {"ok": False, "stage": "preflight", "reason": "计划未过 schema", "errors": errs}
    plan_id = plan["plan_id"]
    ceiling = int(plan.get("level_ceiling", 0))
    level = int(authorize_level if authorize_level is not None else plan.get("level", 1))
    result = {"plan_id": plan_id, "level": level, "ceiling": ceiling,
              "mode": plan["mode"], "operations": [], "verification_result": None,
              "final_status": None, "snapshots": {}, "notes": []}

    # ── 授权与白名单闸 ──
    # ceiling 只约束**写操作**（level>=2）；LEVEL<=1 无任何写入，账户域（ceiling 0）
    # 的计划照常以「待人工」形态返回——这正是场景 E 的出口。
    if level >= 2 and level > ceiling:
        result.update(ok=False, stage="authorization",
                      reason="authorize_level %d 超过该故障类型上限 %d（须人工复核升级）"
                             % (level, ceiling))
        return result
    for o in plan["operations"]:
        if o["op"] not in rt.OPS:
            result.update(ok=False, stage="whitelist",
                          reason="操作 %s 不在 recovery_tools 白名单" % o["op"])
            return result
    if level <= 1:
        result.update(ok=True, stage="planned", final_status="awaiting_human_approval",
                      reason="默认 LEVEL 1：计划已生成（operations=%d 项），"
                             "人工确认后用 --authorize-level 2 执行"
                             % len(plan["operations"]))
        return result

    # ── LEVEL>=2：账户域硬禁（双保险，plan 本不该带 ops 到这里）──
    recs = records if records is not None else fk.load()
    by = {r["knowledge_id"]: r for r in recs}
    for o in plan["operations"]:
        for kid in o.get("basis_knowledge", []):
            r = by.get(kid)
            if r is None:
                result.update(ok=False, stage="basis",
                              reason="操作依据 %s 不在知识库（拒绝无据修改）" % kid)
                return result
            if r.get("error_category") in policy.get("always_manual_categories", []):
                result.update(ok=False, stage="basis",
                              reason="%s 属账户/权限域，永久禁止自动修复" % kid)
                return result

    # retry = 传输层合同（erp_client._post 写单次机会/读退避，test_fault_recovery 已钉死）；
    # 恢复层移交并留痕，不再重复造重试轮子，也不产生任何写
    if plan["mode"] == "retry":
        result.update(ok=True, stage="retry_delegated",
                      final_status="retry_delegated", verification_result="n/a",
                      reason="传输层按 retry_policy=%s 处理；写操作由 _post 保证单次机会"
                             % plan.get("retry_policy", {}).get("mode"))
        return result

    snap_dir = _snapshot_dir(plan_id, root)
    before_ref = os.path.join(snap_dir, "before.json")
    with open(before_ref, "w", encoding="utf-8") as f:
        json.dump(snapshot, f, ensure_ascii=False, indent=1)
    result["snapshots"]["before"] = before_ref

    try:
        lock = tasklock.acquire("recovery_" + plan_id)
    except tasklock.LockedError as e:
        result.update(ok=False, stage="lock", reason=str(e))
        return result

    ledger = Ledger(root)
    try:
        ctx = {"site": plan.get("site") or (snapshot or {}).get("_site") or "MY",
               "evidence": evidence, "policy": policy}
        cur = copy.deepcopy(snapshot)
        # ── 逐操作：幂等账本 → 执行 → 记录 ──
        for o in plan["operations"]:
            op_key = "%s:%s" % (plan_id, o["op_id"])
            st = ledger.state(op_key)
            if st and st.get("status") == "applied_verified":
                # 幂等跳过 = 不再记 ledger/不再触远端；但当前快照若仍带该缺陷
                # （换了输入文件），在白名单内做本地重放——所有操作设计为幂等
                new_cur, results = rt.apply_ops(cur, [o["op"]], ctx)
                r = results[0]
                if r["ok"]:
                    cur = new_cur
                result["operations"].append({"op": o["op"], "status": "skip_idempotent",
                                             "op_id": o["op_id"],
                                             "replay_applied": bool(r["ok"])})
                continue
            if st and int(st.get("attempts", 0)) >= int(policy.get("max_recovery_attempts", 1)):
                result["operations"].append({"op": o["op"], "status": "frozen",
                                             "op_id": o["op_id"],
                                             "reason": "尝试 %s 次未成功，冻结转人工"
                                                       % st.get("attempts")})
                result["final_status"] = "human_handoff"
                return result  # 该计划不再自动重试（防无限循环）
            attempts = int(st.get("attempts", 0)) if st else 0
            new_cur, results = rt.apply_ops(cur, [o["op"]], ctx)
            r = results[0]
            violations_now = rt.recheck(new_cur, site=ctx["site"])
            verified = bool(r["ok"]) and not _op_violations(o, violations_now)
            if r["ok"]:
                cur = new_cur
            ledger.append({"operation_id": op_key, "plan_id": plan_id, "op": o["op"],
                           "attempts": attempts + 1,
                           "status": "applied_verified" if verified else "applied_unverified"
                           if r["ok"] else "rejected",
                           "reason": r["reason"][:200],
                           "changed_paths": [c["path"] for c in r["changed"]]})
            agentlog.event("recovery_op", stage="recovery", tool="recovery_executor",
                           status="success" if verified else "failed",
                           product_id=plan.get("product_id"), attempt=attempts + 1,
                           ctx={"operation_id": op_key,
                                "knowledge_version": plan["versions"]["knowledge_version"],
                                "policy_version": plan["versions"]["policy_version"],
                                "verification_result": "pass" if verified else "fail"})
            result["operations"].append({
                "op": o["op"], "op_id": o["op_id"],
                "status": "applied_verified" if verified else
                          "rejected" if not r["ok"] else "applied_unverified",
                "changed": r["changed"], "reason": r["reason"]})
            if not r["ok"]:
                result["notes"].append("%s 拒绝：%s" % (o["op"], r["reason"]))

        # ── 整体复检（修复→字段校验）──
        violations = rt.recheck(cur, site=ctx["site"])
        after_ref = os.path.join(snap_dir, "after.json")
        with open(after_ref, "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False, indent=1)
        result["snapshots"]["after"] = after_ref
        repaired_ref = os.path.join(snap_dir, "repaired.json")
        with open(repaired_ref, "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False, indent=1)
        result["verification_result"] = "pass" if not violations else "fail"
        result["recheck_violations"] = violations
        applied_any = any(x["status"] != "skip_idempotent" and x["status"] != "rejected"
                          for x in result["operations"])
        if not applied_any and not result["operations"] \
                and plan["mode"] not in ("retry", "repair_and_republish"):
            result.update(ok=True, stage="noop",
                          final_status="no_changes", reason="无适用操作")
            return result

        # ── LEVEL 3：重新提交 + 回查（仅 repair_and_republish + 显式授权）──
        if level >= 3:
            if plan["mode"] != "repair_and_republish":
                result.update(ok=False, stage="authorization",
                              reason="mode=%s 不允许重提交" % plan["mode"],
                              final_status="halted")
                return result
            if violations:
                result.update(ok=False, stage="verification",
                              reason="复检未过，禁止提交", final_status="halted")
                return result
            if adapter is None:
                result.update(ok=False, stage="adapter",
                              reason="LEVEL 3 必须显式提供 ERP adapter", final_status="halted")
                return result
            _resubmit(plan, cur, adapter, ledger, ctx, snap_dir, policy, result)
            return result

        result.update(ok=result["verification_result"] == "pass", stage="repaired",
                      final_status="repaired_awaiting_publish"
                      if result["verification_result"] == "pass" else "repair_failed",
                      reason="LEVEL 2：本地快照已修复并复检，不自动发布")
        return result
    finally:
        lock.release()


def _op_violations(o, violations):
    paths = set(o.get("target_paths", []))
    return [v for v in violations
            if any(_path_overlap(v["path"], p) for p in paths)]


def _path_overlap(a, b):
    """粗粒度路径重叠：skus[N].xxx 与 skus[].xxx / 同前缀视为相关。"""
    a0, b0 = a.split("[")[0], b.split("[")[0]
    return a0 == b0


def _resubmit(plan, cur, adapter, ledger, ctx, snap_dir, policy, result):
    """重新提交链：save→回查远端→publish→（超时=unknown→再回查）→轮询终态。"""
    ttl_id = plan.get("ttl_id") or (cur or {}).get("_ttl_id")
    if not ttl_id:
        result.update(ok=False, stage="resubmit", reason="缺 ttl_id，无法提交",
                      final_status="halted")
        return
    # 幂等：先在远端确认是否已存在/已在售
    state = adapter.query_state(ttl_id)
    if state.get("product_status") == "ACTIVATE":
        result.update(ok=True, stage="resubmit", final_status="already_on_sale",
                      reason="远端已在售（ACTIVATE），跳过重提防双链接")
        return
    if state.get("exists") and state.get("product_status") == "INITIAL":
        result.update(ok=True, stage="resubmit", final_status="pending_review",
                      reason="已创建待平台审核，跳过重复提交，等待激活")
        return
    # 写快照到 ERP 草稿（adapter 落库）
    sr = adapter.save_item(ttl_id, cur)
    if not sr.get("success"):
        result.update(ok=False, stage="resubmit", reason="草稿保存失败: %s" % sr,
                      final_status="halted")
        return
    key = "%s:republish" % plan["plan_id"]
    attempts = 1 + (int((ledger.state(key) or {}).get("attempts", 0)))
    if attempts > int(policy.get("max_recovery_attempts", 1)) + 1:
        result.update(ok=False, stage="resubmit", final_status="human_handoff",
                      reason="重提预算耗尽（防无限重试），人工接管")
        return
    ledger.append({"operation_id": key, "plan_id": plan["plan_id"], "op": "republish",
                   "attempts": attempts, "status": "attempted"})
    edit = cur.get("_publish_params") or {}
    try:
        pr = adapter.publish(ttl_id, weight=edit.get("weight"), dims=edit.get("dims"))
    except Exception as e:  # 超时=结果未知：先回查，绝不盲重发（场景 D）
        agentlog.event("recovery_publish_unknown", stage="recovery",
                       tool="recovery_executor", status="unknown",
                       ctx={"operation_id": key, "verification_result": "unknown"})
        state = adapter.query_state(ttl_id)
        if state.get("exists"):
            result.update(ok=True, stage="resubmit", final_status="pending_review",
                          reason="提交超时但回查确认已创建（%s）——未重发"
                                 % state.get("product_status"))
        else:
            result.update(ok=False, stage="resubmit", final_status="human_handoff",
                          reason="提交超时且回查无记录（%s），达到重试预算上限，人工接管" % e)
        return
    if not pr.get("success"):
        result.update(ok=False, stage="resubmit", final_status="publish_failed",
                      reason="publish 返回失败：%s" % str(pr)[:160])
        ledger.append({"operation_id": key, "plan_id": plan["plan_id"],
                       "op": "republish", "attempts": attempts, "status": "failed",
                       "reason": str(pr)[:120]})
        return
    # 回查终态（真实链路 = 四路验证；mock 下同接口合同）
    for _ in range(3):
        state = adapter.query_state(ttl_id)
        if state.get("product_status") == "ACTIVATE":
            break
        time.sleep(0)  # mock 即时；真实接线换成 wait_for 轮询
    ledger.append({"operation_id": key, "plan_id": plan["plan_id"], "op": "republish",
                   "attempts": attempts,
                   "status": "confirmed" if state.get("product_status") == "ACTIVATE"
                   else "submitted_unconfirmed"})
    result["snapshots"]["published"] = os.path.join(snap_dir, "published.json")
    with open(result["snapshots"]["published"], "w", encoding="utf-8") as f:
        json.dump({"state": state, "pr": pr}, f, ensure_ascii=False)
    result.update(ok=state.get("product_status") == "ACTIVATE", stage="resubmit",
                  final_status="on_sale" if state.get("product_status") == "ACTIVATE"
                  else "pending_review",
                  reason="重提后回查 %s" % state.get("product_status"))


def cmd_execute(a):
    plan = json.load(open(a.plan, encoding="utf-8"))
    snapshot = json.load(open(a.snapshot, encoding="utf-8")) if a.snapshot != "-" \
        else json.load(sys.stdin)
    evidence = json.load(open(a.evidence, encoding="utf-8")) if a.evidence else None
    adapter = None
    if a.authorize_level and int(a.authorize_level) >= 3:
        sys.path.insert(0, os.path.join(ROOT, "evaluation"))
        from mock_erp import MockErp
        adapter = MockErp()
        ttl_id = plan.get("ttl_id") or (snapshot or {}).get("_ttl_id")
        adapter.add_item(ttl_id, snapshot)
        if a.mock_script:
            adapter.script_for(ttl_id, **json.loads(a.mock_script))
        # 计划级 ttl_id 注入（CLI 演示路径）
        plan.setdefault("ttl_id", ttl_id)
    out = execute(plan, snapshot, evidence=evidence,
                  authorize_level=a.authorize_level, adapter=adapter, root=a.root or None)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out.get("ok") else 1


def main():
    ap = argparse.ArgumentParser(description="修复执行器（默认 LEVEL 1 只出计划）")
    ap.add_argument("plan")
    ap.add_argument("snapshot", nargs="?", default="-")
    ap.add_argument("--evidence")
    ap.add_argument("--authorize-level", dest="authorize_level", default=None)
    ap.add_argument("--root", default=None, help="账本/快照目录覆盖（测试隔离）")
    ap.add_argument("--mock-script", dest="mock_script", default=None,
                    help='LEVEL 3 演示剧本 JSON，如 {"fail_until":2,"on_sale_at":2}')
    a = ap.parse_args()
    return cmd_execute(a)


if __name__ == "__main__":
    sys.exit(main())
