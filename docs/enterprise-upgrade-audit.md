# 企业级改造审计报告（Phase 0）

> 审计日期：2026-11-30。审计对象：本仓库 HEAD（commit `e21bab0`，main 分支）。
> 方法：逐文件阅读代码 + 运行既有测试取真实基线。**结论只引用代码路径、函数名与测试文件；
> README/SKILL.md 的功能描述不作为已实现证据。**

## 0. 测试基线（改造前真实状态）

```
python3 tests/run.py   → 全部离线测试（见文末「基线运行结果」）
python3 scripts/failure_router.py backtest → 23/23 命中（tests/fixtures/failure_golden_set.json）
```

既有测试覆盖（与本改造相关的部分）：

| 测试文件 | 钉死的行为 |
|---|---|
| `tests/test_failure_router.py` | Tier-1 规则路由（错误码/全角括号归一/多码复合命中）、golden 回测 100%、apply dry-run 零子进程、`--execute` 先 dry 后 write、dry 步失败即停、tier=manual 永不执行、缺参降级 plan、在售/INITIAL 跳过重发、单次上限 10 |
| `tests/test_fault_recovery.py` | `_post` 故障注入 10 场景：703 零重试、429 读退避≤3、5xx 写=unknown 单发、写超时不盲重发、业务码不重试、JWT 不入 trace、断点恢复不重跑已完成阶段、done 幂等、并发锁退出码 7、CP1 未授权不进 edit_save |
| `tests/test_observability.py` | task_id 全程唯一、attempt 递增、脱敏 8 类、10 类异常分类全可达、指数退避封顶、写超时抛 UnknownResult、trace/stats CLI |
| `docs/evaluation.md` | 评测口径四类分离（Unit/Integration/Agent Eval/E2E），缺失指标如实标「待采集」 |

## 1. 模块审计表

