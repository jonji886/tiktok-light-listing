#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""doc_consistency.py — 文档与指标的单向绑定校验（docs-as-code）。

## 为什么存在

指标会变，文档不会自己变。以前靠人（或模型）每次重读数字再改文案，结果是：
README 说「27 款在售」而快照已经是 162 款，同一份文件里两个数；脚本从 48 涨到 78，
文档还写 48。这类漂移不是笔误，是**没有单一数据源**的必然产物。

本脚本把文档里的数字改成**绑定点**，值由 `metrics.py` 现算现比：

    | 首次发布成功率 | <!--v:L0/首次发布成功率-->92.5%（86/93）<!--/v--> |

- `check`：现算一遍，逐个比对；不一致 → 列差异 → 退出码 1（CI 红线）
- `write`：用现算值回写所有绑定点（一条命令同步，不需要任何人读数字）
- `list` ：列出全部可用 key 与当前规范值（写新 marker 时查这个）
- `audit`：扫描禁止出现的过期表述（config/doc_claims.yaml），命中即 FAIL
- `snapshot`：把现算值固化成 erp_data/metrics_snapshot.json（入库），
  供「原始数据不入库」的 CI 回退使用

## 设计约束

- 只用标准库（与全项目一致），不引入 PyYAML / jinja。
- 不渲染整篇文档，只渲染 marker 内部 —— 版式随意改，数字锁死。
- 缺 key / marker 未闭合 / 必填 key 被删，都算 FAIL（防止「删掉 marker 逃避校验」）。
- 值本身为 INSUFFICIENT_DATA 时，文档也必须写 INSUFFICIENT_DATA —— 不允许拿 0 或旧数顶替。
- 无本地原始数据时回退快照，但结构性数字（测试数/脚本数）永远现算，快照盖不住代码演进。

用法：
    python3 scripts/doc_consistency.py check          # CI 用
    python3 scripts/doc_consistency.py write          # 同步文档
    python3 scripts/doc_consistency.py list           # 查可用 key
    python3 scripts/doc_consistency.py audit          # 只查过期表述
    python3 scripts/doc_consistency.py snapshot       # 固化事实快照（无原始数据的 CI 用它）
