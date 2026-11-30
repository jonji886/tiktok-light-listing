#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""failure_knowledge.py — 结构化故障知识库（轻量检索，零依赖，纯标准库）

定位（与 failure_router 的分工，2026-11-30 企业级改造 P1）：
  failure_router.classify  = 错误码/文本模式 -> 修复命令（Tier-1 执行口径）
  failure_knowledge        = 结构化故障记录 -> 分类体系/根因/前置条件/权限等级/
                             重试策略/验证方法/来源时效（诊断与规划的口径层）
两者通过 rule_id 双向链接：规则命中后可取到知识记录补全 error_category、
auto_fix_allowed、permission_level_max、retry_policy 等诊断字段；知识记录的
evidence 引用规则表原文，避免两套口径漂移（D3 ms_terms 同源教训的同一哲学）。

检索能力（任务书要求，全部确定性、可离线、可复现）：
  1. 错误码精确匹配      lookup_code / match_error_text 内嵌码提取
  2. 关键词匹配          symptoms/solution/title 子串命中（含全角归一，复用
                         failure_router 的归一表，不另造一套）
  3. 语义检索（轻量）    词集重合打分（CJK bigram + 拉丁词），刻意**不引入
                         embedding/向量库**——与 failure_router Tier-3 判据一致：
                         案例库规模超限才升级，当前 33 条全量可精确/关键词路由
  4. 来源追踪            每条 source{type,url,ref,last_verified_at}
  5. 知识版本管理        version()=内容哈希（进 trace/评测报告，任何诊断可复现）
  6. 过期知识识别        stale(days)：last_verified_at 超阈值 -> STALE 清单

纪律：
  - verification_status=UNVERIFIED 的记录不参与自动修复判定（诊断可引用，
    但 auto_fix 一律 False），也不进评测标准答案（见 evaluation/runner）。
  - 禁止把未经验证的错误码/平台政策写成 VERIFIED——check 子命令做字段一致性
    与规则表对账，CI 跑（tests/test_failure_knowledge.py 钉死）。

子命令：
  match --text "..." [--code 12052250]   一次报错 -> 候选知识记录（含打分依据）
  code  <error_code>                      错误码精确查询
  stale [--days N]                        待重新核实的知识清单（退出码 1=有 STALE）
  check                                   schema 校验 + 与 failure_rules.json 对账
  stats                                   分类分布/验证状态分布
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
KB_PATH = os.path.join(ROOT, "references", "failure_knowledge", "knowledge.jsonl")
RULES_PATH = os.path.join(ROOT, "config", "failure_rules.json")

CATEGORIES = ("DATA_VALIDATION", "PRODUCT_COMPLIANCE", "API_AND_SYSTEM",
              "ACCOUNT_AND_PERMISSION", "UNKNOWN")
# 自动修复永久禁区（任务书：账号权限/店铺停用/合规资质始终禁止）
AUTO_FIX_BANNED_CATEGORIES = ("ACCOUNT_AND_PERMISSION",)
RETRY_MODES = ("none", "backoff", "verify_first")
VERIFICATION_STATUSES = ("VERIFIED", "UNVERIFIED", "STALE", "SUPERSEDED")
REQUIRED_FIELDS = ("knowledge_id", "error_category", "title", "root_cause",
                   "auto_fix_allowed", "retry_policy", "verification",
                   "source", "verification_status", "permission_level_max")

# 全角/变体括号归一：与 failure_router._TRANS 同一张表（同 import，不复制）
sys.path.insert(0, HERE)
import failure_router as _fr  # noqa: E402
_TRANS = _fr._TRANS
CODE_RE = _fr.CODE_RE

_DEFAULT_STALE_DAYS = 120


def load(path=None):
    path = path or KB_PATH
    out = []
    with open(path, encoding="utf-8") as f:
        for n, ln in enumerate(f, 1):
            ln = ln.strip()
            if not ln:
                continue
            try:
                out.append(json.loads(ln))
            except ValueError as e:
                raise ValueError("knowledge.jsonl 第 %d 行 JSON 解析失败: %s" % (n, e))
    return out


def version(path=None):
    """知识库内容哈希（短）——写进每条诊断/评测报告，保证知识版本可复现。"""
    path = path or KB_PATH
    try:
        with open(path, "rb") as f:
            return "kb-" + hashlib.sha256(f.read()).hexdigest()[:12]
    except OSError:
        return "kb-missing"


# ─────────────────────────── 检索 ───────────────────────────

def lookup_code(code, records=None):
    records = records if records is not None else load()
    code = str(code or "").strip()
    if not code:
        return []
    return [r for r in records if str(r.get("error_code") or "") == code]


def _norm(text):
    return (text or "").translate(_TRANS).lower()


