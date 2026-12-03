#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""reconciliation.py — 批次进出对账（P1，2026-12-02）

治的病：一批 150 品跑完，脚本只打印 `发布=140 在售=137 fail=10`。140+10=150 对上了
就没人心慌；可要是 138+10=148，**少的 2 个去哪了没人知道**——可能在过闸被拒、可能
认领失败、可能 edit 阶段报错被 `continue` 跳过，跳过就只留一行日志，跑完滚没了。

**静默丢行比失败危险**：失败会进 fail 桶被人看见，丢行不会。README 里自己踩过一次
（162/169 报 95.9%，正确分母是 163），根因也是「没有结构逼你解释差额是谁」。

只做一件事：把每一段的「进 → 出」摆出来，**每一格差额都必须点名到货源 ID + 原因桶**；
点不出来就标 UNEXPLAINED 并退出码 1。

## 分层口径（2026-12-02 定，别混）

前三段是**波次级**（一个 driver 日志 = 一波，锚定一份 precheck 报告）：
  ① 候选 = 过闸 + 弃（按 A/B/C/D 原因桶）+ 达标跳过（skipped_by_target）
  ② 过闸 = edit过 + edit败 + 未进入
  ③ edit过 = 闸门过 + 闸门败 + 未进入
第四段是**批次级**（平台状态只有一份，不分波）：
  ④ 闸门过 = 平台在售 + 已发未激活 + 状态未知（UNKNOWN 不进失败分母）

没锚定报告的 driver 日志**不参与 ①②③ 对账**，单列「未对账」——把「日志与报告覆盖的池
不一致」和「真的丢了品」分开，否则每次多波次重跑都会刷一堆假警报（12-02 实测踩过）。

用法：
  python3 scripts/reconciliation.py --run 20261126_my10c
  python3 scripts/reconciliation.py --all --json erp_data/_run/reconciliation.json