| 模块 | 现有能力（代码证据） | 存在问题（真实缺口） | 建议修改 |
|---|---|---|---|
| Failure Router | `scripts/failure_router.py:63 classify()` 确定性路由：错误码正则 `1205\d{4}`（:52）+ 全角归一（:48）+ 文本 pattern；规则表 `config/failure_rules.json`（15 条，全部带实测 evidence，无推测规则）；`backtest`(:393)/`scan`(:343)/`apply`(:231) 三个入口 | ① 规则只有 `codes/patterns/tier/fix`，**没有统一 error_category 分类体系**（DATA_VALIDATION/PRODUCT_COMPLIANCE/API_AND_SYSTEM/ACCOUNT_AND_PERMISSION 不存在于任何代码）；② 无 retry_policy/auto_fix_allowed/verification_method 结构化字段（散在 tier 与 auto_exec 语义里）；③ **Tier-2 LLM 诊断只是 docstring 承诺**（:7-8「调用方自行编排」），仓库内无一个 LLM 调用实现（grep `chat/completions\|deepseek` 零命中）；④ 规则无市场维度、无失效日期 | **复用 + 扩展**：classify 内核不动；规则表加 category/market/verification 字段（向后兼容）；新建独立诊断模块做 Tier-2，不塞进 router |
| 发布失败处理 | `publish_one.py:stage_claim`(:127) 业务拒绝跳过回查立即失败、超时回查；`stage_wait`(:376) logs 二次复核（唯一口径=tiktok_logs.csv status 列，:347 `_log_status_of`）；`stage_publish`(:316) 先查 ACTIVATE 防双链接、曾提交自动 --force；`erp_client._post` 写=单次机会/读≤3 退避（:99-204，测试钉死于 test_fault_recovery） | ① 失败后**没有任何自动修复动作**——stage_failed 只是打印「修完重跑 next」（:532-538），修复靠人/agent 手打命令；② `failure_router.apply` 与 `publish_one` 无接线（router 独立运行，pipeline 失败不会触发它）；③ 超时后「先查远端再决定」有纪律有代码，但「查不清→升级人工」的出口靠人记忆，无 structured escalation | **接线而非重写**：新建 recovery 层消费 pipeline 失败事件与 router 诊断结果；`stage_failed` 的 agentlog 事件补 error 细节即可 |
| FAQ/知识库 | 知识以三种形态存在：① `references/erp-pitfalls.md`（错误码表 :165-167、:447-448，散文 Markdown）；② `config/failure_rules.json`（机器可读，15 条）；③ `references/replay-log.md`（批次复盘）。`failure_router.py:104 unmatched_case_template` 明确「回填规则表」路径 | ① **无结构化知识记录**：每条知识没有 source.url / last_verified_at / market / verification_status，无法识别过期知识；② 无检索接口（scan 只 glob 日志 CSV，:115）；③ ERP FAQ（妙手/货叮咚）与 TikTok 官方 API 错误码全集**完全缺失**（仓库只有自家实测码）；④ 知识版本只靠 rules 文件顶层 `version` 字符串（:2） | **新增轻量知识库** `references/failure_knowledge/`：JSONL 记录 + `scripts/failure_knowledge.py`（精确码/关键词/词重合检索，零依赖，**不引入向量库**）；官方文档/外部 FAQ 未逐条核实前一律 `verification_status: UNVERIFIED` 且不进自动修复白名单 |
| 自动修复 | `failure_router.py:231 cmd_apply --execute`：白名单 auto_exec（仅 stock_overflow、silent_skip 两条 :42/:201）、requires 参数不齐降级 plan（:183）、precheck on_sale_check（:209）、先 dry 后 write、journal JSONL（:282）、上限 10 | ① **无 Recovery Planner/Executor 职责分离**（一个函数既出计划又执行）；② **无修复前后数据快照**（journal 只记命令与 rc，:313）；③ **无权限分级体系**（LEVEL 0-3 不存在；当前等价于全局 LEVEL 2）；④ 修复后不重跑质量校验（信任 fix_sku 自身回读，无独立 verification 步骤）；⑤ 首批三场景里「SKU 中文映射」「长度超限」「重量补齐」都没有确定性修复函数实现（fix 是给人看的命令字符串）；⑥ 修复不可幂等重放（无 repair_id 账本，重跑 apply 会二次写） | **新建三件套**：`recovery_tools.py`（纯函数白名单操作，字典来自 `config/i18n/ms.csv` + `sku_dict.py` 同源，禁止编造）/ `recovery_planner.py`（只出计划）/ `recovery_executor.py`（校验+快照+复检+幂等账本+分级授权）；router.apply 保持原行为不动 |
| 评测系统 | `failure_router.py:393 backtest`（23 案例路由命中率，expect⊆got）；`generate_evaluation_report.py`（聚合 tests/backtest/日志/pipeline 状态，拿不到标「待采集」）；`docs/evaluation.md` 口径定义 | ① golden set 23 条 <50，且**只断言路由结果**，无标准根因/修复方案/预期修改字段/风险等级（`docs/evaluation.md:28` 自己承认「部分覆盖」）；② **无 dev/validation/test 划分**（同一 23 条既调规则又当验收——违反任务书「禁止同批数据调优+验收」）；③ 8 项核心指标（分类准确率/根因准确率/方案准确率/自动恢复成功率/安全弃权重试率/无依据修改率/E2E 恢复率/平均恢复时间）**一个都没有实现**；④ 无评测运行器（跑诊断+规划+执行全流程的 harness）、无评测报告目录、无版本间对比；⑤ 无 Mock ERP Adapter（现有 Mock 是 unittest.mock 打 urlopen，评测无法独立复现发布链路） | **新增 `evaluation/`**：dataset（50 案例三切分）+ `runner.py`（离线全链路：诊断→规划→执行→对账 8 指标，每条指标写明分母口径）+ `reports/`（每跑一次落独立报告）+ `mock_erp.py`；backtest 保留作规则层冒烟 |
| 日志追踪 | `agentlog.py`：`event()`(:216) 落 task_id/event_id/attempt/stage/tool/error_type/duration_ms，`redact()`(:121) 8 类脱敏，`classify()`(:145) 10 类异常，`retry_call`(:284) 退避+抖动+封顶，查询 CLI `trace/tasks/failures/stats`(:328-398)；publish_one 每阶段打事件并绑 task_id（:511-543）；写超时 status=unknown（erp_client:146） | ① 事件缺 **模型/Prompt/知识库版本**字段（LLM 不存在故从未记录）；② 缺 before/after 快照与 verification_result 字段（无修复动作可快照）；③ 缺 operation_id（只有 event_id，无跨重试的「操作」聚合概念）；④ 无时间线视图（stats 只有聚合计数，`agentlog.py:375`）——还原一单过程要肉眼读 jsonl；⑤ 已入库的 erp_data 3.7G 属运行数据（已 gitignore），但 pipeline 试验残留 615 个 state 文件污染统计（docs/evaluation.md §4 自述未清理） | **兼容扩展**：agentlog.event 加可选顶层字段透传（ctx：model/prompt/knowledge 版本、快照引用、verification）——不改既有行为与既有测试；新增 `timeline` 子命令；快照落 `erp_data/_run/recovery/`（不进 trace 行，trace 记 ref） |
| 幂等与重试 | 写操作「单次机会」已代码化（erp_client._post:144-174，测试 test_write_timeout_unknown）；重试≤3+退避+抖动封顶 15s（agentlog.retry_call）；阶段幂等 done_stages（publish_one:561）；并发锁 tasklock（fcntl，退出码 7）；重发防双链（stage_publish:329、router precheck:299） | ① **无跨进程的「修复动作」幂等账本**——apply --execute 重跑会二次执行 fix_sku（幸而 fix_sku 是幂等设值，但 ttl-publish --force 重跑会重复提单！）；② `_attempt()`（publish_one:64）计数只在单 state 文件内，无全局最大重试预算——理论上「修完重跑 next」可以无限循环，只有纪律没有代码拦；③ 无限重试防护只在 HTTP 层（≤3），业务层「同一错误码重试 N 次仍失败→冻结转人工」不存在 | 新增 `erp_data/_run/recovery/ledger.jsonl`（operation_id=hash(case,op,target,内容指纹)，重复即 SKIP）；recovery 层带 max_recovery_attempts（默认 1，读 config）超限冻结；不动既有 HTTP 层重试 |
| 规则版本管理（P1） | rules 顶层 `version: 2026-11-25`；`config/pricing.yaml` 有 waiver_expires/confirmed 标记模式可借鉴；`official_focus_categories.json` 有 source 时效注释 | 规则无逐条 effective_date/last_verified_at/market/verification_status；「ERP 限制 vs TikTok 官方限制」未区分（failure_rules 里 12052055 库存上限是 TikTok 规则、filterAlreadyPublish 是 ERP 行为，现在混在一张表里没有 source_type 标注）；无法核实是否最新 | rules/knowledge 记录统一加 `source{type,url,last_verified_at}` + `market` + `verification_status`；`failure_knowledge.py stats` 输出待验证清单 |
| 经营数据评估（P1） | `backflow.py`：sync/due/mark/judge/stats/traffic/traffic-due 完整实现（脚本头 :12-28），T+2/7/20 时点、四象限判据在 `config/selection.yaml → cadence`；纪律「没回填就是空，绝不填 0」 | 有数据回流和 kill/放大判定，但**无分析报表层**：曝光×点击×加购×转化的漏斗诊断、异常归因（高曝低点击→主图/标题/价格）只写在 SKILL 文档里，没有出报告的脚本 | 新增 `scripts/business_analysis.py`：只读 backflow.csv + ttl 列表，有数据才出诊断，缺数据分区标 `INSUFFICIENT_DATA`（复用 backflow 纪律），不虚构效果 |

