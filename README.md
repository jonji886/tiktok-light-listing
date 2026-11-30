# tiktok-light-listing

> 一个真实业务闭环驱动的 **AI Agent 工程项目**：用 Agent Skill + Python CLI + ERP 接口集成，把 TikTok Shop 跨境「铺货」（选品 → 1688 采集 → 认领 → 图片本地化 → 定价 → 发布 → 回查）的六段人工链路，收敛成一条**有状态、可断点续跑、写操作需人工授权、任务级可观测**的自动化流水线；并叠加 **AI 故障诊断自愈（Intelligent Failure Recovery）+ 可靠性评测（Evaluation Framework）+ 全链路可观测（Observability）** 三块企业级能力。

![format](https://img.shields.io/badge/format-Agent%20Skill-6E4AFF)
![python](https://img.shields.io/badge/python-3.8%2B-3776AB)
![tests](https://img.shields.io/badge/offline%20tests-456-brightgreen)
![eval](https://img.shields.io/badge/golden%20eval-50%20cases%20%C2%B7%208%20metrics-brightgreen)
![deps](https://img.shields.io/badge/dependencies-stdlib%20only-success)
![license](https://img.shields.io/badge/license-MIT-blue)

---

## 1. 解决什么问题

跨境小卖家（1688 一件代发 → 国内货代 → TikTok 中转仓，店铺主营家居用品）铺 150 款商品 ≈ **40 小时纯体力活**：六个环节每个都要人工点几十下，而真正的大头是逐张判定并清理 1688 素材里的中文 B2B 招商图。

这个项目的回答是把**判断与执行拆开**：

- **Agent（LLM）**：任务理解、整图质量判定、异常分析、流程编排决策；
- **SKILL.md**：把业务规程写成 Agent 可执行的确定性规则——阶段输入/输出/成功条件、哪些自动、哪些必须人工授权；
- **Python CLI（48 个脚本，核心零第三方依赖）**：闸门校验、定价计算、报文构造、写操作、回查——所有确定性逻辑；
- **ERP 接口**：真实数据采集与发布，未公开内部接口 + 官方 OAuth/MCP 通道分层使用；
- **人工接管**：登录、货代确认、发布授权、低置信度判定。

## 2. 真实成果（不夸大）

| 成果 | 证据 |
|---|---|
| 全链路接口化闭环：采集→认领→编辑→发布→四路验证，TH/MY 多品真实在售（27 款平台侧 `ACTIVATE`） | `references/replay-log.md` 逐批记录；`erp_data` 本地快照 |
| 单品全链路状态机 + 断点续跑 + 两个人工检查点（CP1 edit / CP2 图片） | `scripts/publish_one.py`，13 阶段 |
| 一条命令铺货 N 品（波次预检→模板编辑→图片闸门→三闸→可选发布） | `scripts/batch_listing.py`，模板品目标 ≤15 分钟/品 |
| 五道发布前硬闸（选品/价格/图片/汉字与属性/商品卡质量），退出码 1 禁止发布 | `select_gate` / `price_gate` / `image_gate verify` / `prepublish_guard` / `listing_quality_gate` |
| 失败路由：发布 fail 原文 → 15 条实测规则（诊断+修复命令+证据），黄金集 23 案例回测 100% 命中；未命中转 LLM 诊断后回填（数据飞轮） | `failure_router.py` + `config/failure_rules.json` |
| **AI 故障诊断自愈（三层解耦）**：结构化知识库（33 条/四大类/带来源时效）→ 统一诊断管线（规则→知识→快照确定性核对→LLM 兜底，输出必经 schema）→ Planner/Executor 职责分离（默认 LEVEL 1、白名单确定性修复、幂等账本、超时先回查）→ 修复→校验→授权→重提→回查闭环 | `references/failure_knowledge/` + `scripts/recovery_*.py` + `config/recovery_policy.json` |
| **可靠性评测**：50 条 Golden Dataset（5 类 ×10、dev/validation/test 三切分、47 条真实日志源）跑「诊断→规划→执行」全 Mock 链，8 指标含分母口径 + 版本对比；test 一次性验收抓到并修复 2 个知识缺陷 | `evaluation/`（dataset/runner/mock_erp/reports） |
| 任务级可观测：task_id 全阶段轨迹（JSONL、写盘前统一脱敏）+ 阶段耗时账本 + 诊断/修复链路字段（模型/Prompt/知识版本、前后快照引用、验证结果）+ `timeline` 时间线查询 | `agentlog.py` / `timing.py`，2026-11-27 接入、2026-11-30 扩展 |
| 可靠性：写操作超时=结果未知禁止盲重试（先回查）、读操作指数退避+抖动 ≤3 次、任务级进程锁 | `erp_client._post` / `tasklock.py` + `tests/test_fault_recovery.py`（10 类故障场景 Mock） |
| 离线回归 456 项（unit + integration + 故障场景 + 恢复链合同 + 评测 + 安全卫生），不联网 | `python3 tests/run.py` |
| 定价全成本模型（佣金/手续费/物流藏价/退款预留/净利目标反推 markup 与采购价上限） | `pricing_calc.py --check/--limits` |

**明确不是**：规模化无人值守运营。当前站点主攻 MY（TH/VN 存量维护），成交/出单/入池仍处冷启动验证期，未回填的经营指标在 `docs/evaluation.md` 中如实标「待采集」。

## 3. 系统架构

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

## 4. 核心技术设计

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

## 5. 工程可靠性与安全机制

| 机制 | 一句话 |
|---|---|
| 断点续跑 | 每个 offer 一份状态文件（阶段指针 + done_stages + attempts），进程中断后 `next` 从原阶段恢复，成功阶段不重跑 |
| 并发互斥 | `tasklock.py` fcntl 任务锁，双进程跑同一任务后者立即失败 |
| 幂等 | 认领/发布前查重（平台侧 ACTIVATE、已认领回查）；重发需 `--force`；防双链接自我竞争 |
| 任务级日志 | `agentlog.py` JSONL 轨迹：task_id/event_id/attempt/stage/error_type/duration_ms，`trace/stats/failures` 查询 CLI |
| 脱敏 | 统一过滤器写盘前必经：JWT/Cookie/AccessKey/手机号/邮箱；`set_secret` 精确登记会话密钥；仓库卫生扫描进测试（明文凭证必红） |
| 凭证边界 | 店铺 ID/token 全走 `.env`；代码占位符 + `require_shop` fail-fast；历史泄露披露与处置见 `docs/security.md` |
| 离线 CI | GitHub Actions `scripts/ci_check.sh`：456 项测试 + 定价自洽 + 接口契约漂移自检 + **故障知识库对账 + 恢复链评测门禁**（不需要网络/token） |

## 6. 测试与评估

四类指标分开、不能互替（口径详见 [`docs/evaluation.md`](docs/evaluation.md)）：

| 类型 | 载体 | 结果（2026-11-30 实测） |
|---|---|---|
| Unit + Integration | `python3 tests/run.py`（Mock HTTP，不触真实店铺） | 456 项，通过 455 / 跳过 1 / 失败 0 |
| Agent 评估（失败归因） | `failure_router.py backtest` | 黄金集 23/23 命中；LLM Tier2 诊断准确率未量化（如实标注） |
| **恢复链评测（Golden 50）** | `python3 evaluation/runner.py run --split all` | 8 指标：分类/根因/方案/自动恢复/安全弃权/端到端 = 100%，无依据修改 0，平均恢复 ~11ms（Mock 口径）；报告在 `evaluation/reports/`，test 首轮发现的知识缺陷修复轨迹保留 |
| 真实业务 | 本地快照统计（`generate_evaluation_report.py`） | 发布日志按 itemId 去重：success 149 / fail 5 / processing 10（口径=ERP 受理，≠平台在售）；平台侧 ACTIVATE 27 |
| 故障场景 | `tests/test_fault_recovery.py` | 10 类：采集中断续跑、认领超时回查、发布超时但已发、429/5xx、703、校验失败、重复执行、并发锁、CP 接管恢复 |

自动报告：`python3 scripts/generate_evaluation_report.py --out docs/evaluation_generated.md`。

## 7. 环境与使用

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
```

## 8. 已知限制与合规说明

- **依赖未公开内部 ERP 接口**：无契约无版本，字段随时可变；`health_check` 只能发现漂移不能预防。接口异常的第一处置是读错误原文，不是重试。
- **不做规模化承诺**：写操作必须人工点名清单；登录/货代/低置信判定永远人工。
- **图片判定依赖模型目视**：文本扫描只能兜底 HTML 节点，图内中文艺术字/印章字必须多模态判定；AI 生成小语种文字的幻觉字风险以逐张验收条款约束。
- **成交数据仍在冷启动期**：入池率是当前主 KPI，出单为结果指标，样本不足以支撑转化结论。
- **历史 git 记录含店铺标识**（sellerId/店铺名，非可登录凭证）：工作区与代码已占位化，历史改写需所有者决策，见 `docs/security.md` §1。
- **合规**：仅用于操作者拥有或已获书面授权的 ERP 账号与店铺；不含且拒绝任何绕过平台风控的手段（验证码识别/指纹伪装/代理池）；面向未公开接口的自动化存在违反服务条款风险，使用前自行确认平台条款。公开平台域名与类目 ID 保留原值以便核查。

## 9. 目录结构

```
├── SKILL.md                 # Agent 执行规程（动作分层 + Step 0–7 + 人工授权点）——运行契约
├── README.md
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
├── scripts/                 # 业务规则层 + Provider 适配层 + 编排 + 恢复链(recovery_*/failure_knowledge/llm_client/jsonschema_lite)
├── references/failure_knowledge/  # 结构化故障知识库（33 条 JSONL + README 纪律）
├── evaluation/              # dataset(50×三切分) / runner(8 指标) / mock_erp / reports
├── tests/                   # 离线回归 run.py：unit/integration/故障场景/恢复合同/评测/安全卫生
├── references/              # 选品方法论(9章)/接口踩坑(14章)/批次复盘/成果矩阵/接口契约
└── samples/ · .github/workflows/ci.yml
```

## 10. 更新记录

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
