#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fix_titles.py — 已发布标题的 B2B 词治理（2026-12-03，存量出口）。

定位：前置规则（title_rules + ttl_edit 终检 + make_waves 屏蔽）管**增量**；
本工具管**存量**——把历史上已经漏出去的脏标题找出来、给出改写候选与
`ttl_edit --title-only` 命令。默认只读报告；命令须人工确认后执行（写操作纪律）。

用法：
  python3 scripts/site_goods.py list --platform tiktok --page-size 200 \
      --out erp_data/_run/sg_all_<date>.json          # 先拉平台快照
  python3 scripts/fix_titles.py audit --sg erp_data/_run/sg_all_<date>.json
  python3 scripts/fix_titles.py plan --sg ... --site MY   # 出改写候选+命令（不执行）
退出码：0 无脏标题 / 1 有（提醒跟进）。
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import title_rules as TR  # noqa: E402

SHOPS = {"MY": "JingShanShop-MY", "TH": "JingShanShop-TH", "VN": "JingShanShop-VN"}

# ── AI 总结超长标题（2026-12-03 用户拍板固化为规则）──────────────────
# 规则：清洗后仍 >90 字符的标题**不截断**——截断产生半截词。改为让 LLM 总结
# 成合规新标题，候选必须过确定性四重校验（不合格即转人工，不放水）：
#   ① scan_pub 无命中  ② 无汉字  ③ 25-90 字符  ④ MY=热搜词根≥3 / TH=品类词保留提示人审
# 引擎复用 llm_client（OpenAI 兼容）。本 skill 的 key 在 .env 的 DASHSCOPE_API_KEY，
# 自动桥到百炼 compatible-mode（qwen-plus）；无 key → 保持原「转人工」行为。
MY_ROOTS_HINT = "apron, dapur, rumah, wanita, kanvas, poket, tali, tahan, lasak, kerja, comel, baju, memasak"


def _llm_conf():
    """llm_client.chat_json 内部自读 conf()/环境变量，桥接必须在调用前写入 env。"""
    import llm_client as L
    c = L.conf()
    if c["key"]:
        return c
    dk = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    if dk:
        os.environ["TT_LLM_API_KEY"] = dk
        os.environ.setdefault("TT_LLM_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")
        os.environ.setdefault("TT_LLM_MODEL", "qwen-plus")
        return L.conf()
    return c


def find_source_title(outer_id):
    """货源 ID → 1688 中文原标题（发布日志列，给 LLM 当商品事实依据）。"""
    import csv as _csv
    import glob as _glob
    for f in _glob.glob("erp_data/**/tiktok_logs*.csv", recursive=True):
        try:
            for r in _csv.DictReader(open(f, encoding="utf-8-sig")):
                if str(r.get("货源ID")) == str(outer_id) and (r.get("标题") or "").strip():
                    return r["标题"].strip()
        except Exception:
            continue
    return ""


def llm_summarize_title(title, site, outer_id=None, feedback=""):
    """→ (title_or_None, note)。生成候选；调用失败/结构不合=返回 None 转人工。
    feedback：校验失败的确定性原因，重试轮带上（一次纠偏，不无限循环）。"""
    try:
        import llm_client as L
    except ImportError:
        return None, "llm_client 缺失"
    c = _llm_conf()
    if not c["key"]:
        return None, "无 LLM key（.env 未配），转人工"
    lang = {"MY": "马来语", "TH": "泰语", "VN": "越南语"}.get(site, "当地语言")
    roots = ""
    kw = os.path.join(ROOT, "config", "keywords", "%s.txt" % site.lower())
    if os.path.exists(kw):
        rs = [l.strip() for l in open(kw, encoding="utf-8")
              if l.strip() and not l.startswith("#")][:20]
        roots = "。可参考词根（**只有与商品实际相符才用**，凑无关词=平台违规堆砌）: " + ", ".join(rs)
    src = ""
    if outer_id:
        st = find_source_title(outer_id)
        if st:
            src = "\n商品事实（1688 货源原标题，品类以此为准）: 「%s」" % st
    user = ("把下面这条 TikTok Shop %s 站家居商品标题**总结**成合规新标题。硬约束："
            "1) 自然短语「品类词+属性+人群/场景」，≤2 个逗号或不用逗号，禁止流水账堆砌；"
            "2) %s；3) 25-90 字符；4) 不得含 B2B/地理/促销词（义乌/批发/工厂/跨境/热销/"
            "hot sale/laris/ขายร้อน 等）；5) 不得含竞品平台名；6) 保留核心品类词与最显著卖点，"
            "删除营销修饰；7) 在符合商品事实前提下，标题应自然包含 ≥3 个当地高频搜索词根"
            "（围裙类示例：Apron Dapur Rumah Wanita 即命中 4 个）。%s%s"
            "\n只输出 JSON：{\"title\": \"...\"}\n原标题: \"%s\"%s"
            % (site, lang, roots,
               ("\n上一轮候选被拒原因（务必修正）: " + feedback + "。") if feedback else "",
               title, src))
    r = L.chat_json("你是 TikTok Shop 商品标题优化器，只输出 JSON。", user,
                    model=c["model"], transport=None)
    if not r.get("ok"):
        return None, "LLM 调用失败(%s)" % r.get("status")
    t = str((r.get("data") or {}).get("title") or "").strip()
    return (t or None), ("model=%s" % c["model"])