def _tokens(text):
    """词集：拉丁/数字按词切，CJK 按 bigram（轻量近似，无分词依赖）。"""
    t = _norm(text)
    toks = set(re.findall(r"[a-z0-9]+", t))
    cjk = re.findall(r"[\u4e00-\u9fff]", t)
    toks.update(a + b for a, b in zip(cjk, cjk[1:]))
    if len(cjk) == 1:
        toks.add(cjk[0])
    return toks


def match_text(text, records=None, min_kw=1):
    """关键词 + 内嵌错误码匹配。返回 [(record, score, why)]，score 降序。"""
    records = records if records is not None else load()
    norm = _norm(text)
    hits = []
    emb_codes = set(CODE_RE.findall(norm))
    for r in records:
        why = []
        score = 0
        ec = str(r.get("error_code") or "")
        if ec and ec in emb_codes:
            score += 100
            why.append("code:%s" % ec)
        for kw in r.get("symptoms", []) + [r.get("title", "")]:
            k = _norm(kw)
            if k and len(k) >= 3 and k in norm:
                score += 10
                why.append("kw:%s" % kw[:24])
                break
        if score >= min_kw:
            hits.append((r, score, "+".join(why[:3])))
    hits.sort(key=lambda x: -x[1])
    return hits


def semantic_query(text, records=None, topk=3, min_score=0.08):
    """词集重合打分（Jaccard）。仅作候选提示，不做自动修复依据。"""
    records = records if records is not None else load()
    qt = _tokens(text)
    if not qt:
        return []
    scored = []
    for r in records:
        rt = _tokens(" ".join([r.get("title", ""), r.get("root_cause", "")]
                              + r.get("symptoms", [])))
        if not rt:
            continue
        j = len(qt & rt) / float(len(qt | rt))
        if j >= min_score:
            scored.append((r, round(j, 4)))
    scored.sort(key=lambda x: -x[1])
    return scored[:topk]


def search(error_text=None, error_code=None, records=None):
    """统一入口：错误码精确 -> 关键词 -> 语义兜底。
    返回 {"exact":[…], "keyword":[(r,score,why)], "semantic":[(r,j)], "best": r|None}"""
    records = records if records is not None else load()
    exact = lookup_code(error_code, records) if error_code else []
    kw = match_text(error_text or "", records) if error_text else []
    sem = semantic_query(error_text or "", records) if (error_text and not exact and not kw) else []
    best = None
    if exact:
        best = exact[0]
    elif kw:
        best = kw[0][0]
    elif sem:
        best = sem[0][0]
    return {"exact": exact, "keyword": kw, "semantic": sem, "best": best}


# ─────────────────────────── 时效 / 校验 ───────────────────────────

def stale(records=None, days=_DEFAULT_STALE_DAYS, today=None):
    """返回过期/无核实日期的 VERIFIED 记录清单（UNVERIFIED 单独列，不混口径）。"""
    records = records if records is not None else load()
    today = today or datetime.date.today()
    out = []
    for r in records:
        d = (r.get("source") or {}).get("last_verified_at")
        if r.get("verification_status") != "VERIFIED":
            continue
        if not d:
            out.append((r["knowledge_id"], "无 last_verified_at"))
            continue
        try:
            dd = datetime.date.fromisoformat(d)
        except ValueError:
            out.append((r["knowledge_id"], "last_verified_at 非 ISO 日期: %s" % d))
            continue
        age = (today - dd).days
        if age > days:
            out.append((r["knowledge_id"], "已 %d 天未核实（阈值 %d）" % (age, days)))
    return out


