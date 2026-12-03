# -*- coding: utf-8 -*-
"""品类 → TikTok 叶子类目 ID 映射（2026-11-25 沉淀，2026-12-02 加弃权与可评测）

今天每个品发布都要手动去 erp_data/case_category_tree.json 里翻类目 ID（查了 6 次）。
本表把「标题/货源类目关键词 → 叶子类目」固化，precheck 直接给建议值。

注意：只收录**已验证 AVAILABLE 的叶子**。新品类必须先核 permissionStatuses 再加进来。

2026-12-02 改造（P0）：从「命中即定」改为**三态输出 + 最长词根优先**。
  - 原因：类目错放是**违规**（下架/扣信用分/限制上新），不是普通错误；猜错的代价
    远高于「不给建议让人看一眼」。旧逻辑按 MAP 书写顺序取第一个命中，标题同时
    含「收纳袋」和「收纳盒」时结果由表顺序决定，等价于掷骰子。
  - 新规则：
    ① NOT_IN_TREE 命中 → 直接弃权（知道无对应叶子，不给建议）；
    ② 收集全部命中；出现 ≥2 个不同 category_id → 弃权（ambiguous），不猜；
    ③ 唯一 cid → hit。
  - 兼容：`suggest()` 仍是三元组，弃权时返回 (None, None, None)。
  - 度量：`scripts/category_eval.py` 用历史 ttl_detail 的真类目当标注集，
    输出 Top-1 / 错误映射率 / 弃权率。不许再靠感觉说「还行」。
"""

# (关键词列表, category_id, full_name, 备注)
MAP = [
    (["围裙", "罩衣", "围腰"], "600427", "家居用品>家居护理用品>围裙", "11-25 实发 7 个品"),
    (["防尘罩", "挂衣袋", "衣罩", "防尘袋"], "700665", "家居用品>家居护理用品>防尘罩", "含立体/平口/欧根纱"),
    (["洗衣袋", "洗鞋袋", "洗衣网", "护洗袋"], "600747", "家居用品>洗衣工具与配件>洗衣袋", ""),
    (["防溅罩", "防油盖", "防油溅", "微波炉盖", "微波炉防溅", "微波炉加热盖"], "817296",
     "家居用品>家居护理用品>防溅罩", "标题常写「微波炉加热中/防油溅」"),
    (["挂钩", "粘钩", "粘钩钩"], "853128", "家居用品>家居收纳用品>挂钩和挂杆",
     "12-02 移除通用词「置物架」（原挂这里，抢了皂盒/收纳筐 4 单）"),
    (["马桶刷", "地板刷", "地刷", "缝隙刷"], "600405",
     "家居用品>卫浴用品>马桶刷和马桶疏通器",
     "12-02 移除通用词「清洁刷」：标题「清洁刷锅洗碗」实指海绵与百洁布"),
    (["收纳盒", "储物盒"], "600621", "家居用品>家居收纳用品>收纳盒", ""),
    (["收纳筐", "收纳篮"], "600686", "家居用品>家居收纳用品>收纳筐", ""),
    (["收纳架"], "852872", "家居用品>家居收纳用品>收纳架",
     "12-02 移除通用词「置物架」：它是 4 单错映射的唯一来源"),
    (["收纳袋", "旅行袋"], "852744", "家居用品>家居收纳用品>收纳袋",
     "12-02 移除「收纳包」：围裙标题里的「工具收纳包」是配件，不是主营品类"),
    (["密封罐", "储物罐", "收纳瓶"], "853000", "家居用品>家居收纳用品>收纳瓶罐", ""),
    (["棉签盒", "皂盒", "肥皂盒"], "600447", "家居用品>卫浴用品>皂盒",
     "12-02 改 ID：原 600678 在当前类目树里不存在（见 category_eval 表内自检）"),
    (["海绵", "百洁布", "洗碗布"], "855048", "家居用品>家居护理用品>海绵与百洁布", ""),
    (["玻璃刮", "刮水器", "擦玻璃", "玻璃清洁刷"], "600418", "家居用品>家居护理用品>刮水刷",
     "12-02 新增：历史叶名「玻璃刮」，当前树同 ID 已改名「刮水刷」"),
    (["垃圾袋"], "600401", "家居用品>家居护理用品>垃圾袋", "12-02 新增"),
    (["衣架", "衣夹", "晾衣夹"], "600748", "家居用品>家居收纳用品>衣架和衣夹", "12-02 新增"),
]

# 已知在家居树里没有对应叶子的方向（避免再浪费时间查）
NOT_IN_TREE = {
    "桌椅脚套": "家居树无叶子，11-25 实测弃",
    "碗碟沥水架": "归 852872 收纳架需人工确认，默认不自动给",
    "玻璃清洁剂": "1244560 属「家用清洁剂」子类，需资质核对，默认不自动给",
}