退出码：0 恒等式成立 / 1 有 UNEXPLAINED 差额 / 2 输入问题
"""
import argparse
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

RE_RUN = re.compile(r"\[driver\] run=(\S+)")
RE_REPORT = re.compile(r"报告 → (\S+\.json)")
RE_EDIT = re.compile(r"^\[edit\] (\d+) (✓|✗)")
RE_GATE = re.compile(r"^\[gate\] (\d+) (✓|✗)")
RE_PUBLISH = re.compile(r"^\[publish\]")
RE_STATUS = re.compile(r"\[status\]\s+offer=(\d+).*?ON_SALE=(yes|no)")
RE_STOP = re.compile(r"未加 --publish")

# 弃品原因码前缀 → 人话桶名（A=来源/主图 B=可发布性 C=图片判级 D=类目与商品卡质量）
REASON_BUCKETS = [("A", "A 来源/主图硬伤"), ("B", "B 可发布性（SKU/价/重量）"),
                  ("C", "C 图片判级"), ("D", "D 类目与商品卡质量")]


def reason_bucket(reason):
    r = (reason or "").strip()
    for code, name in REASON_BUCKETS:
        if r.startswith(code):
            return name
    return "X 未归桶"


def _oid(x):
    """precheck 报告的 ok 是**整条 item dict**，dropped 也是 dict；统一取 offer_id。"""
    if isinstance(x, dict):
        return str(x.get("offer_id") or x.get("id") or "")
    return str(x)


def parse_driver(text):
    out = dict(run=None, report=None, edit_ok=[], edit_fail=[], gate_ok=[], gate_fail=[],
               published_attempt=False, stopped=False, status_on_sale=[], status_off=[])
    for raw in (text or "").splitlines():
        line = raw.strip()
        m = RE_RUN.search(line)
        if m and not out["run"]:
            out["run"] = m.group(1)
        m = RE_REPORT.search(line)
        if m and not out["report"]:
            out["report"] = m.group(1)
        m = RE_EDIT.match(line)
        if m:
            (out["edit_ok"] if m.group(2) == "✓" else out["edit_fail"]).append(m.group(1))
            continue
        m = RE_GATE.match(line)
        if m:
            (out["gate_ok"] if m.group(2) == "✓" else out["gate_fail"]).append(m.group(1))
            continue
        if RE_PUBLISH.match(line):
            out["published_attempt"] = True
        if RE_STOP.search(line):
            out["stopped"] = True
        m = RE_STATUS.search(line)
        if m:
            (out["status_on_sale"] if m.group(2) == "yes" else out["status_off"]).append(m.group(1))
    return out


def load_report(path):
    try:
        d = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict):
        return None
    ok = [_oid(x) for x in (d.get("ok") or [])]
    sk = d.get("skipped_by_target") or 0
    return dict(total=d.get("total"),
                ok=[x for x in ok if x],
                dropped=list(d.get("dropped") or []),
                skipped=(len(sk) if isinstance(sk, list) else int(sk)))


def find_report(rel, root=ROOT):
    """driver 日志里的报告路径可能是相对 skill 根，也可能是裸文件名。"""
    if not rel:
        return None
    for c in [os.path.join(root, rel),
              os.path.join(root, "erp_data", "_run", "precheck", os.path.basename(rel)),
              os.path.join(root, rel.lstrip("./"))]:
        if os.path.exists(c):
            return c
    return None


def load_onsale(path):
    try:
        d = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d.get("results") or {}


def bucket_dropped(dropped):
    """弃品按原因码归桶，返回 {桶名: [offer_id,...]}。一条弃因进一个桶（取首个原因码）。"""
    by = {}
    for d in dropped:
        oid = _oid(d)
        reasons = (d.get("reasons") or []) if isinstance(d, dict) else []
        b = reason_bucket(reasons[0] if reasons else "")
        by.setdefault(b, []).append(oid)
    return by


def reconcile_wave(drv, rep):
    """一波（一个 driver 日志 + 一份报告）的 ①②③ 对账。返回 (rows, gaps, identities)。"""
    rows, gaps, ids = [], [], []
    if not rep:
        return rows, gaps, ids

    total = rep.get("total")
    # 防御性归一：报告里的 ok 可能是整条 dict（load_report 已归一，但别假设调用方都走过）
    ok_ids = [x for x in (_oid(y) for y in (rep.get("ok") or [])) if x]
    dropped = rep.get("dropped") or []
    _sk = rep.get("skipped")
    if _sk is None:
        _sk = rep.get("skipped_by_target") or 0      # 兼容未归一化的原始报告
    skipped = len(_sk) if isinstance(_sk, list) else int(_sk)
    if total is None:
        total = len(ok_ids) + len(dropped) + skipped

    by = bucket_dropped(dropped)
    rows.append(("① 候选 → 过闸", total, len(ok_ids),
                 "弃 %d（%s）；达标跳过 %d"
                 % (len(dropped),
                    "；".join("%s %d" % (k, len(v)) for k, v in sorted(by.items())) or "—",
                    skipped)))
    accounted = len(ok_ids) + len(dropped) + skipped
    ids.append(dict(name="候选 = 过闸 + 弃 + 达标跳过", ok=(total == accounted),
                    detail="%s = %s + %s + %s" % (total, len(ok_ids), len(dropped), skipped)))
    if isinstance(total, int) and total > accounted:
        gaps.append(dict(stage="① 候选 → 过闸", ids=[],
                         why="%d 个候选在报告里没有任何 ID 归属（报告未记录，无法点名）"
                             % (total - accounted)))

    edited = set(drv["edit_ok"]) | set(drv["edit_fail"])
    if ok_ids and edited:
        unentered = set(ok_ids) - edited
        rows.append(("② 过闸 → edit", len(ok_ids), len(drv["edit_ok"]),
                     "edit 败 %d；未进入 edit %d%s"
                     % (len(drv["edit_fail"]), len(unentered),
                        "（" + ",".join(sorted(unentered)[:6]) + "）" if unentered else "")))
        if unentered:
            gaps.append(dict(stage="② 过闸 → edit", ids=sorted(unentered),
                             why="过闸了但这一波日志里没有 edit 记录：被 continue 吞掉或流程中断"))
        # 判定式刻意写成「未进入必须为 0」而不是加减法：
        # 日志常是多波累计（edit 数 > 本报告 ok 数），加减法会永远不成立，
        # 而真正要防的是「过闸了却没有任何 edit 记录」。多出来的 edit 只是池更大。
        extra = set(drv["edit_ok"]) - set(ok_ids)
        ids.append(dict(name="过闸品全部有 edit 记录",
                        ok=(len(unentered) == 0),
                        detail="过闸 %d｜有 edit 记录 %d｜无记录 %d｜日志多出（多波累计）%d"
                               % (len(ok_ids), len(set(drv["edit_ok"]) & set(ok_ids)),
                                  len(unentered), len(extra))))

    if drv["gate_ok"] or drv["gate_fail"]:
        missed = set(drv["edit_ok"]) - set(drv["gate_ok"]) - set(drv["gate_fail"])
        rows.append(("③ edit → 闸门", len(drv["edit_ok"]), len(drv["gate_ok"]),
                     "闸门败 %d；未进入闸门 %d%s"
                     % (len(drv["gate_fail"]), len(missed),
                        "（" + ",".join(sorted(missed)[:6]) + "）" if missed else "")))
        if missed:
            gaps.append(dict(stage="③ edit → 闸门", ids=sorted(missed),
                             why="edit 成功了但没进闸门：日志缺失或异常退出"))
        ids.append(dict(name="edit过品全部有闸门记录",
                        ok=(len(missed) == 0),
                        detail="edit过 %d｜闸门过 %d｜闸门败 %d｜无记录 %d"
                               % (len(drv["edit_ok"]), len(drv["gate_ok"]),
                                  len(drv["gate_fail"]), len(missed))))
    elif drv["edit_ok"]:
        rows.append(("③ edit → 闸门", len(drv["edit_ok"]), 0,
                     "这一波日志没有闸门记录（可能被拆到后续日志，见批次级）"))
    return rows, gaps, ids


def reconcile_run(gate_ok, off, onsale):
    """批次级 ④：闸门通过 → 平台在售。平台状态只有一份，不按波拆。

    判定式用「快照必须有记录」而不是加减法：在售/未激活/未知 是同一集合的划分，
    加减法恒成立、没有信息量。真正会出问题的是「闸门过了但快照里根本没查过它」。
    """
    gate = set(gate_ok)
    if not gate:
        return [], [], []
    snap = set((onsale or {}).keys())
    act = {k for k, v in (onsale or {}).items() if (v or {}).get("on_sale")}
    final, offf = gate & act, gate & set(off)
    unknown = (gate & snap) - final - offf
    absent = gate - snap
    rows = [("④ 闸门 → 平台在售（批次级）", len(gate), len(final),
             "已发未激活 %d；状态未知 %d；快照未覆盖 %d（UNKNOWN 不进失败分母）"
             % (len(offf), len(unknown), len(absent)))]
    ids = [dict(name="闸门通过品全部有平台状态记录",
                ok=(len(absent) == 0),
                detail="闸门过 %d｜在售 %d｜未激活 %d｜未知 %d｜未查询 %d"
                       % (len(gate), len(final), len(offf), len(unknown), len(absent)))]
    gaps = []
    if absent:
        gaps.append(dict(stage="④ 闸门 → 平台在售", ids=sorted(absent),
                         why="这些品闸门过了但不在在售快照里：没查过，等于状态未知"))
    return rows, gaps, ids


def load_driver_logs(run_dir):
    out = []
    for p in sorted(glob.glob(os.path.join(run_dir, "driver*.log"))):
        try:
            out.append((p, open(p, encoding="utf-8", errors="replace").read()))
        except OSError:
            continue
    return out


def run_one(run_dir, onsale, name=None):
    logs = load_driver_logs(run_dir)
    if not logs:
        return None
    rows, gaps, idents, waves, unr = [], [], [], [], []
    gate_all, off_all, run = set(), set(), None
    for path, text in logs:
        drv = parse_driver(text)
        run = run or drv["run"]
        gate_all |= set(drv["gate_ok"])
        off_all |= set(drv["status_off"])
        rp = find_report(drv["report"])
        rep = load_report(rp) if rp else None
        if rep:
            r, g, i = reconcile_wave(drv, rep)
            rows += r
            gaps += g
            idents += i
            waves.append(dict(log=os.path.relpath(path, ROOT),
                              report=os.path.relpath(rp, ROOT),
                              candidates=rep.get("total"), ok=len(rep.get("ok") or [])))
        else:
            unr.append(dict(log=os.path.relpath(path, ROOT),
                            edit=len(drv["edit_ok"]) + len(drv["edit_fail"]),
                            why=("日志无 precheck 报告引用" if not drv["report"]
                                 else "报告文件不存在：%s" % drv["report"])))
    r4, g4, i4 = reconcile_run(gate_all, off_all, onsale)
    rows += r4
    gaps += g4
    idents += i4
    return dict(run=name or run or os.path.basename(run_dir),
                logs=[os.path.relpath(p, ROOT) for p, _ in logs],
                waves=waves, unreconciled=unr,
                rows=rows, gaps=gaps, identities=idents,
                ok=all(i["ok"] for i in idents) and not gaps)


def render(res):
    L = ["## %s" % res["run"], ""]
    if res["waves"]:
        L.append("已锚定报告的波次：")
        for w in res["waves"]:
            L.append("- `%s` ← `%s`（候选 %s → 过闸 %s）"
                     % (w["log"], w["report"], w["candidates"], w["ok"]))
    if res["unreconciled"]:
        L.append("")
        L.append("未对账日志（无报告锚点，只报数不判对错）：")
        for u in res["unreconciled"]:
            L.append("- `%s`：edit 记录 %d 条｜%s" % (u["log"], u["edit"], u["why"]))
    L += ["", "| 阶段 | 进 | 出 | 差额说明 |", "|---|---|---|---|"]
    for st, i, o, note in res["rows"]:
        L.append("| %s | %s | %s | %s |" % (st, "—" if i is None else i,
                                           "—" if o is None else o, note))
    if res["identities"]:
        L += ["", "| 恒等式 | 结果 | 明细 |", "|---|---|---|"]
        for it in res["identities"]:
            L.append("| %s | %s | %s |" % (it["name"], "✓" if it["ok"] else "✗", it["detail"]))
    if res["gaps"]:
        L += ["", "**UNEXPLAINED（静默丢行）**："]
        for g in res["gaps"]:
            if g["ids"]:
                L.append("- %s：%d 个 → %s" % (g["stage"], len(g["ids"]),
                                              ",".join(g["ids"][:8])))
            else:
                L.append("- %s：%s" % (g["stage"], g["why"]))
    return L


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default="", help="批次名，如 20261126_my10c")
    ap.add_argument("--all", action="store_true", help="扫描 erp_data/_run 下全部批次")
    ap.add_argument("--json", default="")
    ap.add_argument("--onsale", default=os.path.join(ROOT, "erp_data", "onsale_snapshot.json"))
    a = ap.parse_args(argv)

    onsale = load_onsale(a.onsale)
    results = []
    if a.run:
        d = os.path.join(ROOT, "erp_data", "_run", a.run)
        if not os.path.isdir(d):
            print("[recon] ✗ 批次目录不存在：%s" % d, file=sys.stderr)
            return 2
        r = run_one(d, onsale, a.run)
        if r:
            results.append(r)
    else:
        for d in sorted(glob.glob(os.path.join(ROOT, "erp_data", "_run", "*"))):
            if os.path.isdir(d):
                r = run_one(d, onsale)
                if r:
                    results.append(r)

    if not results:
        print("[recon] ✗ 没找到含 driver 日志的批次", file=sys.stderr)
        return 2

    L = ["# 批次进出对账（P1）", "",
         "> 每格差额必须点名到货源 ID 与原因桶；点不出来 = UNEXPLAINED = 静默丢行。", ""]
    for r in results:
        L += render(r) + [""]
    print("\n".join(L))

    bad = [r for r in results if not r["ok"]]
    if a.json:
        os.makedirs(os.path.dirname(a.json), exist_ok=True)
        json.dump(dict(generated=__import__("time").strftime("%Y-%m-%dT%H:%M:%S"),
                       runs=results, runs_total=len(results),
                       runs_ok=len(results) - len(bad),
                       unexplained=sum(len(r["gaps"]) for r in results)),
                  open(a.json, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("\n[recon] json → %s" % os.path.relpath(a.json, ROOT))
    if bad:
        print("\n[recon] ✗ %d/%d 个批次有 UNEXPLAINED 差额或恒等式不成立"
              % (len(bad), len(results)), file=sys.stderr)
        return 1
    print("\n[recon] ✓ %d 个批次恒等式全部成立" % len(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