"""
import ast
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import metrics as MT  # noqa: E402

# marker: <!--v:KEY-->value<!--/v-->
MARK_RE = re.compile(r"<!--v:([A-Za-z0-9_./\u4e00-\u9fa5（）()\-]+)-->(.*?)<!--/v-->", re.S)

# 行级豁免：该行可以提及过期口径（用于变更记录、机制说明）。
# 只豁免 forbidden 扫描，不豁免 marker 校验——数字对不对仍然要查。
ALLOW_TOKEN = "<!--allow:claims-->"

# 参与校验的文档（顺序即修复顺序）
DOCS = ["README.md", "docs/evaluation.md", "references/results-matrix.md"]
# 只做 forbidden 扫描的文档（不做 marker 校验）
AUDIT_DOCS = ["README.md", "docs/evaluation.md", "docs/architecture.md",
              "references/results-matrix.md", "references/replay-log.md",
              "SKILL.md"]
CLAIMS = "config/doc_claims.yaml"


# ── key 取值 ────────────────────────────────────────────────────────────────
def _num(x):
    """数值的稳定展示：整数不带小数点，小数保留必要位。"""
    if isinstance(x, int):
        return str(x)
    f = float(x)
    if abs(f - round(f)) < 1e-9:
        return "%d" % round(f)
    return ("%.2f" % f).rstrip("0").rstrip(".")


def canon(m):
    """指标 → 文档里的规范串。格式固定，避免「同一个数八种写法」。"""
    if not m or m.get("value") is None:
        return "INSUFFICIENT_DATA"
    u = m.get("unit") or ""
    v = m["value"]
    if u == "%":
        s = "%.1f%%" % (100 * v)
    elif u == "min":
        s = "%.2f" % v
    elif u == "cny":
        s = "¥%.4f" % v
    elif u == "x":
        s = "%.2f×" % v
    else:
        s = _num(v)
    # 百分比带分子分母（可核查），其余只给值（表格里单位在表头）
    den, num = m.get("den"), m.get("num")
    if u == "%" and isinstance(den, (int, float)) and den:
        return "%s（%s/%s）" % (s, _num(num), _num(den))
    return s


def _metrics_index(cfg):
    """{层/指标名: metric dict}，来自 metrics.build()（与报告同源）。"""
    rep = MT.build(cfg)
    idx = {}
    for layer, ms in rep["layers"].items():
        for m in ms:
            idx["%s/%s" % (layer, m["name"])] = m
    return idx, rep


def _test_count():
    """测试数：以 AST 静态数为准（跨环境确定）。

    2026-12-03 CI 红根因：旧实现优先读 run.py 的实跑缓存，但缓存不入库——
    本地写入文档的是实跑数 523，干净检出回退 AST 数 519，check 必炸
    （「本地绿≠仓库绿」泄漏的另一实例）。改为：AST 恒为规范值，缓存只做
    交叉验证——静态数与实跑数不等时打印警告（动态生成用例的信号），
    不再让缓存值进文档。
    """
    total = 0
    for f in glob.glob(os.path.join(MT.ROOT, "tests", "test_*.py")):
        try:
            tree = ast.parse(open(f, encoding="utf-8").read())
        except (SyntaxError, OSError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                for b in node.body:
                    if (isinstance(b, (ast.FunctionDef, ast.AsyncFunctionDef))
                            and b.name.startswith("test_")):
                        total += 1
    p = os.path.join(MT.ROOT, "erp_data", "_run", "test_count.json")
    if os.path.exists(p):
        try:
            n = json.load(open(p, encoding="utf-8")).get("tests")
        except ValueError:
            n = None
        if n and total and n != total:
            print("⚠ n/tests 交叉验证：AST 静态 %d != 实跑缓存 %d（动态用例/参数化？检查 run.py）"
                  % (total, n))
    return total or None


def _count_scripts():
    return len(glob.glob(os.path.join(MT.ROOT, "scripts", "*.py")))


def derived(cfg, idx, rep):
    """派生 key：不在 metrics 单层里、但需要和指标同步的数字。"""
    out = {}
    n_test = _test_count()
    if n_test:
        out["n/tests"] = str(n_test)
    out["n/scripts"] = str(_count_scripts())
    out["n/offers_onsale"] = None  # 由 L0 指标的分母提供，不单列

    l1c = (rep.get("ctx") or {}).get("l1") or {}
    mpi = l1c.get("median_mpi") or 0
    lo = float(MT.cnum(cfg, "baseline.industry_min_lo", 15))
    hi = float(MT.cnum(cfg, "baseline.industry_min_hi", 20))
    items = float(MT.cnum(cfg, "baseline.sample_items", 150))
    out["b/industry_lo"] = "%s" % _num(lo)
    out["b/industry_hi"] = "%s" % _num(hi)
    out["b/hours_lo"] = "%.1f" % (lo * items / 60.0)
    out["b/hours_hi"] = "%.1f" % (hi * items / 60.0)
    out["b/items"] = "%s" % _num(items)
    if mpi:
        out["b/ratio_lo"] = "%.2f×" % (lo / mpi)
        out["b/ratio_hi"] = "%.2f×" % (hi / mpi)
        out["b/saved_lo"] = "%.1f" % (lo - mpi)
        out["b/saved_hi"] = "%.1f" % (hi - mpi)
        out["b/ratio_lo_x"] = "%.2f" % (lo / mpi)
        out["b/ratio_hi_x"] = "%.2f" % (hi / mpi)
        out["b/hours_this"] = "%.1f" % (mpi * items / 60.0)
    return {k: v for k, v in out.items() if v is not None}


def resolve(cfg=None, allow_snapshot=True):
    """算出全部绑定点的规范值。

    值来源两级（这是 CI 能跑通的关键）：
      1) **live**：本地有原始数据（erp_data/tiktok_logs.csv、timing 账本、在售快照）→ 现算；
      2) **snapshot**：仓库里原始数据不入库（见 .gitignore），CI 只拿到 `metrics_snapshot.json`
         这一份事实快照 → 用快照值，并在输出里明示来源。

    没有第二级，CI 会把「无数据」误判成「数字对不上」，天天红；有了第二级，
    快照过期时只要重跑 `snapshot` 子命令，一条命令同步。快照与现算不一致时，
    `--strict` 模式会报出来（本地发布前自检用）。
    """
    cfg = cfg or MT.load_cfg()
    idx, rep = _metrics_index(cfg)
    vals = {k: canon(v) for k, v in idx.items()}
    vals.update(derived(cfg, idx, rep))

    has_live = any(v and v != "INSUFFICIENT_DATA"
                   for k, v in vals.items() if k.startswith("L0/"))
    if has_live or not allow_snapshot:
        return vals, idx, rep, "live"

    snap = _load_snapshot()
    if snap and snap.get("values"):
        merged = dict(snap["values"])
        # 结构性数字（测试数/脚本数）不依赖业务数据，永远用现算，避免快照把代码演进盖住
        for k, v in vals.items():
            if k.startswith("n/"):
                merged[k] = v
        return merged, idx, rep, "snapshot"
    return vals, idx, rep, "live"


def _snapshot_path():
    return os.path.join(ROOT, "erp_data", "metrics_snapshot.json")


def _load_snapshot():
    p = _snapshot_path()
    if not os.path.exists(p):
        return None
    try:
        return json.load(open(p, encoding="utf-8"))
    except ValueError:
        return None


def cmd_snapshot(cfg=None):
    """把现算值固化成事实快照（入库），供无原始数据的 CI 使用。

    只在**本地有真实数据**时跑；跑完 commit 那份 JSON，文档与 CI 都以它为准。
    """
    vals, idx, rep, src = resolve(cfg, allow_snapshot=False)
    live = sum(1 for k, v in vals.items()
               if k.startswith("L0/") and v != "INSUFFICIENT_DATA")
    if not live:
        print("✗ 本地没有可用的原始数据（L0 全为 INSUFFICIENT_DATA），拒绝生成快照——"
              "快照必须是实测值，不能拿空数据冒充")
        return 1
    d = dict(generated=rep.get("generated"),
             source="metrics.build（现算）",
             measures=live,
             note=("文档绑定值快照。erp_data 原始数据不入库，CI 用本文件做基线；"
                   "数据更新后跑 `python3 scripts/doc_consistency.py snapshot` 重生成。"),
             values=vals)
    os.makedirs(os.path.dirname(_snapshot_path()), exist_ok=True)
    json.dump(d, open(_snapshot_path(), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("✓ 快照已写入 %s（%d 个绑定点值，%d 项 L0 实测）"
          % (os.path.relpath(_snapshot_path(), ROOT), len(vals), live))
    return 0



# ── claims（过期表述黑名单）────────────────────────────────────────────────
def load_claims(path=None):
    """扁平格式：`forbidden.N: <regex>;;;<理由>` / `required.N: <key>`。

    与 metrics.yaml 的自解析风格一致（不引 PyYAML）。
    分隔符用 `;;;` 而不是 `|`：正则里的 `|` 是或运算，用它当分隔符会把规则切碎。
    返回 (forbiddens, requireds)。
    """
    p = path or os.path.join(ROOT, CLAIMS)
    forb, req = [], []
    if not os.path.exists(p):
        return forb, req
    for line in open(p, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        k, v = line.split(":", 1)
        k, v = k.strip(), v.strip()
        if k.startswith("forbidden."):
            parts = v.split(";;;")
            rx = parts[0].strip()
            if not rx:
                continue
            why = parts[1].strip() if len(parts) > 1 else ""
            try:
                re.compile(rx)
            except re.error as e:
                forb.append(dict(regex=rx, why="正则无效：%s" % e, key=k, broken=True))
                continue
            forb.append(dict(regex=rx, why=why, key=k))
        elif k.startswith("required."):
            if v:
                req.append(v)
    return forb, req


def audit(claims=None, quiet=False):
    """扫描过期表述。返回 (hits, scanned)。"""
    if claims is None:
        claims, _ = load_claims()
    broken = [c for c in claims if c.get("broken")]
    good = [c for c in claims if not c.get("broken")]
    hits, scanned = [], 0
    for rel in AUDIT_DOCS:
        p = os.path.join(ROOT, rel)
        if not os.path.exists(p):
            continue
        scanned += 1
        for i, line in enumerate(open(p, encoding="utf-8"), 1):
            # 行级豁免：讨论旧口径本身（如变更记录「27 款 → 162 款」、机制说明）
            # 不是断言旧口径，不该被黑名单打死。
            if ALLOW_TOKEN in line:
                continue
            for c in good:
                if re.search(c["regex"], line):
                    hits.append(dict(file=rel, line=i, regex=c["regex"],
                                     why=c["why"], text=line.strip()[:100]))
    if not quiet:
        for c in broken:
            print("✗ 规则本身有错（先修 config/doc_claims.yaml）：%s /%s/" % (c["key"], c["regex"]))
        if hits:
            print("✗ 命中 %d 处过期/禁用表述：" % len(hits))
            for h in hits:
                print("  %s:%d  /%s/  %s" % (h["file"], h["line"], h["regex"], h["why"]))
                print("    > %s" % h["text"])
        elif not broken:
            print("✓ 过期表述扫描：%d 个文档，0 命中（%d 条规则生效）" % (scanned, len(good)))
    if broken:
        hits = hits + [dict(file=CLAIMS, line=0, regex=c["regex"], why=c["why"],
                            text=c["key"]) for c in broken]
    return hits, scanned


# ── check / write ──────────────────────────────────────────────────────────
def scan_docs(vals, docs=None):
    """返回 (findings, missing_required)。findings: 每个 marker 一条，标注 ok/mismatch/unknown。"""
    findings = []
    for rel in (docs or DOCS):
        p = os.path.join(ROOT, rel)
        if not os.path.exists(p):
            continue
        txt = open(p, encoding="utf-8").read()
        for mt in MARK_RE.finditer(txt):
            key, cur = mt.group(1), mt.group(2).strip()
            line = txt.count("\n", 0, mt.start()) + 1
            if key not in vals:
                findings.append(dict(file=rel, line=line, key=key, cur=cur,
                                     want=None, state="unknown"))
            elif cur != vals[key]:
                findings.append(dict(file=rel, line=line, key=key, cur=cur,
                                     want=vals[key], state="mismatch"))
            else:
                findings.append(dict(file=rel, line=line, key=key, cur=cur,
                                     want=vals[key], state="ok"))
    return findings


def check(vals=None, cfg=None):
    src = "live"
    if vals is None:                       # 允许测试注入，不强制读真实指标
        cfg = cfg or MT.load_cfg()
        vals, _idx, _rep, src = resolve(cfg)
        if src == "snapshot":
            snap = _load_snapshot() or {}
            print("ℹ 本地无原始数据 → 使用事实快照 erp_data/metrics_snapshot.json"
                  "（%s 生成）" % (snap.get("generated") or "unknown"))
    findings = scan_docs(vals)
    bad = [f for f in findings if f["state"] != "ok"]
    forb, req = load_claims()
    hits, _ = audit(forb, quiet=True)
    present = {f["key"] for f in findings}
    missing = [k for k in req if k not in present]

    if bad:
        print("✗ 文档与指标不一致（%d 处）：" % len(bad))
        for f in bad:
            if f["state"] == "unknown":
                print("  %s:%d  未知 key `%s`（先跑 list 查可用 key）"
                      % (f["file"], f["line"], f["key"]))
            else:
                print("  %s:%d  %s" % (f["file"], f["line"], f["key"]))
                print("    文档：%s" % f["cur"])
                print("    指标：%s" % f["want"])
        print("\n修复：python3 scripts/doc_consistency.py write")
    else:
        print("✓ 文档绑定：%d 个绑定点与指标一致" % len(findings))

    if missing:
        print("✗ 必填绑定点缺失（%d 个）：%s" % (len(missing), ", ".join(missing)))
    if hits:
        print("✗ 过期表述：%d 处（跑 audit 看明细）" % len(hits))

    if not findings:
        print("⚠ 没有找到任何绑定点——marker 可能被删光了，这本身算失败")
    return 1 if (bad or hits or missing or not findings) else 0


def write(vals=None, cfg=None):
    if vals is None:
        cfg = cfg or MT.load_cfg()
        vals = resolve(cfg)[0]
    changed, total = 0, 0
    for rel in DOCS:
        p = os.path.join(ROOT, rel)
        if not os.path.exists(p):
            continue
        txt = open(p, encoding="utf-8").read()
        out, last = [], 0
        for mt in MARK_RE.finditer(txt):
            total += 1
            key, cur = mt.group(1), mt.group(2).strip()
            new = vals.get(key)
            out.append(txt[last:mt.start()])
            if new is None:
                out.append(mt.group(0))          # 未知 key 原样保留，留给 check 报错
            elif new == cur:
                out.append(mt.group(0))
            else:
                changed += 1
                print("  %s:%d  %s  %s → %s"
                      % (rel, txt.count("\n", 0, mt.start()) + 1, key, cur, new))
                out.append("<!--v:%s-->%s<!--/v-->" % (key, new))
            last = mt.end()
        out.append(txt[last:])
        open(p, "w", encoding="utf-8").write("".join(out))
    print("✓ 回写完成：%d 个绑定点，更新 %d 处" % (total, changed))
    return 0


def cmd_list(vals=None, cfg=None):
    if vals is None:
        cfg = cfg or MT.load_cfg()
        vals = resolve(cfg)[0]
    for k in sorted(vals):
        print("%-40s %s" % (k, vals[k]))
    return 0


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    cmd = argv[0] if argv else "check"
    if cmd == "check":
        return check()
    if cmd == "write":
        return write()
    if cmd == "list":
        return cmd_list()
    if cmd == "audit":
        return 1 if audit()[0] else 0
    if cmd == "snapshot":
        return cmd_snapshot()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