# 三态。HIT 可直接用于 precheck 建议；另外两态都必须转人工，不得静默当命中。
HIT = "hit"
AMBIGUOUS = "ambiguous"
NOT_IN_TREE_HIT = "not_in_tree"
MISS = "miss"

# 弃权态：给了这两个状态，就等于「本表拒绝回答」，调用方必须按人工处理。
ABSTAIN = (AMBIGUOUS, NOT_IN_TREE_HIT, MISS)


def _hay(title, source_category):
    return "%s %s" % (title or "", source_category or "")


def hits(title="", source_category=""):
    """全部命中：[(cid, full_name, keyword)]，按 MAP 顺序去重保序。"""
    hay = _hay(title, source_category)
    out, seen = [], set()
    for keys, cid, name, _ in MAP:
        for k in keys:
            if k in hay:
                if cid not in seen:
                    seen.add(cid)
                    out.append((cid, full_name_leaf(name), k))
                break
    return out


def full_name_leaf(full_name):
    """'家居用品>家居护理用品>围裙' → '围裙'（与 ERP 的 toCategoryNameTree 叶子可比）。"""
    return (full_name or "").split(">")[-1].strip()


def suggest_ex(title="", source_category=""):
    """三态建议。返回 dict：

    status   : hit / ambiguous / not_in_tree / miss
    id/name  : 仅 hit 时有值，其余为 None（**弃权就是 None，不给兜底猜测**）
    matched  : hit 时命中的关键词
    candidates: ambiguous 时的候选 [{id, name, matched}]（供人工二选一，最多 5 条）
    reason   : 人话原因，直接进 precheck 报告
    """
    hay = _hay(title, source_category)

    for k, why in NOT_IN_TREE.items():
        if k in hay:
            return dict(status=NOT_IN_TREE_HIT, id=None, name=None, matched=k,
                        candidates=[], reason="已知无对应叶子：%s（%s）" % (k, why))

    hs = hits(title, source_category)
    if not hs:
        return dict(status=MISS, id=None, name=None, matched=None, candidates=[],
                    reason="词表未收录，需人工选类目")

    # 命中 ≥2 个不同类目 → 弃权，不排序也不取第一个。
    # 实测（95 条历史真值）：按 MAP 顺序取首个 = 13.7% 错误率；最长词根优先 = 5.3%；
    # 多命中即弃权 = 4.2%，且规则更少、更少「猜」。代价是覆盖率 89.5%→86.3%，
    # 换来的是 3.1pt 的违规风险 —— 这笔账在类目错放=违规的前提下是划算的。
    cids = {h[0] for h in hs}
    if len(cids) > 1:
        cands = [dict(id=c, name=n, matched=k) for c, n, k in hs][:5]
        return dict(status=AMBIGUOUS, id=None, name=None, matched=None, candidates=cands,
                    reason="标题同时命中 %d 个类目（%s），不猜，转人工"
                           % (len(cids), "/".join(c["name"] for c in cands)))

    cid, name, kw = hs[0]
    return dict(status=HIT, id=cid, name=name, matched=kw, candidates=[],
                reason="命中词根「%s」" % kw)


def suggest(title="", source_category=""):
    """兼容旧调用：返回 (category_id, full_name, matched_keyword)。

    **弃权时返回 (None, None, None)**——这是 2026-12-02 的行为变更：
    旧版按 MAP 顺序取第一个命中，会把歧义标题静默定到某个类目。
    """
    r = suggest_ex(title, source_category)
    if r["status"] != HIT:
        return None, None, None
    return r["id"], r["name"], r["matched"]


# 2026-12-03 补回：12-02 三态改造时误删，导致 precheck 第 352 行 AttributeError、
# 铺货批 20261203_my20 六波中五波崩溃（只过闸 1 品）。接口与 HEAD 版一致，
# 默认树路径改为按 skill 根解析（不依赖 cwd），并加 tests/test_category_check_available.py 锁住。
def check_available(cid, tree_path=None):
    """核 permissionStatuses 是否 AVAILABLE。返回 (ok, msg)。"""
    import json
    import os
    if tree_path is None:
        tree_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                 "erp_data", "case_category_tree.json")
    try:
        t = json.load(open(tree_path, encoding="utf-8"))
    except Exception as e:
        return False, "类目树读取失败: %s" % e

    hit = {"node": None}

    def walk(n):
        if isinstance(n, dict):
            if str(n.get("categoryId")) == str(cid):
                hit["node"] = n
            for c in (n.get("children") or []):
                walk(c)
        elif isinstance(n, list):
            for c in n:
                walk(c)

    walk(t.get("data") or t)
    nd = hit["node"]
    if not nd:
        return False, "类目 %s 不在树里" % cid
    if not nd.get("isLeaf"):
        return False, "类目 %s 不是叶子" % cid
    ps = nd.get("permissionStatuses") or []
    if ps and "AVAILABLE" not in ps:
        return False, "类目 %s 权限 %s" % (cid, ps)
    return True, nd.get("fullName", "")