## 2. 全局观察（会改变改造方案的三个事实）

1. **地基是好的，别平行造轮子**：错误码正则、全角归一、`classify` 语义（多码复合命中）、脱敏模式表、
   写超时 unknown 纪律、四路验证链都已测试钉死。任何新模块必须 import 复用
   （`failure_router.classify` / `agentlog.event` / `prepublish_guard.cjk_paths` / `i18n.get`），
   不得复制粘贴出第二套口径——D3 教训（`ms_terms.py` 成为唯一词表出处）直接适用。
2. **无任何 LLM 基建**：仓库里连一个 OpenAI 兼容客户端都没有（唯一外部模型调用是 Aidge 图片 API
   `aidge_http.py` 与百炼选品 `bailian_sourcing.py`，都不是通用对话）。Tier-2 诊断必须自建
   最小客户端（stdlib、超时、降级、脱敏复用），且**默认离线**：`TT_LLM_DISABLE=1` 或无 key 时
   确定性层照常工作，LLM 缺席只影响未路由案例→全部转人工，符合「不把一切交给 LLM」。
3. **数据卫生风险**：`erp_data/_run/pipeline/` 有 615 个历史试验残留 state（docs/evaluation.md §4），
   评测 harness 与 recovery 账本必须默认读写 `erp_data/_run/recovery/` 与 `evaluation/` 自己的目录，
   并提供 `--root` 覆盖（failure_router.apply:456 已有先例），保证离线可测。

