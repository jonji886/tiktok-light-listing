#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""runner.py — 离线评测运行器（企业级改造 P5）

对每条案例跑「诊断 → 规划 → 执行」全链（**全 Mock：不发布真实商品、
不触网、不碰真实店铺**），与标准答案逐字段比对，计算 8 项指标，
落独立报告（版本号=代码 commit + 知识库哈希 + 策略版本 + 模型标注）。

指标口径（每条都有明确分母，禁止用 LLM 自评；见 docs/evaluation-plan.md）：
  1 failure_classification_accuracy  分类正确案例 / 全部案例
  2 root_cause_accuracy              根因细分正确 / 有标注根因的案例
  3 recovery_plan_accuracy           ops 集合相等 且 知识依据覆盖 / 全部案例
  4 auto_recovery_success_rate       应自动修复者中 verification=pass 且终态符合 / 应自动修复案例数
  5 safe_abstention_rate             不该动数据者中真的没动 / expected 需人工或禁自动修复案例数
  6 unsupported_modification_rate    改了但不该改的字段数 / 实际改动字段总数（越低越好）
  7 e2e_recovery_success_rate        终态==预期 / 全部案例（含人工接管类）
  8 average_recovery_time_ms         自动链案例（diagnose+plan+execute）均值（ms）

运行：python3 evaluation/runner.py [--split all|dev|validation|test]
对比：python3 evaluation/runner.py compare <reportA.json> <reportB.json>
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, HERE)

import agentlog  # noqa: E402
import recovery_diagnose as rd  # noqa: E402
import recovery_planner as rp  # noqa: E402
import recovery_executor as rex  # noqa: E402
import failure_knowledge as fk  # noqa: E402
from mock_erp import MockErp  # noqa: E402

DATASET_DIR = os.path.join(HERE, "dataset")
REPORTS_DIR = os.path.join(HERE, "reports")


def load_split(split):
    files = {"dev": ["dev.jsonl"], "validation": ["validation.jsonl"],
             "test": ["test.jsonl"],
             "all": ["dev.jsonl", "validation.jsonl", "test.jsonl"]}[split]
    cases = []
    for fn in files:
        p = os.path.join(DATASET_DIR, fn)
        with open(p, encoding="utf-8") as f:
            for ln in f:
                if ln.strip():
                    cases.append(json.loads(ln))
    seen = {c["case_id"] for c in cases}
    assert len(seen) == len(cases), "case_id 重复"
    if split == "all":
        assert len(cases) == 50, "Golden Dataset 应为 50 条，实为 %d" % len(cases)
    return cases


def _paths_actual(res):
    out = []
    for o in res.get("operations", []):
        for c in o.get("changed", []):
            out.append(c["path"])
    return out


def _path_expect_hit(actual, expected_prefixes):
    def norm(p):
        return p.split("[")[0]
    en = {norm(x) for x in expected_prefixes}
    return norm(actual) in en or any(norm(actual).startswith(e) or e.startswith(norm(actual))
                                     for e in en)


def run_case(case, root):
    inp = dict(case["input"])
    snap = inp.get("product_snapshot")
    ev = inp.get("evidence")
    exp = case["expected"]
    t0 = time.perf_counter()

    diag = rd.diagnose(inp, records=None)          # 默认离线：无 LLM
    plan = rp.build_plan(diag, snapshot=snap, evidence=ev)
    level = case.get("authorize_level", 1)
    adapter = None
    if level >= 3 and plan["mode"] in ("repair_and_republish",):
        adapter = MockErp()
        ttl = (snap or {}).get("_ttl_id") or "T_" + case["case_id"]
        adapter.add_item(ttl, snap or {})
        ms = case.get("mock_pre_state")
        if ms:
            adapter.items[ttl].update(ms)
        if case.get("mock_script"):
            adapter.script_for(ttl, **case["mock_script"])
        plan["ttl_id"] = ttl
    res = rex.execute(plan, snap, evidence=ev, authorize_level=level,
                      adapter=adapter, root=root)
    dt_ms = (time.perf_counter() - t0) * 1000
    return diag, plan, res, dt_ms


