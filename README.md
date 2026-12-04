# tiktok-light-listing

> **把 TikTok Shop 跨境铺货的六段人工链路，压成一条可授权、可回滚、可自诊断的流水线。**
>
> 单店实测：**<!--v:L1/有效批次单耗中位数-->5.68<!--/v--> 分钟/品**（行业人工口径 15–20 分钟/品）· 平台在售率 **<!--v:L0/端到端在售率-->99.4%（162/163）<!--/v-->** · 首次发布成功率 **<!--v:L0/首次发布成功率-->96.9%（94/97）<!--/v-->** · 离线回归 **<!--v:n/tests-->619<!--/v--> 项**
>
> 差异点不是「能自动发」，而是**发失败能自己诊断到根因、只修白名单内的确定性错误、拿不准就交回人**：50 条 golden set 上安全弃权 100%、无依据修改 0。

![format](https://img.shields.io/badge/format-Agent%20Skill-6E4AFF)
![python](https://img.shields.io/badge/python-3.8%2B-3776AB)
![tests](https://img.shields.io/badge/offline%20tests-passing-brightgreen)
![eval](https://img.shields.io/badge/golden%20eval-50%20cases%20%C2%B7%208%20metrics-brightgreen)
![deps](https://img.shields.io/badge/dependencies-stdlib%20only-success)
![license](https://img.shields.io/badge/license-MIT-blue)

---

## 0. 三十秒看懂

| 维度 | 内容 |
|---|---|
| **问题** | 1688 一件代发 → 国内货代 → TikTok 中转仓。单店铺 150 款，六个环节每环几十次手工点击，真正的大头是**逐张判定并清理 1688 素材里的中文 B2B 招商图** |
| **做法** | 判断归 LLM（整图质量判定/异常分析/编排决策），执行归 Python（<!--v:n/scripts-->95<!--/v--> 个脚本，核心零第三方依赖），两者只通过 CLI 契约耦合；**写线上必须人工点名** |
| **结果** | 在售 **<!--v:L0/端到端在售率-->99.4%（162/163）<!--/v-->**、首次成功率 **<!--v:L0/首次发布成功率-->96.9%（94/97）<!--/v-->**、含重试 **<!--v:L0/最终发布成功率-->99.0%（96/97）<!--/v-->**、返工率 **<!--v:L2/返工率-->11.4%（4/35）<!--/v-->**，全部有分母、可复算 |
| **可辩护** | 类目建议经 95 条历史真值评测，错误映射率 **<!--v:L4/类目映射错误率-->4.2%（4/95）<!--/v-->**；批次进出对账把差额点名到货源 ID（首跑抓到 1 条真丢行）；862 候选画像给出每个闸门拦截率——三个只读脚本，见 §2 L4-L6 |
| **可复现** | `python3 tests/run.py` → <!--v:n/tests-->619<!--/v--> 项离线测试，不联网、不需要 ERP 账号与 token |
| **未验证** | 成交 0 单（冷启动）、工具成本无账本、人工基线未自测 —— 见 §10，逐条列明不藏 |

**这套数字不靠人记**：README 里每个指标都是绑定点，值由 `scripts/metrics.py` 现算，`scripts/doc_consistency.py check` 不一致就红。机制见 §8.1。

## 1. 解决什么问题

跨境小卖家（1688 一件代发 → 国内货代 → TikTok 中转仓，店铺主营家居用品）铺 150 款商品，按行业公开的人工口径需 **<!--v:b/industry_lo-->15<!--/v-->–<!--v:b/industry_hi-->20<!--/v--> 分钟/品**（折 **<!--v:b/hours_lo-->37.5<!--/v-->–<!--v:b/hours_hi-->50.0<!--/v--> 小时**）。
口径来源与可信级别见 `config/metrics.yaml → baseline.*`：店小秘/数字酋长/马帮/妙手/货叮咚五家公开数据，**全部 THIRD_PARTY_ONLY（厂商自述，无可核原始研究）**，且离散度极大（10–60 分钟/品）。我们只用区间，不报单点，也不当实测基线。

低效的根源不是点击多，而是**判断密度**：每张 1688 图都要人看一眼「有没有中文水印、有没有 B2B 招商文案、要不要擦字、擦完像不像产品图」。这类判断不能靠 if-else 穷举，也不能全交给模型乱猜。

这个项目的回答是把**判断与执行拆开**：

- **Agent（LLM）**：任务理解、整图质量判定、异常分析、流程编排决策；
- **SKILL.md**：把业务规程写成 Agent 可执行的确定性规则——阶段输入/输出/成功条件、哪些自动、哪些必须人工授权；
- **Python CLI（<!--v:n/scripts-->95<!--/v--> 个脚本，核心零第三方依赖）**：闸门校验、定价计算、报文构造、写操作、回查——所有确定性逻辑；
- **ERP 接口**：真实数据采集与发布，未公开内部接口 + 官方 OAuth/MCP 通道分层使用；
- **人工接管**：登录、货代确认、发布授权、低置信度判定。

## 2. 结果（每项带分母，取不到就写 INSUFFICIENT_DATA）

### L0 交付：能不能稳定交出去

| 指标 | 值 | 口径 |
|---|---|---|
| 首次发布成功率 | **<!--v:L0/首次发布成功率-->96.9%（94/97）<!--/v-->** | 首次提交即 success 的货源 / 有发布记录的货源（按发布时间序，非 CSV 行序） |
| 最终发布成功率 | **<!--v:L0/最终发布成功率-->99.0%（96/97）<!--/v-->** | 含重试后 success / 同上 |
| 端到端在售率 | **<!--v:L0/端到端在售率-->99.4%（162/163）<!--/v-->** | 平台 `ACTIVATE` / 发布 success 且状态可判定 |
| 在售状态可判定率 | <!--v:L0/在售状态可判定率-->98.8%（163/165）<!--/v--> | 可判定 / 发布 success；查询失败 = UNKNOWN，**不进失败分母** |

> 在售数据来自 `verify_batch.py --all` 全量只读快照（2026-11-30T18:50），覆盖 169 个货源：ACTIVATE 162 / LOG_FAIL 4 / UNKNOWN 2 / SELLER_DEACTIVATED 1。
> **95.9%（162/169）是错的报法**——那是把发布失败算进分母的混口径。

### L1 效率：人效提了多少

| 指标 | 值 | 口径 |
|---|---|---|
| 有效批次单耗中位数 | **<!--v:L1/有效批次单耗中位数-->5.68<!--/v--> min/品** | 4 个有效批次（已剔除跨天账本与品数未知批次） |
| 编排提速倍数（内部 A/B） | <!--v:L1/编排提速倍数（内部 A/B）-->4.00×<!--/v--> | 同站点同目标 10 品，只切编排路径：15.93 → 3.98 min/品 |
| 提效倍数（vs 人工） | <!--v:L1/提效倍数（vs 人工）-->INSUFFICIENT_DATA<!--/v--> | 人工基线未自测；行业区间折算见 §3 |
| 单品行耗时（vs 人工） | <!--v:L1/单品行耗时（vs 人工）-->INSUFFICIENT_DATA<!--/v--> | 同上 |

**必须一起说的**：4.00× 是**自动化内部 A/B**（v1 逐品 → v2 driver 批量 + 抽样判图），**不是对人手的倍数**；对人手仍缺实测基线，不拿行业宣传口径顶替。

### L2 质量：快的同时有没有变糙

| 指标 | 值 | 口径 |
|---|---|---|
| 返工率 | **<!--v:L2/返工率-->11.4%（4/35）<!--/v-->** | 人工返工品 / 品数已知批次累计品（4 批）；含 D2 类目缺失、D6 翻译漂移 |
| 返工耗时/品 | <!--v:L2/返工耗时/品-->0.37<!--/v--> min | 返工人工分钟 / 同上分母 |
| 发布失败率 | <!--v:L2/发布失败率-->3.1%（3/97）<!--/v--> | 1 − 首次发布成功率（同分母） |

### L3 成本 / HIR 人机协作：一遍铺下来花多少钱、人还得插手几次

| 指标 | 值 | 口径 |
|---|---|---|
| 工具成本/品 | <!--v:L3/工具成本/品-->INSUFFICIENT_DATA<!--/v--> | 单价表已建（LinkFox 点/百炼次/Aidge 张，逐项带 VERIFIED 时间），**账本 `cost.jsonl` 为空**——下一批开始记 |
| 人工介入次数/品 | <!--v:HIR/人工介入次数/品-->0<!--/v--> | CP1/CP2 授权事件 / 有轨迹任务；当前批次走 driver 直发，**没经过 CP**，所以是 0 而不是「全自动」 |
| 人工在环分钟/品 | <!--v:HIR/人工在环分钟/品-->INSUFFICIENT_DATA<!--/v--> | Σ `wait_minutes` / 任务数；埋点 2026-11-30 补齐，尚无样本 |

> HIR 是 Agent 项目最该报的一项：**「自动化率」不等于「省了人」**。批量路径当前绕过人工检查点，所以这两格是空的——这是缺口，不是成绩。

### L4-L6 可辩护性（P0 映射 / P1 对账 / P2 闸门，2026-12-02 新增）

「能自动发」不是差异点，「发得对、丢行能查、拦得准」才是。这三层回答的都是"你怎么证明"：

| 层 | 指标 | 值 | 口径 |
|---|---|---|---|
| L4 映射 | 类目映射错误率 | **<!--v:L4/类目映射错误率-->4.2%（4/95）<!--/v-->** | 给了建议且 ID 不符 / 全部样本（历史 ttl_detail 真值，非人工标注）；**门禁 >5% 即红** |
| L4 映射 | 类目映射弃权率 | <!--v:L4/类目映射弃权率-->13.7%（13/95）<!--/v--> | 歧义 + 无叶子 + 未收录 / 全部；弃权吃人工但不算错 |
| L4 映射 | 类目映射 Top-1 | <!--v:L4/类目映射Top-1-->95.1%（78/82）<!--/v--> | 猜对 / 给建议（不含弃权） |
| L5 对账 | 对账批次合格率 | <!--v:L5/对账批次合格率-->70.0%（7/10）<!--/v--> | 恒等式全成立的批次 / 有 driver 日志的批次；差额必须点名到货源 ID + 原因桶 |
| L5 对账 | 每批静默丢行 | <!--v:L5/每批静默丢行-->0.3<!--/v--> | UNEXPLAINED 差额数 / 批次数；**目标 0**，现存 3 处已点名（见 reconciliation --all） |
| L6 闸门 | 候选过闸率 | <!--v:L6/候选过闸率-->25.6%（221/862）<!--/v--> | 过闸 / 候选（109 份 precheck 报告合计） |
| L6 闸门 | 图片闸门拦截率 C⑦ | <!--v:L6/图片闸门拦截率C7-->40.3%（347/862）<!--/v--> | 抽样预杀 / 候选；当前最大淘汰源，先查素材再怀疑阈值 |

L4 改造前后对比（同一套 95 条历史真值）：

| 改造项 | 改前 | 改后 |
|---|---|---|
| 错误映射率 | 13.7%（13/95） | **4.2%（4/95）** |
| Top-1（给建议内） | 84.2% | 94.1% |
| 「皂盒」类目 ID | 600678（**类目树里不存在**） | 600447（树内 AVAILABLE） |
| 歧义标题处理 | 按 MAP 顺序取第一个命中（等于掷骰子） | 命中 ≥2 类目 → 弃权转人工 |

L5 首跑就抓到一次真实丢行：my10b 的 `750277293130` 过闸后没有任何 edit 记录——
正是 SKILL.md 里记过的「手工补 5min」那次，之前只能靠人回忆，现在结构化点名。

完整报告：`python3 scripts/metrics.py report`（L4/L5/L6 层）；明细：
`scripts/category_eval.py` / `scripts/reconciliation.py` / `scripts/profile_source.py`。

完整报告（含批次趋势、失败原因分布、单价表）：`python3 scripts/metrics.py report`。

## 3. 价值换算（只用区间，不报单点倍数）

| 项 | 算法 | 结果 |
|---|---|---|
| 行业人工口径 | <!--v:b/industry_lo-->15<!--/v-->–<!--v:b/industry_hi-->20<!--/v--> min/品 | 公开来源区间，THIRD_PARTY_ONLY |
| 本流水线实测 | 有效批次中位数 | **<!--v:L1/有效批次单耗中位数-->5.68<!--/v--> min/品** |
| 单品格差 | 行业下限 − 实测 / 行业上限 − 实测 | <!--v:b/saved_lo-->9.3<!--/v-->–<!--v:b/saved_hi-->14.3<!--/v--> min |
| 折算倍数 | 行业区间 ÷ 实测 | **<!--v:b/ratio_lo-->2.64×<!--/v-->–<!--v:b/ratio_hi-->3.52×<!--/v-->** |
| 150 品一批 | 行业区间 | <!--v:b/hours_lo-->37.5<!--/v-->–<!--v:b/hours_hi-->50.0<!--/v--> 小时 → 本流水线约 <!--v:b/hours_this-->14.2<!--/v--> 小时 |

**这个倍数为什么写成区间**：行业数字全是厂商自述（卖 ERP 的人说手工慢，天然偏高），五家给的下沿 10–15、上沿 60，没有一家能给出可核验的原始研究。给单点倍数（比如「快 4 倍」）就是拿营销口径当证据。区间 + 来源级别是可辩护的写法。
**要用单点，唯一路径是自测**：`python3 scripts/metrics.py baseline guide`，照流程做 3 品记秒表，登记后 L1 的「提效倍数（vs 人工）」自动从 `INSUFFICIENT_DATA` 变成实数。

## 4. 已验证闭环（有证据的部分）

| 成果 | 证据 |
|---|---|
| 全链路接口化闭环：采集→认领→编辑→发布→四路验证，TH/MY 多品真实在售（平台侧 `ACTIVATE` **<!--v:L0/端到端在售率-->99.4%（162/163）<!--/v-->**） | `references/replay-log.md` 逐批记录；`erp_data/onsale_snapshot.json` 全量判定 |
| 单品全链路状态机 + 断点续跑 + 两个人工检查点（CP1 edit / CP2 图片） | `scripts/publish_one.py`，13 阶段 |
| 一条命令铺货 N 品（波次预检→模板编辑→图片闸门→三闸→可选发布） | `scripts/batch_listing.py` |
| 五道发布前硬闸（选品/价格/图片/汉字与属性/商品卡质量），退出码 1 禁止发布 | `select_gate` / `price_gate` / `image_gate verify` / `prepublish_guard` / `listing_quality_gate` |
| 失败路由：发布 fail 原文 → 15 条实测规则（诊断+修复命令+证据），黄金集 23 案例回测 100% 命中；未命中转 LLM 诊断后回填（数据飞轮） | `failure_router.py` + `config/failure_rules.json` |
| **AI 故障诊断自愈（三层解耦）**：结构化知识库（33 条/四大类/带来源时效）→ 统一诊断管线（规则→知识→快照确定性核对→LLM 兜底，输出必经 schema）→ Planner/Executor 职责分离（默认 LEVEL 1、白名单确定性修复、幂等账本、超时先回查）→ 修复→校验→授权→重提→回查闭环 | `references/failure_knowledge/` + `scripts/recovery_*.py` + `config/recovery_policy.json` |
| **可靠性评测**：50 条 Golden Dataset（5 类 ×10、dev/validation/test 三切分、47 条真实日志源）跑「诊断→规划→执行」全 Mock 链，8 指标含分母口径 + 版本对比；test 一次性验收抓到并修复 2 个知识缺陷 | `evaluation/`（dataset/runner/mock_erp/reports） |
| 任务级可观测：task_id 全阶段轨迹（JSONL、写盘前统一脱敏）+ 阶段耗时账本 + 诊断/修复链路字段 + `timeline` 时间线查询 | `agentlog.py` / `timing.py` |
| 可靠性：写操作超时=结果未知禁止盲重试（先回查）、读操作指数退避+抖动 ≤3 次、任务级进程锁 | `erp_client._post` / `tasklock.py` + `tests/test_fault_recovery.py`（10 类故障场景 Mock） |
| 离线回归 <!--v:n/tests-->619<!--/v--> 项（unit + integration + 故障场景 + 恢复链合同 + 评测 + 安全卫生 + 文档一致性），不联网 | `python3 tests/run.py` |
| 定价全成本模型（佣金/手续费/物流藏价/退款预留/净利目标反推 markup 与采购价上限） | `pricing_calc.py --check/--limits` |
| **类目映射有真值评测（P0）**：95 条历史 ttl_detail 真值（toCategoryId，非人工标注）跑出错误映射率/弃权率/覆盖率三口径；表内 ID 逐一核对类目树（抓到 600678 不存在）；歧义标题弃权转人工 | `build_category_gold.py` + `category_eval.py --gate`（错误率 >5% 退出 1） |
| **批次进出对账（P1）**：①候选=过闸+弃+达标跳过 ②过闸品全有 edit 记录 ③edit过品全有闸门记录 ④闸门过品全有平台状态记录；每格差额必须点名货源 ID + 原因桶，点不出 = UNEXPLAINED 退出 1 | `reconciliation.py --run <批次>` / `--all`（首跑抓到 my10b 真丢行 750277293130） |
| **货源画像与闸门健康（P2）**：862 候选语料画像（来源价/SKU/主图/干净图分位）+ 每个原因码触发率；触发率 >80% 判过严、<5% 判睡觉；**只出依据不改阈值** | `profile_source.py --json erp_data/_run/gate_health.json` |

**明确不是**：规模化无人值守运营。当前站点主攻 MY（TH/VN 存量维护），成交/出单/入池仍处冷启动验证期，未回填的经营指标在 `docs/evaluation.md` 中如实标「待采集」。

## 5. 系统架构

```
用户输入 ──► Agent Runtime ──► SKILL.md（执行规程） ──► 编排层
            (batch_listing / publish_one / precheck)
                         │
        ┌────────────────┴────────────────┐
        ▼                                 ▼
  AI 判断层                        Python 工具执行层
  整图判定/异常分析/               业务规则层（纯本地可回归）      Provider 适配层
  低置信转人工                     select_gate·price_gate·        erp_client·site_goods·
                                  image_gate·prepublish_guard·   erp_upload·kdzs_fastmoss·
                                  pricing_calc·failure_router…   aidge_http·bailian·linkfox
        │                                 │            │
        └──────────► ERP API / 外部业务系统 ◄───────────┘
                         │
              任务状态/轨迹/耗时  ──►  Agent 继续推进 / failure_router 诊断 / 人工接管

发布失败时（2026-11-30 新增的自愈 + 评测闭环，全离线可测）：
  fail 原文+快照 ──► recovery_diagnose ──► 结构化诊断 JSON（schema 校验）
                       │ 规则命中(failure_router) + 知识检索(failure_knowledge)
                       │ + 快照确定性核对 + Tier-2 LLM（可选，默认关，降级=转人工）
                       ▼
                  recovery_planner（只计划：白名单 ops + 前后预期演算 + LEVEL 上限）
                       ▼
                  recovery_executor（幂等账本/前后快照/复检 → LEVEL≤2 本地修复；
                       LEVEL 3 = 先 query 远端 → 重提 → 超时先回查 → 终态回查）
                       │ MockErp（evaluation/mock_erp.py；真实 ERP 桥接=人工授权部署项）
                       ▼
  agentlog（ctx: knowledge/policy/prompt 版本、快照引用、verification_result）
                       ▼
  evaluation/runner（50 案例 × 8 指标 × 版本对比）──► evaluation/reports/
```

- 详细架构图（Mermaid：总体、发布流程、异常恢复）见 [`docs/architecture.md`](docs/architecture.md)。
- **两层解耦**：业务规则层只吃本地快照 + `config/*.yaml` 阈值，不感知具体 ERP；适配层负责协议/鉴权/报文。换平台重写适配层，闸门/定价/SKU 校验/失败路由是可复用资产。
- 判断（选什么、改哪张图、多少钱）归模型与规则；执行（发什么请求、怎么重试、怎么落盘）归确定性代码。两者只通过 CLI 契约耦合。

## 6. 核心技术设计

**① 按「错了谁承担后果」划自动化边界**（不是按「能不能自动化」）：

| 分层 | 判据 | 例 |
|---|---|---|
| AI 自动 | 错了可回滚/无损失 | 取数、扫描、判定回填、算价、dry-run 构造 |
| 硬红线自动阻断 | 规则可穷举且错了有罚金 | 品牌侵权、带电液体、跨类目、库存超限、汉字残留 |
| 人工授权 | 写线上且部分不可逆 | 认领、edit --save、发布提交（CP1/CP2 检查点） |
| 人工接管 | 规则穷举不了 | 登录、货代确认、低置信图判定 |

**② 统一写操作流**：`dry-run → 数据预览 → 风险校验 → 人工授权（绑定 task_id、一次性）→ 执行 → 回查业务结果 → 更新状态`。「接口 `success:true` 只代表进队列」是所有回查设计的出发点。

**③ 超时三分法**：请求成功 / 请求失败 / **结果未知**。写操作超时或 5xx 一律标 `unknown`，禁止重发，先回查 items/ttl-list/logs/平台侧 ACTIVATE；读操作才允许指数退避+抖动重试（≤3 次，429/707 单独策略，703/业务码零重试）。

**④ 图片闸门**（本项目差异化最大的部分）：三通道扫描（主图/详情长图/SKU 规格图）→ 多模态**整图**判定（L0 整删 / L1 擦字 / L2 功能字翻译 / L3 保留）→ description 整段重建 → `verify` 发布前硬闸（判定表必须覆盖全部当前图，缺判定 FAIL）。脚本不假装能看图，OCR 关键字表只做文本兜底。

**⑤ 失败路由数据飞轮**：`failure_router` 把 fail 原文路由到已验证规则并给修复命令；路由不到的转 LLM 读踩坑档案诊断，确诊后回填规则表 + golden set——规则只收实测案例，不收推测。

**⑥ AI 故障自愈三层解耦**（2026-11-30，设计文档 [`docs/failure-recovery-design.md`](docs/failure-recovery-design.md)）：
- **知识层**：`references/failure_knowledge/knowledge.jsonl` 33 条结构化记录（DATA_VALIDATION / PRODUCT_COMPLIANCE / API_AND_SYSTEM / ACCOUNT_AND_PERMISSION 四类），每条带 root_cause、retry_policy（有上限、可 verify-first）、auto_fix_allowed、permission_level_max、来源与时效；未验证记录**代码级禁止**参与自动修复；ERP 行为与 TikTok 官方规则分开标注；
- **判断层**：`recovery_diagnose` 确定性优先（错误码→关键词→轻量词重合语义，零向量库），LLM 只做未路由兜底且输出必经 schema——**confidence 不解锁写权限**，LLM 结论一律转人工；
- **执行层**：`recovery_planner`（只出计划+前后预期真实演算）与 `recovery_executor`（幂等账本、前后快照、复检、LEVEL 0-3 授权、重提前先回查远端）职责分离；自动修复只认 7 个白名单纯函数（中文映射/长度/去重/库存/证据补重量尺寸），**AI 猜重量/尺寸/价格、执行 LLM 生成代码这类通道根本不存在**；
- **验证层**：`evaluation/runner.py` 在 50 条 Golden Dataset 上离线跑全链（MockErp），8 项指标含明确分母（分类/根因/方案/自动恢复成功/安全弃权/无依据修改/端到端/耗时），知识库或策略变更即触发重跑并 `compare` 版本 diff。

## 7. 工程可靠性与安全机制

| 机制 | 一句话 |
|---|---|
| 断点续跑 | 每个 offer 一份状态文件（阶段指针 + done_stages + attempts），进程中断后 `next` 从原阶段恢复，成功阶段不重跑 |
| 并发互斥 | `tasklock.py` fcntl 任务锁，双进程跑同一任务后者立即失败 |
| 幂等 | 认领/发布前查重（平台侧 ACTIVATE、已认领回查）；重发需 `--force`；防双链接自我竞争 |
| 任务级日志 | `agentlog.py` JSONL 轨迹：task_id/event_id/attempt/stage/error_type/duration_ms，`trace/stats/failures` 查询 CLI |
| 脱敏 | 统一过滤器写盘前必经：JWT/Cookie/AccessKey/手机号/邮箱；`set_secret` 精确登记会话密钥；仓库卫生扫描进测试（明文凭证必红） |
| 凭证边界 | 店铺 ID/token 全走 `.env`；代码占位符 + `require_shop` fail-fast；历史泄露披露与处置见 `docs/security.md` |
| 离线 CI | GitHub Actions `scripts/ci_check.sh`：456 项测试 + 定价自洽 + 接口契约漂移自检 + **故障知识库对账 + 恢复链评测门禁**（不需要网络/token） |

## 8. 测试与评估

四类指标分开、不能互替（口径详见 [`docs/evaluation.md`](docs/evaluation.md)）：

| 类型 | 载体 | 结果（2026-11-30 实测） |
|---|---|---|
| Unit + Integration | `python3 tests/run.py`（Mock HTTP，不触真实店铺） | <!--v:n/tests-->619<!--/v--> 项，通过 455 / 跳过 1 / 失败 0 |
| Agent 评估（失败归因） | `failure_router.py backtest` | 黄金集 23/23 命中；LLM Tier2 诊断准确率未量化（如实标注） |
| **恢复链评测（Golden 50）** | `python3 evaluation/runner.py run --split all` | 8 指标：分类/根因/方案/自动恢复/安全弃权/端到端 = 100%，无依据修改 0，平均恢复 ~11ms（Mock 口径）；报告在 `evaluation/reports/`，test 首轮发现的知识缺陷修复轨迹保留 |
| 真实业务 | `metrics.py report`（本地日志 + 在售快照） | 首次成功率 <!--v:L0/首次发布成功率-->96.9%（94/97）<!--/v-->、在售率 <!--v:L0/端到端在售率-->99.4%（162/163）<!--/v-->（口径见 §2，非 ERP 受理口径） |
| 故障场景 | `tests/test_fault_recovery.py` | 10 类：采集中断续跑、认领超时回查、发布超时但已发、429/5xx、703、校验失败、重复执行、并发锁、CP 接管恢复 |
| 文档一致性 | `scripts/doc_consistency.py check` | <!--v:n/tests-->619<!--/v--> 项里的最后 1 项；另由 CI 单独跑，见 §8.1 |

自动报告：`python3 scripts/generate_evaluation_report.py --out docs/evaluation_generated.md`。

### 8.1 数字不靠人记，靠脚本对账

「指标变了、文档没变」是这类项目最隐蔽的失败：本项目自己就踩过——README 写着 27 款在售，快照已经是 162 款；脚本从 48 涨到 <!--v:n/scripts-->95<!--/v-->，文档还写 48。这类漂移不能靠「下次记得改」，也不能靠模型每次重读数字再改写（不可复现、不可校验）。 <!--allow:claims-->

做法是**把文档里的数字变成绑定点**，值由指标脚本现算：

```markdown
| 首次发布成功率 | <!--v:L0/首次发布成功率-->96.9%（94/97）<!--/v--> |
```

| 命令 | 作用 |
|---|---|
| `python3 scripts/doc_consistency.py list` | 列出全部可用 key 与当前规范值（写新绑定点时查这个） |
| `python3 scripts/doc_consistency.py write` | 用现算值回写所有绑定点 —— 一条命令同步，不需要任何人读数字 |
| `python3 scripts/doc_consistency.py check` | 逐个比对，不一致 / key 不存在 / 必填绑定点被删 → 退出码 1（CI 红线） |
| `python3 scripts/doc_consistency.py audit` | 扫描 `config/doc_claims.yaml` 里的过期表述黑名单，命中即 FAIL |
| `python3 scripts/doc_consistency.py snapshot` | 把现算值固化成事实快照 `erp_data/metrics_snapshot.json`（入库，供无原始数据的 CI 用） |

四条防线：

1. **单向来源**：值只有一个来源（`config/metrics.yaml` + 本地数据），文档不参与计算；
2. **必填绑定点**：`required.*` 声明哪些 key 必须存在，删 marker 逃避校验会直接红；
3. **过期表述黑名单**：`forbidden.*` 把「27 款」「48 个脚本」「135 秒」这类已被推翻的口径钉死，防止改完之后又被复制回来； <!--allow:claims-->
4. **INSUFFICIENT_DATA 也绑定**：没有数据时文档必须写 `INSUFFICIENT_DATA`，不允许拿 0 或旧值顶替——这样「缺数据」永远可见，不会悄悄变成漂亮数字。

**CI 里怎么有数可用**：`erp_data` 原始数据按 `.gitignore` 不入库（只留白名单），所以干净 checkout 后指标全是 `INSUFFICIENT_DATA`。为此引入**事实快照** `erp_data/metrics_snapshot.json`（入库）：本地有原始数据时现算，无数据时回退快照并在输出里明示来源（`ℹ 本地无原始数据 → 使用事实快照 ...`）。数据更新后跑一次 `snapshot` 重新固化——快照**拒绝在无实测数据时生成**，不用空数据冒充实测。

CI 串联：`scripts/ci_check.sh` 第 6 步跑 `check`，`.github/workflows/ci.yml` 在 push/PR 触发，离线、不需要 token。

## 9. 环境与使用

前置：Python 3.8+（核心全标准库；`erp_token_grab` 可选依赖 cramjam）、本人已授权的同款跨境 ERP 账号 + TikTok Shop 跨境店。

```bash
git clone https://github.com/jonji886/tiktok-light-listing.git && cd tiktok-light-listing

# 1) 配置（店铺标识/凭证全部走 .env，仓库不存真实值）
cp .env.example .env && set -a; source .env; set +a

# 2) 登录态（浏览器登录 ERP 后自动提取，不手工复制）
python3 scripts/erp_token_grab.py --save --check

# 3) 开工自检
python3 scripts/health_check.py --skip-net
python3 scripts/pricing_calc.py --check
python3 tests/run.py

# 4) 只读冒烟
python3 scripts/erp_client.py token --check
python3 scripts/erp_client.py ttl-list --region MY --size 20
```

Agent 用法：把本目录作为 Skill 挂载（WorkBuddy 或兼容 SKILL.md 的运行时），按 `SKILL.md` 的 Step 0–7 规程执行。典型一条命令铺货（默认止步闸门，发布需显式 `--publish`）：

```bash
python3 scripts/batch_listing.py --target 10 --site MY \
    --waves pool.csv,pool2.csv --run-tag 20261201_my10
```

任务轨迹与失败诊断：

```bash
python3 scripts/agentlog.py trace --task-id task_<offerId>   # 完整执行轨迹
python3 scripts/agentlog.py timeline --task-id task_<offerId> # 阶段时间线(含 attempt/verify)
python3 scripts/agentlog.py stats --by error_type            # 异常类型统计
python3 scripts/failure_router.py classify --text "<fail 原文>"      # Tier-1 规则路由

# ── AI 故障自愈（默认 LEVEL 1 只出计划，全离线）──
python3 scripts/failure_knowledge.py check                   # 知识库 schema/对账（CI）
python3 scripts/failure_knowledge.py stale --days 120        # 待核实知识清单
python3 scripts/recovery_diagnose.py diagnose --file input.json   # → 结构化诊断 JSON
python3 scripts/recovery_planner.py plan --diagnosis d.json --snapshot s.json  # 只计划
python3 scripts/recovery_executor.py plan.json s.json --authorize-level 2      # 白名单修复
python3 evaluation/runner.py run --split all                 # 50 案例 × 8 指标评测
python3 scripts/business_analysis.py report --out -          # 经营数据评估（只读）

# ── 指标与文档一致性（改完 README/指标后各跑一次）──
python3 scripts/metrics.py report --out erp_data/_run/metrics_report.md   # 重算指标
python3 scripts/doc_consistency.py write    # 回写 README/docs 里的绑定点
python3 scripts/doc_consistency.py snapshot # 固化事实快照（给 CI 用）
python3 scripts/doc_consistency.py check    # 校验（CI 同款，退出码 1 = 不一致）
```

## 10. 已知限制与合规说明

分两类：**能力缺口**（做不了/没做）与**验证缺口**（做了但没测出数）。两者都不进结果表充数。

| # | 缺口 | 性质 | 现状 | 下一步 |
|---|---|---|---|---|
| 1 | **批量路径绕过人工检查点**：`batch_listing` driver 直发，不走 CP1/CP2，所以 HIR 的「人工介入次数/品」是 0，不是「全自动」 | 能力缺口 | `publish_one` 单链路有 CP，批量路径没有 | 给 driver 加批次级人工确认 + 记 `human_approve`，HIR 才有样本 |
| 2 | **工具成本无账本**：`cost.jsonl` 为空，单价表已建但没记过一笔 | 验证缺口 | L3 两项 INSUFFICIENT_DATA | 下一批跑 `metrics.py cost record` |
| 3 | **人工基线未自测**：提效倍数（vs 人工）无实测分母，只有行业区间 | 验证缺口 | L1 该项 INSUFFICIENT_DATA | `metrics.py baseline guide`，做 3 品记秒表 |
| 4 | **成交为 0**：在售 162 款但零出单，入池/转化样本不足以支撑结论 | 结果缺口 | 已如实标 | 观测账本已建（`obs.jsonl` + `backflow_import` + `compass_pull`），可按任意窗口精确取数 |
| 4b | **流量本身≈0**：2026-12-01 导出实测（窗口 11/25–12/01）整店 7 天 **96 次曝光 / 2 次点击**，44 品有曝光、**曝光 ≥100 的为 0 品**。这是"没被分到流量"，不是转化问题 | 结果缺口 | 快照口径，见 `obs.jsonl` | 先过商品卡质量闸 + 入池体检；微调类动作在零曝光下无法归因 |
| 5 | **依赖未公开内部 ERP 接口**：无契约无版本，字段随时可变；`health_check` 只能发现漂移不能预防 | 结构风险 | 接口异常第一处置是读错误原文，不是重试 | 评估官方 Open API 申请门槛 |
| 6 | **图片判定依赖模型目视**：文本扫描只能兜底 HTML 节点，图内中文艺术字/印章字必须多模态判定；AI 生成小语种文字的幻觉字风险以逐张验收条款约束 | 能力边界 | 已用「判定表必须覆盖全部当前图」硬闸约束 | — |
| 7 | **历史 git 记录含店铺标识**（sellerId/店铺名，非可登录凭证） | 卫生问题 | 工作区与代码已占位化，历史改写需所有者决策 | 见 `docs/security.md` §1 |
| 8 | **不做规模化无人值守承诺**：写操作必须人工点名清单；登录/货代/低置信判定永远人工 | 设计选择 | — | — |

**合规**：仅用于操作者拥有或已获书面授权的 ERP 账号与店铺；不含且拒绝任何绕过平台风控的手段（验证码识别/指纹伪装/代理池）；面向未公开接口的自动化存在违反服务条款风险，使用前自行确认平台条款。公开平台域名与类目 ID 保留原值以便核查。

## 11. 目录结构

```
├── SKILL.md                 # Agent 执行规程（动作分层 + Step 0–7 + 人工授权点）——运行契约
├── README.md                # 本文；指标数字全部是绑定标记（注释包裹），由 §8.1 的脚本对账
├── docs/
│   ├── architecture.md          # Mermaid：总体架构 / 发布流程 / 异常恢复 + 模块职责
│   ├── enterprise-upgrade-audit.md # P0 代码审计（逐模块 证据/缺口/方案）
│   ├── failure-recovery-design.md  # 故障自愈三层设计（分类/知识库/诊断/Planner/Executor/分级）
│   ├── evaluation-plan.md          # 50 案例 Golden Dataset + 8 指标口径 + 版本对比
│   ├── implementation-roadmap.md   # 改造台账（P0-P8 交付/验收/遗留事项）
│   ├── evaluation.md            # 四类测试口径 + 指标定义 + 禁止事项
│   ├── evaluation_generated.md  # 自动生成的真实数据报告
│   └── security.md              # 凭证边界 / 脱敏 / 写保护 / 泄露披露
├── config/                  # 阈值全外置：selection/pricing/image_gate/failure_rules(15)/recovery_policy…
│   ├── metrics.yaml             # 指标口径单一来源（L0-L3/HIR + 行业基线区间 + 单价表）
│   └── doc_claims.yaml          # 文档表述守卫：过期口径黑名单 + 必填绑定点
├── scripts/                 # 业务规则层 + Provider 适配层 + 编排 + 恢复链
│   ├── metrics.py               # L0-L3 + HIR 指标计算与报告（每项带分母）
│   └── doc_consistency.py       # 文档↔指标单向绑定：check / write / list / audit
├── references/failure_knowledge/  # 结构化故障知识库（33 条 JSONL + README 纪律）
├── evaluation/              # dataset(50×三切分) / runner(8 指标) / mock_erp / reports
├── tests/                   # 离线回归 run.py：unit/integration/故障场景/恢复合同/评测/安全卫生/文档一致性
├── references/              # 选品方法论(9章)/接口踩坑(14章)/批次复盘/成果矩阵/接口契约
└── samples/ · .github/workflows/ci.yml
```

## 12. 更新记录

**2026-11-30（作品化重排 + 文档一致性机制）**
- README 重排：首屏改为一句话定位 + 结果行 + 30 秒复现；L0–L3 指标从变更日志提到 §2 结果表；新增 §3 价值换算（行业区间对比）与 §10 缺口表（能力缺口 / 验证缺口分开列）。
- **修口径冲突**：在售「27 款」→ <!--v:L0/端到端在售率-->99.4%（162/163）<!--/v-->（27 是 `publish_one` 单链路旧批次快照，已被 `verify_batch.py --all` 全量快照取代）；脚本「48 个」→ <!--v:n/scripts-->95<!--/v-->。 <!--allow:claims-->
- **撤「40 小时纯体力活」孤证**：全仓库仅 README 一处、无推导，改为行业公开区间 <!--v:b/industry_lo-->15<!--/v-->–<!--v:b/industry_hi-->20<!--/v--> min/品（四家来源 + 可信级别写进 `config/metrics.yaml → baseline.*`，含被判为不可核而剔除的「135 秒」）。 <!--allow:claims-->
- **新增文档一致性机制**：`scripts/doc_consistency.py`（check/write/list/audit）+ `config/doc_claims.yaml`（过期口径黑名单 + 必填绑定点），README/docs 的关键数字改为 `<!--v:key-->` 绑定点，值由 `metrics.py` 现算；接入 `ci_check.sh` 与 `tests/`。目的：口径漂移由脚本拦住，不靠人记、不靠模型每次重读。
- **新增 HIR 层指标**（人工介入次数/品、人工在环分钟/品）：`publish_one` 在 CP1/CP2 记录 `hold_at` 并在 approve 时写入 `wait_minutes`；`metrics.py hir()` 从 trace 汇总。当前批量路径绕过 CP → 指标如实为空，缺口已进 §10。
- `tests/run.py` 落 `erp_data/_run/test_count.json`（测试数缓存），供文档绑定读取，避免 badge 与实跑数脱钩。
- `metrics.py` 两处健壮性修：`M()` 接受 `num=None`（原会 `float(None)` 崩）；`fmt_metric()` 对无分子的指标不再打印 `None/29`。

**2026-11-30（企业级 AI 故障自愈与评测改造）**
- 新增 Intelligent Failure Recovery 三层：`references/failure_knowledge/`（33 条结构化知识库，四大故障分类 + 来源时效 + 权限等级）、`scripts/failure_knowledge.py`（三级检索/版本/stale/对账）、`recovery_diagnose.py`（诊断管线，LLM 兜底默认关闭且降级=转人工）、`recovery_tools.py`（7 个白名单确定性修复操作）、`recovery_planner.py` / `recovery_executor.py`（职责分离 + LEVEL 0-3 授权 + 幂等账本 + 超时先回查）、`llm_client.py`（OpenAI 兼容/超时重试/输出必经 schema/prompt 不落盘）、`jsonschema_lite.py`。
- 新增 Evaluation Framework：`evaluation/`（50 条 Golden Dataset 三切分、8 指标离线 runner、MockErp、版本对比报告）；`test` 集一次性验收抓到并修复 2 个知识库归因缺陷（首轮与修复后报告均保留）。
- Observability 扩展：`agentlog` 事件新增 ctx 口径字段（模型/Prompt/知识库/策略版本、前后快照引用、verification_result、operation_id，白名单透传 + 脱敏）、`timeline` 时间线查询 CLI。
- 新增 P1 项：规则元数据（知识记录 source/last_verified_at/market/verification_status + `failure_knowledge.py stale/check`）、`business_analysis.py`（经营漏斗/四象限诊断，缺数据如实标 INSUFFICIENT_DATA）。
- 顺带根因修复：`i18n.py` 读 `ms.csv` 因 UTF-8 BOM 导致译名表整表静默失效（改 `utf-8-sig` + 回归钉死）。
- 测试 305 → 456（+151），零破坏既有采集/处理/发布/回查链路；新增 6 场景 A–F 演示测试。真实 ERP 桥接（把 mock adapter 换成 erp_client）为刻意未接线项，需人工授权部署。详见 `docs/implementation-roadmap.md`。

**2026-11-30（效能指标 L0–L3）**
- 新增 `scripts/metrics.py` + `config/metrics.yaml`：四层指标统一口径（L0 交付 / L1 效率 / L2 质量 / L3 成本），
  每项带分母，无数据标 `INSUFFICIENT_DATA`，全离线可复现（`python3 scripts/metrics.py report`）。
- L0 落实：`verify_batch.py --all` 一次只读全量判定 → `onsale_snapshot.json`，
  实测**端到端在售率 99.4%（162/163）**、首次发布成功率 **92.5%（86/93）**、含重试 **97.8%**。
- L1：内部 A/B 自动算出 **4.00×**（15.93→3.98 min/品）；耗时账本加异常剔除（单条 >2h / 整批 >8h 不进均值）。
- L2/L3：返工登记 `rework.csv`（返工率 11.4%）、成本单价表与 `cost.jsonl` 记账入口（¥/品 待首笔记账）。
- 口径纪律写进 `references/results-matrix.md §2.5`：4.00× 是**自动化内部 A/B**、agent 空转 54–61% 必须主动说、
  GMV 当前为 0 不报。
- 修事故：测试套件继承 `.current_run` 往真实账本追加 span，把 `20261126_my10d` 墙钟从 2.3h 撑到 93h
  → `timing.py` 支持 `TT_TIMING_DIR`，`tests/` 统一隔离到临时目录；该批 167 条测试记录已迁出留档
  （`_rejected_*`，不进统计）。

**2026-11-27（工程化完善）**
- 安全整改：`_archive` 快照真实 sellerId/店铺名/`sourceSellerId` 全部占位化；`ERP_BASE_URL`/`ERP_SOURCE_SELLER_ID` 等改为 `.env` 读取 + fail-fast（兑现 `.env.example` 承诺）；新增仓库卫生扫描测试（明文凭证/JWT/店铺 ID 进测试必红）。git 历史未改写，披露见 docs/security.md。
- 可观测性：新增 `agentlog.py`（task_id 统一、event_id/attempt、JSONL 轨迹、写盘前统一脱敏、异常十类归一、trace/stats/failures 查询）；`publish_one` 接入阶段事件与 human_approve 审计；`timing.py` 继续作耗时账本。
- 可靠性：`erp_client._post` 重写为「网络/HTTP/业务」三层差异化策略——写=单次机会+超时记 unknown，读=指数退避+抖动 ≤3 次，707/429 单独通道，703/业务码零重试；超时配置集中 env 化；新增 `tasklock.py` 任务级进程锁接入 `do_next`。
- 测试：新增 46 项（observability / fault_recovery 10 故障场景 / security 卫生），总数 259→305。
- 文档：README 重写为作品视图并同步真实口径（图片闸门为**三通道**、发布前**五道闸**、四路验证、发布默认人工）；新增 docs/architecture.md、docs/evaluation.md、docs/security.md、`generate_evaluation_report.py`。原「工程笔记」章节并入 references（其中「保存与发布互斥」旧结论已被 2026-11-11 实测推翻，随旧版删除）。

**2026-11-25～26（流水线化）**：`batch_listing.py` 一条命令铺货、`publish_one` 状态机、`failure_router` + 黄金集、`timing` 账本、图片判定 A/B/C 提效（judge_cache/OCR 缓存/通道分级）、MY 主攻转型。更早各批演进见 `references/replay-log.md`，不再在此罗列。

## License

MIT —— 见 [LICENSE](LICENSE)。