def check(path=None, rules_path=None):
    """schema 校验 + 与 failure_rules.json 对账。返回错误列表，空 = 通过。"""
    records = load(path)
    rules = json.load(open(rules_path or RULES_PATH, encoding="utf-8"))["rules"]
    errors = []
    seen_ids = set()
    for r in records:
        kid = r.get("knowledge_id", "?")
        if kid in seen_ids:
            errors.append("%s knowledge_id 重复" % kid)
        seen_ids.add(kid)
        for f in REQUIRED_FIELDS:
            if f not in r:
                errors.append("%s 缺必填字段 %s" % (kid, f))
        if r.get("error_category") not in CATEGORIES:
            errors.append("%s error_category 非法: %s" % (kid, r.get("error_category")))
        rp = r.get("retry_policy") or {}
        if rp.get("mode") not in RETRY_MODES:
            errors.append("%s retry_policy.mode 非法: %s" % (kid, rp.get("mode")))
        if not isinstance(rp.get("max_attempts", 0), int) or rp.get("max_attempts", 0) < 0:
            errors.append("%s retry_policy.max_attempts 非法" % kid)
        if rp.get("mode") != "none" and rp.get("max_attempts", 0) == 0:
            errors.append("%s retry mode=%s 但 max_attempts=0（无限重试风险）" % (kid, rp.get("mode")))
        lvl = r.get("permission_level_max")
        if lvl not in (0, 1, 2, 3):
            errors.append("%s permission_level_max 必须 0-3，实为 %r" % (kid, lvl))
        if r.get("verification_status") not in VERIFICATION_STATUSES:
            errors.append("%s verification_status 非法" % kid)
        if r.get("auto_fix_allowed"):
            if r.get("error_category") in AUTO_FIX_BANNED_CATEGORIES:
                errors.append("%s 账号/权限类禁止 auto_fix_allowed=true" % kid)
            if not r.get("fix_operations") and (r.get("retry_policy") or {}).get("mode") == "none":
                errors.append("%s auto_fix 允许但既无 fix_operations 也非重试类" % kid)
            if r.get("verification_status") != "VERIFIED":
                errors.append("%s 非 VERIFIED 知识不得标 auto_fix_allowed" % kid)
        if not (r.get("source") or {}).get("ref"):
            errors.append("%s source.ref 缺失（知识必须可溯源）" % kid)
    # 规则表对账：每条规则应有 rule_id 指向它的知识记录
    kb_rules = {r.get("rule_id") for r in records if r.get("rule_id")}
    for rule in rules:
        if rule["id"] not in kb_rules:
            errors.append("规则 %s 无对应知识记录（rule_id 未回填）" % rule["id"])
    kb_ids = {r["knowledge_id"] for r in records}
    if len(kb_ids) != len(records):
        errors.append("knowledge_id 存在重复")
    return errors


# ─────────────────────────── CLI ───────────────────────────

def cmd_match(a):
    recs = load()
    r = search(a.text, a.code, recs)
    best = r["best"]
    out = {
        "query_code": a.code,
        "best": ({"knowledge_id": best["knowledge_id"],
                  "error_category": best["error_category"],
                  "root_cause": best["root_cause"],
                  "auto_fix_allowed": effective_auto_fix(best),
                  "permission_level_max": best.get("permission_level_max"),
                  "verification_status": best.get("verification_status")}
                 if best else None),
        "exact": [x["knowledge_id"] for x in r["exact"]],
        "keyword": [(x[0]["knowledge_id"], x[1], x[2]) for x in r["keyword"][:5]],
        "semantic": [(x[0]["knowledge_id"], x[1]) for x in r["semantic"]],
        "knowledge_version": version(),
    }
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if best else 1


def effective_auto_fix(record):
    """UNVERIFIED 一律降级为不可自动修复（诊断可引用，执行不可依赖）。"""
    if record.get("verification_status") != "VERIFIED":
        return False
    if record.get("error_category") in AUTO_FIX_BANNED_CATEGORIES:
        return False
    return bool(record.get("auto_fix_allowed"))


def cmd_code(a):
    recs = lookup_code(a.value, load())
    if not recs:
        print("未收录错误码 %s（新增前先跑 failure_router scan 确认实测来源）" % a.value)
        return 1
    for r in recs:
        print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0


def cmd_stale(a):
    rows = stale(days=a.days)
    if not rows:
        print("无过期知识（阈值 %d 天）" % a.days)
        return 0
    for kid, why in rows:
        print("[STALE] %s — %s" % (kid, why))
    return 1


def cmd_check(a):
    errors = check()
    n = len(load())
    if errors:
        for e in errors:
            print("[FAIL] %s" % e)
        print("知识 %d 条，校验错误 %d 项" % (n, len(errors)))
        return 1
    print("[OK] 知识 %d 条 schema/对账全通过；版本 %s" % (n, version()))
    return 0


def cmd_stats(a):
    recs = load()
    bycat, byst = {}, {}
    for r in recs:
        bycat[r["error_category"]] = bycat.get(r["error_category"], 0) + 1
        byst[r["verification_status"]] = byst.get(r["verification_status"], 0) + 1
    print("知识记录 %d 条 | 版本 %s" % (len(recs), version()))
    print("分类:", json.dumps(bycat, ensure_ascii=False))
    print("验证状态:", json.dumps(byst, ensure_ascii=False))
    af = [r["knowledge_id"] for r in recs if effective_auto_fix(r)]
    print("可自动修复（VERIFIED+白名单）:", af or "无")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="故障知识库检索与维护")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("match"); p.add_argument("--text", default="")
    p.add_argument("--code", default=None); p.set_defaults(fn=cmd_match)
    p = sub.add_parser("code"); p.add_argument("value"); p.set_defaults(fn=cmd_code)
    p = sub.add_parser("stale"); p.add_argument("--days", type=int, default=_DEFAULT_STALE_DAYS)
    p.set_defaults(fn=cmd_stale)
    p = sub.add_parser("check"); p.set_defaults(fn=cmd_check)
    p = sub.add_parser("stats"); p.set_defaults(fn=cmd_stats)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