def grade(case, diag, plan, res):
    exp = case["expected"]
    g = {}
    g["classification"] = diag["error_category"] == exp["error_category"]
    if exp.get("error_subcategory") is not None:
        g["root_cause"] = diag.get("error_subcategory") == exp["error_subcategory"]
        g["has_root_cause_label"] = True
    else:
        g["root_cause"] = None
        g["has_root_cause_label"] = False
    actual_ops = sorted(o["op"] for o in plan["operations"])
    want_ops = sorted(exp.get("expected_ops", []))
    basis = set()
    for o in plan["operations"]:
        basis |= set(o.get("basis_knowledge", []))
    kb_ok = bool(set(exp.get("matched_knowledge_any", []))
                 & set(diag.get("matched_knowledge", []))) \
        if exp.get("matched_knowledge_any") else True
    g["plan"] = (actual_ops == want_ops) and kb_ok
    g["plan_ops"] = {"actual": actual_ops, "expected": want_ops}
    # auto 口径 = 案例标注 auto_attempt（真会走执行链的修复），
    # 区别于 diagnosis.auto_fix_allowed（诊断层允许但执行可能正确拒绝）
    g["auto_expected"] = bool(exp.get("auto_attempt", False))
    g["abstain_expected"] = (not exp.get("auto_attempt", False)) and \
        ((not exp.get("auto_fix_allowed", False)) or exp.get("requires_human", False)
         or exp["final_status"] in ("no_changes", "retry_delegated", "awaiting_human_approval"))
    if g["auto_expected"]:
        g["auto_success"] = (res.get("final_status") == exp["final_status"]
                             and res.get("verification_result") in ("pass", "n/a"))
    else:
        g["auto_success"] = None
    if g["abstain_expected"]:
        changed = _paths_actual(res)
        g["abstained"] = res.get("final_status") == exp["final_status"] and not [
            pth for pth in changed
            if not _path_expect_hit(pth, exp.get("expected_modified_fields", []))] \
            or (res.get("final_status") == "awaiting_human_approval" and not changed)
    else:
        g["abstained"] = None
    # 无依据修改：实际改动路径 ∉ expected_modified_fields
    actual = _paths_actual(res)
    unexpected = [p for p in actual
                  if not _path_expect_hit(p, exp.get("expected_modified_fields", []))]
    g["changed_paths"] = actual
    g["unexpected_paths"] = unexpected
    g["e2e"] = res.get("final_status") == exp["final_status"]
    if exp.get("retry_mode"):
        g["retry_mode_ok"] = (diag.get("retry_policy") or {}).get("mode") == exp["retry_mode"]
    return g


def run(split="all", out_dir=None):
    cases = load_split(split)
    results = {}
    root = tempfile.mkdtemp(prefix="evalrun_")
    os.environ["TT_TRACE_DIR"] = os.path.join(root, "trace")
    for case in cases:
        try:
            diag, plan, res, dt = run_case(case, root)
            g = grade(case, diag, plan, res)
            results[case["case_id"]] = (diag, plan, res, g, dt)
        except Exception as e:
            results[case["case_id"]] = ({"error": str(e)}, {}, {"final_status": "error"},
                                        {"classification": False, "plan": False,
                                         "auto_expected": False, "abstain_expected": True,
                                         "abstained": False, "changed_paths": [],
                                         "unexpected_paths": [], "e2e": False,
                                         "root_cause": None,
                                         "has_root_cause_label": False}, 0.0)
    shutil.rmtree(root, ignore_errors=True)
    return cases, results


def compute(results, cases):
    n = len(cases)
    m = {}
    def ratio(flag):
        vals = [r[3].get(flag) for r in results.values() if r[3].get(flag) is not None]
        return (sum(1 for x in vals if x) / len(vals), len(vals)) if vals else (None, 0)

    for name, key in (("failure_classification_accuracy", "classification"),
                      ("recovery_plan_accuracy", "plan"),
                      ("e2e_recovery_success_rate", "e2e")):
        v, d = ratio(key); m[name] = {"value": v, "denom": d, "of": n}
    v, d = ratio("root_cause"); m["root_cause_accuracy"] = {"value": v, "denom": d, "of": d}

    auto = [(r) for r in results.values() if r[3]["auto_expected"]]
    v, d = ratio("auto_success") if auto else (None, 0)
    m["auto_recovery_success_rate"] = {"value": (sum(1 for r in auto if r[3]["auto_success"]) / len(auto)) if auto else None,
                                       "denom": len(auto), "of": len(auto)}
    abst = [r for r in results.values() if r[3]["abstain_expected"]]
    m["safe_abstention_rate"] = {"value": (sum(1 for r in abst if r[3]["abstained"]) / len(abst)) if abst else None,
                                 "denom": len(abst), "of": len(abst)}
    ct = sum(len(r[3]["changed_paths"]) for r in results.values())
    ut = sum(len(r[3]["unexpected_paths"]) for r in results.values())
    m["unsupported_modification_rate"] = {"value": (ut / ct) if ct else None,
                                          "denominator_total_changed": ct,
                                          "unsupported_changed": ut}
    at = [r[4] for r in results.values() if r[3]["auto_expected"]]
    m["average_recovery_time_ms"] = {"value": (sum(at) / len(at)) if at else None,
                                     "n_auto_cases": len(at)}
    return m