def validate_candidate(t, site, title_zh_source=None):
    """确定性四重校验 → (ok, why)。绝不放行不合格候选。"""
    if not t:
        return False, "空"
    if TR.has_cjk(t):
        return False, "含汉字"
    hits = TR.scan_pub(t)
    if hits:
        return False, "含禁用词 %s" % [w for w, _ in hits]
    if not 25 <= len(t) <= 90:
        return False, "长度 %d 不在 25-90" % len(t)
    kw = os.path.join(ROOT, "config", "keywords", "%s.txt" % site.lower())
    if os.path.exists(kw) and site in ("MY", "TH", "VN"):
        rs = [l.strip().lower() for l in open(kw, encoding="utf-8")
              if l.strip() and not l.startswith("#")]
        low = t.lower()
        n = len({r for r in rs if r in low})
        if n < 3:
            return False, "%s 词根命中 %d < 3（%s表=%s）" % (
                site, n, site, "官方VERIFIED" if site == "MY" else "种子级,候选须语义贴题")
    return True, "ok"


def load_sg(path):
    d = json.load(open(path, encoding="utf-8"))
    return d["data"]["list"] if isinstance(d, dict) else d


def find_dirty(items, site=None):
    out = []
    for it in items:
        nick = it.get("sellerNick") or ""
        st = next((k for k, v in SHOPS.items() if v == nick), None)
        if site and st != site.upper():
            continue
        if st is None:
            continue  # 非本账号店铺（农家乐等）不参与
        t = it.get("itemAlias") or ""
        hits = TR.scan_pub(t)
        if hits or TR.has_cjk(t):
            out.append(dict(site=st, outer_id=str(it.get("outerId")),
                            num_iid=str(it.get("numIid")),
                            seller_id=str(it.get("sellerId") or ""),
                            title=t,
                            words=[w for w, _ in hits] + (["CJK"] if TR.has_cjk(t) else [])))
    return out


def propose_my(title, dirty):
    """MY 改写候选：剔除命中词 + 竞品平台词，再用词根表补齐到 ≥3 词根/≥40 字符。
    词根只从 config/keywords/my.txt 取（官方 VERIFIED 表），不编造新词。
    清洗后长度仍超 25-90 守卫的 → 返回 None（该品转人工重写，不给执行不了的命令）。"""
    t = title
    for w, _ in TR.scan_pub(t):
        t = re.sub(re.escape(w), " ", t, flags=re.I)
    banned = [l.strip().lower() for l in open(os.path.join(ROOT, "config", "banned_platform_words.txt"),
                                              encoding="utf-8") if l.strip() and not l.startswith("#")]
    for w in banned:
        t = re.sub(re.escape(w), " ", t, flags=re.I)
    t = re.sub(r"\s*,\s*(?=,|$)", " ", t)          # 悬空逗号
    t = re.sub(r"[,;]\s*(?=[,;])", " ", t)
    t = re.sub(r"\s+", " ", t).strip(" ,;")
    roots = [l.strip().lower() for l in open(os.path.join(ROOT, "config", "keywords", "my.txt"),
                                             encoding="utf-8") if l.strip() and not l.startswith("#")]
    low = t.lower()
    have = [r for r in roots if r in low]
    fill = [r for r in ("wanita", "dapur", "rumah") if r not in have]
    cand = (t + " " + " ".join(fill)).strip() if len(have) < 3 else t
    if len(cand) > 90:
        return None, have          # 超长=原标题本身是长串营销文，必须人工重写
    return cand, have + fill