## 3. 改造方案与实施顺序

原则：**只加不改核心链路**。publish_one/erp_client/image_gate 的行为一律不动（除两处
向后兼容的可选参数扩展：agentlog.event 的 ctx 透传、agentlog CLI 的 timeline 子命令）。
新模块全部纯标准库、可离线、零真实写。

| 阶段 | 交付 | 落点（新建） | 复用 |
|---|---|---|---|
| P1 知识库 | 结构化故障知识记录（分类体系 A-D + 字段齐全）+ 检索器 | `references/failure_knowledge/`、`scripts/failure_knowledge.py` | failure_rules.json 15 条实测规则迁入知识记录并加字段；erp-pitfalls 码表 |
| P2 诊断 | 统一诊断管线：规则匹配→知识检索→确定性快照核对→结构化诊断 JSON（schema 校验）→ 未路由才走 LLM（可降级） | `scripts/recovery_diagnose.py`、`scripts/llm_client.py`、`scripts/jsonschema_lite.py` | failure_router.classify、prepublish_guard.cjk_paths/desc_paragraphs、agentlog |
| P3 修复 | 白名单确定性修复函数（中文映射/长度超限/重量补齐三场景）+ Planner（只出计划） | `scripts/recovery_tools.py`、`scripts/recovery_planner.py`、`config/recovery_policy.json` | i18n.get / sku_dict 词表、precheck 重量证据口径 |
| P4 执行 | Executor：LEVEL 0-3 授权、before/after 快照、质量复检、幂等账本、修复→校验→授权→幂等→重提→回查链（Mock adapter 验证） | `scripts/recovery_executor.py`、`evaluation/mock_erp.py` | tasklock、agentlog、四路验证口径 |
| P5 评测 | 50 案例三切分数据集 + 8 指标离线 runner + reports + 版本对比 | `evaluation/dataset/`、`evaluation/runner.py`、`evaluation/reports/` | failure_router.backtest 保留 |
| P6 观测 | 事件补模型/Prompt/知识版本与快照引用字段、timeline 查询 | `agentlog.py`（兼容性扩展）、测试扩展 | 既有 trace |
| P7 P1 项 | 规则元数据（source/市场/时效/待验证清单）+ 经营分析报表 | 知识记录字段、`scripts/business_analysis.py` | backflow.py、official_focus_categories 模式 |
| P8 文档 | 设计/评测/路线图三份 doc + README/SKILL 更新 | `docs/failure-recovery-design.md`、`docs/evaluation-plan.md`、`docs/implementation-roadmap.md` | — |

每阶段完成即跑 `python3 tests/run.py` 全量回归 + 新增测试，结果记入 roadmap 进度表。

## 4. 明确不做的事（防止过度工程）

- 不引入向量数据库/embedding/Agent 框架（LangGraph 等）：知识体量 50 条级，精确码+关键词+词重合足够，
  failure_router docstring 的 Tier-3 判据（「案例库规模超限才引入 embedding」）依然成立。
- 不让 LLM 生成可执行代码或直接写商品数据：LLM 只产受 schema 校验的诊断/候选方案 JSON，
  执行权永远在 recovery_tools 白名单函数手里。
- 不伪造「官方结论」：TikTok 官方错误码全集、妙手/货叮咚 FAQ 无法在线逐条核实的内容，
  以 UNVERIFIED 记录占位并标注待人工核实，不进入 auto_fix 白名单，不参与评测标准答案。
- 不动真实店铺的既有链路；所有新自动化测试全部离线 Mock（与 test_security_repo_hygiene 纪律一致）。