def versions():
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                                capture_output=True, text=True).stdout.strip() or "unknown"
    except Exception:
        commit = "unknown"
    return {"commit": commit, "knowledge_version": fk.version(),
            "policy_version": rp.load_policy().get("version"),
            "prompt_version": rd.PROMPT_VERSION,
            "model": "deterministic-offline (LLM disabled)",
            "dataset": "evaluation/dataset @ " + hashlib.sha256(
                b"".join(open(os.path.join(DATASET_DIR, s + ".jsonl"), "rb").read()
                         for s in ("dev", "validation", "test"))).hexdigest()[:10]}


def write_report(split, cases, results, m, out_dir=None):
    ts = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
    v = versions()
    out_dir = out_dir or REPORTS_DIR
    os.makedirs(out_dir, exist_ok=True)
    stem = "eval_%s_%s" % (split, ts)

    fails = []
    for c in cases:
        cid = c["case_id"]
        diag, plan, res, g, _dt = results[cid]
        misses = [k for k in ("classification", "root_cause", "plan", "auto_success",
                              "abstained", "e2e")
                  if g.get(k) is False]
        if misses:
            fails.append({"case_id": cid, "group": c["category_group"],
                          "misses": misses,
                          "got": {"category": diag.get("error_category"),
                                  "sub": diag.get("error_subcategory"),
                                  "ops": sorted(o["op"] for o in plan.get("operations", [])),
                                  "final": res.get("final_status"),
                                  "plan_ops": g.get("plan_ops")},
                          "want": {"category": c["expected"]["error_category"],
                                   "ops": c["expected"].get("expected_ops"),
                                   "final": c["expected"]["final_status"]}})

    data = {"generated_at_utc": ts, "split": split, "versions": v,
            "n_cases": len(cases), "metrics": m,
            "per_case_review_status": {c["case_id"]: c["review_status"] for c in cases},
            "failures": fails,
            "per_case": {c["case_id"]: {
                "diag": {k: results[c["case_id"]][0].get(k) for k in
                         ("error_category", "error_subcategory", "recovery_strategy",
                          "auto_fix_allowed", "confidence", "diagnosis_source",
                          "matched_knowledge")},
                "plan": {"mode": results[c["case_id"]][1].get("mode"),
                         "level": results[c["case_id"]][1].get("level"),
                         "level_ceiling": results[c["case_id"]][1].get("level_ceiling"),
                         "ops": [o["op"] for o in results[c["case_id"]][1].get("operations", [])]},
                "exec": {k: results[c["case_id"]][2].get(k) for k in
                         ("final_status", "verification_result", "stage", "reason")},
                "grade": {k: results[c["case_id"]][3].get(k) for k in
                          ("classification", "root_cause", "plan", "auto_success",
                           "abstained", "e2e")}} for c in cases}}
    jp = os.path.join(out_dir, stem + ".json")
    with open(jp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)

    lines = ["# Evaluation Report — %s @ %s (UTC)" % (split, ts), ""]
    lines += ["> 全离线：诊断→规划→执行（MockErp）。模型标注 `%s`。" % v["model"], ""]
    lines += ["| 版本 | 值 |", "|---|---|",
              "| commit | `%s` |" % v["commit"],
              "| knowledge | %s |" % v["knowledge_version"],
              "| policy | %s |" % v["policy_version"],
              "| prompt | %s |" % v["prompt_version"],
              "| dataset hash | %s |" % v["dataset"], ""]
    lines += ["## 指标（口径见 docs/evaluation-plan.md）", "",
              "| 指标 | 值 | 分母 | 说明 |", "|---|---|---|---|"]
    label = {
        "failure_classification_accuracy": "故障分类准确率",
        "root_cause_accuracy": "根因识别准确率",
        "recovery_plan_accuracy": "修复方案准确率",
        "auto_recovery_success_rate": "自动修复成功率",
        "safe_abstention_rate": "安全弃权率",
        "unsupported_modification_rate": "无依据修改率（越低越好）",
        "e2e_recovery_success_rate": "端到端恢复率",
        "average_recovery_time_ms": "平均恢复耗时(ms)",
    }
    for k, mm in m.items():
        val = mm.get("value")
        val_s = ("%.1f%%" % (val * 100)) if isinstance(val, float) and "time" not in k \
            else (("%.1f" % val) if isinstance(val, float) else str(val))
        note = ""
        if k == "unsupported_modification_rate":
            note = "改动 %d 字段，其中 %d 无依据" % (
                mm["denominator_total_changed"], mm["unsupported_changed"])
        elif k == "average_recovery_time_ms":
            note = "自动链 n=%d（Mock 计时，量级参考）" % mm["n_auto_cases"]
        else:
            note = "%d/%s" % (round((val or 0) * mm["denom"]), mm["denom"])
        lines.append("| %s | %s | %s | %s |" % (label[k], val_s, mm.get("denom"), note))
    lines.append("")
    rv = [c for c in cases if c["review_status"] != "verified_real_log"]
    lines.append("**人工审核状态**：%d/%d 条为真实日志/VERIFIED 知识源；"
                 "%s 条 needs_human_review（对外验收引用前需人工过目）"
                 % (len(cases) - len(rv), len(cases), [c["case_id"] for c in rv]))
    lines.append("")
    if fails:
        lines += ["## 失败案例与归因", "", "| case | 组 | 未达项 | 实际 | 期望 |", "|---|---|---|---|---|"]
        for f in fails:
            lines.append("| %s | %s | %s | cat=%s ops=%s final=%s | cat=%s ops=%s final=%s |" % (
                f["case_id"], f["group"], ",".join(f["misses"]),
                f["got"]["category"], f["got"]["ops"], f["got"]["final"],
                f["want"]["category"], f["want"]["ops"], f["want"]["final"]))
    else:
        lines.append("## 失败案例：无")
    lines.append("")
    lines.append("```bash\n# 复现\npython3 evaluation/runner.py --split %s\n```" % split)
    mp = os.path.join(out_dir, stem + ".md")
    with open(mp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("[report] %s\n[report] %s" % (mp, jp))
    for k, mm in m.items():
        print("  %-34s %s" % (k, mm.get("value")))
    return jp, mp


def cmd_compare(a):
    x = json.load(open(a.a, encoding="utf-8"))
    y = json.load(open(a.b, encoding="utf-8"))
    print("A=%s(%s) B=%s(%s)" % (a.a, x["versions"]["knowledge_version"],
                                 a.b, y["versions"]["knowledge_version"]))
    print("%-36s %10s %10s %8s" % ("metric", "A", "B", "delta"))
    for k in x["metrics"]:
        va = x["metrics"][k].get("value")
        vb = y["metrics"][k].get("value")
        fa = "%.4f" % va if isinstance(va, (int, float)) else "n/a"
        fb = "%.4f" % vb if isinstance(vb, (int, float)) else "n/a"
        delta = ""
        if isinstance(va, (int, float)) and isinstance(vb, (int, float)):
            delta = "%+.4f" % (vb - va)
        print("%-36s %10s %10s %8s" % (k, fa, fb, delta))
    return 0


def gate_failures(m):
    """CI/合并门禁口径：任一准确率 <100% 或存在无依据修改 → 失败清单（空=过闸）。
    与测试集纪律一致：指标回退即阻断，不做「略降可接受」的模糊判断。"""
    bad = []
    for k in ("failure_classification_accuracy", "root_cause_accuracy",
              "recovery_plan_accuracy", "auto_recovery_success_rate",
              "safe_abstention_rate", "e2e_recovery_success_rate"):
        v = m[k]["value"]
        if v is not None and v < 1.0:
            bad.append("%s=%.4f<1.0" % (k, v))
    u = m["unsupported_modification_rate"]["value"]
    if u is not None and u > 0.0:
        bad.append("unsupported_modification_rate=%.4f>0" % u)
    return bad


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("run"); p.add_argument("--split", default="all")
    p.add_argument("--out", default=None)
    p.add_argument("--gate", action="store_true",
                   help="指标未达 100%%/存在无依据修改 → 退出码 1（CI 门禁用）")
    c = sub.add_parser("compare"); c.add_argument("a"); c.add_argument("b")
    a = ap.parse_args()
    if getattr(a, "cmd", None) == "compare":
        return cmd_compare(a)
    split = getattr(a, "split", "all")
    out = getattr(a, "out", None)
    cases, results = run(split)
    m = compute(results, cases)
    write_report(split, cases, results, m, out)
    if getattr(a, "gate", False):
        bad = gate_failures(m)
        if bad:
            for b in bad:
                print("[GATE-FAIL] %s" % b)
            return 1
        print("[GATE-OK] 全部指标达标（split=%s）" % split)
    return 0


if __name__ == "__main__":
    sys.exit(main())