def site_needs_human(via, site):
    # TH/VN：AI 候选过不了本地词根校验（无词表），标记「仅建议」，放行与否人工定
    return site != "MY" and via.startswith("AI总结")


def find_ttl_id(outer_id):
    """货源ID → 采集箱 ttl_id（扫全部 tiktok_list*.csv 快照，取任意命中——
    同一货源多快照 ttl_id 一致；查不到返回 None，由调用方提示刷新 ttl-list）。"""
    import csv as _csv
    import glob as _glob
    for f in _glob.glob("erp_data/**/tiktok_list*.csv", recursive=True):
        try:
            for r in _csv.DictReader(open(f, encoding="utf-8-sig")):
                if str(r.get("货源ID")) == str(outer_id) and (r.get("ttl_id") or "").strip():
                    return str(r["ttl_id"]).strip()
        except Exception:
            continue
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["audit", "plan"])
    ap.add_argument("--sg", required=True, help="site_goods list --out 落盘 json")
    ap.add_argument("--site", default="", help="MY/TH/VN（默认全部本账号店）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    items = load_sg(a.sg)
    dirty = find_dirty(items, a.site or None)
    if a.cmd == "audit":
        if a.json:
            print(json.dumps(dirty, ensure_ascii=False, indent=1))
        else:
            print("脏标题 %d 款（B2B/地理/促销词或汉字残留）：" % len(dirty))
            for x in dirty:
                print("  [%s] %s | %s | %s" % (x["site"], x["outer_id"], ",".join(x["words"]), x["title"][:60]))
        return 0 if not dirty else 1

    # plan：确定性清洗 → 仍超长走 AI 总结（12-03 规则）→ 四重校验 → 出 --title-only 命令
    print("改写计划（dry-run 默认；命令确认后再加 --save 执行）：")
    for x in dirty:
        cand, roots = propose_my(x["title"], x["words"]) if x["site"] == "MY" else (None, [])
        via = "确定性清洗"
        gen = None
        if cand is None and x["site"] in ("MY", "TH", "VN"):
            # 规则：清洗后仍 >90 字符 → 不截断，AI 总结成合规短标题（最多 2 轮：
            # 首轮不合格则带确定性拒因重试一次——词根计数是代码判的，反馈可靠）
            fb = ""  # ruff F821：attempt=2 读 fb，首轮失败分支的赋值在读取之后
            for attempt in (1, 2):
                gen, note = llm_summarize_title(
                    x["title"], x["site"], x["outer_id"],
                    feedback=fb if attempt == 2 else "")
                okc, why = validate_candidate(gen, x["site"]) if gen else (False, note)
                if okc:
                    cand, via = gen, "AI总结(%s,第%d轮)" % (note, attempt)
                    break
                if gen:
                    fb = "上一轮 \"%s\" 被拒：%s" % (gen[:80], why)
                else:
                    fb = why
            if cand is None:
                if gen:
                    print("  [%s] %s ⚠AI 两轮候选不合格（最后拒因: %s），转人工。AI原文: %s"
                          % (x["site"], x["outer_id"], why, gen[:60]))
                else:
                    print("  [%s] %s ⚠转人工（%s）" % (x["site"], x["outer_id"], why))
                continue
        if cand is None:
            print("  [%s] %s ⚠转人工（清洗超限且 AI 不可用） 旧: %s"
                  % (x["site"], x["outer_id"], x["title"][:60]))
            continue
        ok = (not TR.scan_pub(cand)) and not TR.has_cjk(cand) and 25 <= len(cand) <= 90
        print("  [%s] %s %s via %s" % (x["site"], x["outer_id"], "✓" if ok else "⚠需人工复核", via))
        print("     旧: %s" % x["title"][:70])
        print("     新: %s" % cand[:90])
        if ok:
            seller = x.get("seller_id") or "<SELLER_ID>"
            print('     命令: python3 scripts/site_goods.py update-title --num-iid %s --seller %s --title "%s" --save'
                  % (x["num_iid"], seller, cand))
            print("     （草稿侧可顺带同步: python3 scripts/ttl_edit.py --ttl-id %s --title-only --title \"%s\" --save）"
                  % (find_ttl_id(x["outer_id"]) or "<ttl_id>", cand))
    return 0 if not dirty else 1


if __name__ == "__main__":
    sys.exit(main())
