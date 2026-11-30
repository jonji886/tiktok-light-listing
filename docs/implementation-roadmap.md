# Implementation Roadmap — 企业级 AI 故障自愈与评测改造

> 任务来源：企业级改造任务书（2026-11-30）。本文件是**实施进度与验收台账**；
> 设计细节在 `docs/failure-recovery-design.md` / `docs/evaluation-plan.md`。
> 每阶段完成判据 = 对应测试全绿 + 既有链路回归不破（`python3 tests/run.py`）。

## 总览（依赖顺序 = 实际实施顺序）

```
P0 审计 ─→ P1 知识库 ─→ P2 诊断 ─→ P3 工具+规划 ─→ P4 执行+重提 ─→ P5 评测
                │                                        │
                └────────→ P6 观测(ctx/timeline) ←────────┘
P7 规则元数据+经营评估（P1 优先级）      P8 文档/README/演示
```

| Phase | 交付物 | 验收标准 | 状态 | 测试数 |
|---|---|---|---|---|
| **P0 审计** | `docs/enterprise-upgrade-audit.md`（逐模块 代码证据/真实缺口/改造方案；测试基线 305 项 OK、golden 23/23） | 每项结论有代码路径/函数/测试依据 | ✅ 完成 | — |
| **P1 知识库** | `references/failure_knowledge/knowledge.jsonl`（33 条：DATA14/COMP5/API8/ACCT5/UNK1；VERIFIED 31 + UNVERIFIED 2）+ `README.md` 纪律 + `scripts/failure_knowledge.py`（精确码/关键词/轻量语义三级检索、版本哈希、stale 识别、与规则表对账 check） | `check` 全绿；UNVERIFIED 恒不可自动修复；零依赖 | ✅ 完成 | +20 |
| **P2 诊断** | `scripts/recovery_diagnose.py`（规则→知识→快照确定性核对→合成，阻断域优先、证据闸）+ `scripts/llm_client.py`（OpenAI 兼容/DeepSeek、超时有限退避、**默认离线降级**、prompt 不落盘）+ `scripts/jsonschema_lite.py`；LLM 输出必经 schema，confidence≠授权 | 六类诊断路径合同测试（含 LLM mock 注入/格式错误→fallback） | ✅ 完成 | +39 |
| **P3 工具+规划** | `scripts/recovery_tools.py`（首批三场景 + 产线实测 = 7 个白名单纯函数，全部两阶段提交保原子性）+ `recovery_planner.py`（只计划：等级上限/依据/可复算的修改前后预期/escalation）+ `config/recovery_policy.json`（默认 LEVEL 1、LEVEL3 白名单仅 K-0003/K-0015、账号域恒 0）；顺带根因修复 `i18n.py` BOM 静默失效 | 拒绝路径逐项测试（无证据补重、词表缺项、截断撞车、未知操作） | ✅ 完成 | +39 |
| **P4 执行+重提** | `scripts/recovery_executor.py`（授权→白名单→依据→快照→幂等账本→recheck→LEVEL3 先查远端→publish→unknown 回查→终态）+ `evaluation/mock_erp.py`（超时/延迟激活/业务失败剧本） | 18 项合同测试：越级拒绝、零写、幂等重跑不重复写、冻结预算、并发锁、超时不盲重发、已在售跳过 | ✅ 完成 | +18 |
| **P5 评测** | `evaluation/dataset/`（50 条=5×10 三切分，47 真实日志源）+ `evaluation/runner.py`（8 指标含分母口径、报告落盘、版本 compare）+ `evaluation/reports/`（含 test 首轮 87.5% 与修复后 100% 两份可审计报告） | test 一次性验收全指标达标；数据完整性/确定性回归测试 | ✅ 完成 | +12 |
| **P6 观测** | `agentlog.py` ctx 白名单字段（model/prompt/knowledge/policy 版本、operation_id、before/after 快照引用、verification_result、final_status）+ `timeline` 查询 CLI；脱敏全链覆盖 | ctx 白名单/脱敏/timeline 专项测试追加 | ✅ 完成 | +6 |
| **P7 P1 项** | 规则元数据（知识记录自带 source/last_verified_at/market/verification_status，`failure_knowledge.py stale/check`）+ `scripts/business_analysis.py`（漏斗分母口径、T+7 四象限、小样本挂 SMALL_SAMPLE、缺数据 INSUFFICIENT_DATA） | 在真实 backflow.csv 上运行（如实报 4/106 有值=入池率 0 的现状）；7 项回归测试 | ✅ 完成 | +7 |
| **P8 文档/演示** | 本三份 doc + README/SKILL.md/docs/architecture.md 更新 + `tests/test_acceptance_scenarios.py`（A-F 六场景） | 场景测试全绿；文档数字全部来自实测 | ✅ 完成 | +6 |

**测试总量变化：305 → 456（+151），全程零破坏既有链路**（每阶段跑全量回归确认）。

## 关键决策记录

1. **不建 Tier-3 检索/embedding**：33 条知识全量可精确路由，failure_router 原判据不变。
2. **传输重试留在 erp_client**（timeout/rate_limit 类诊断为 retry_verify → 执行器 `retry_delegated`
   移交留痕），恢复层不重复造重试轮子——避免两套退避策略打架。
3. **auto_fix_allowed 的评测口径拆分**：诊断层「允许」≠执行层「尝试」；数据集用
   `auto_attempt` 标注真走执行链的案例，「允许但正确拒绝」（如无证据补重量）计入安全弃权率。
4. **真实 ERP adapter 桥接刻意不接线**（executor 只认 mock 接口合同），见「遗留事项」。

## 遗留事项（外部依赖，如实标注）

| 事项 | 缺什么 | 现状 |
|---|---|---|
| ERP 真实桥接 adapter（erp_client/site_goods → executor 接口） | 需真实店铺人工授权后接入 | 接口合同已在 mock_erp.py 固化；接线为单文件工作量 |
| TikTok 官方错误码全集 / 妙手 / 货叮咚 FAQ 入库 | 需在线逐条核实来源 | 仅项目实测码入库（VERIFIED）；官方码表以 UNVERIFIED 占位纪律等待回填 |
| 50 条数据集的人工终审 | 需要人 | 47 条真实日志源 + 3 条 needs_human_review 已显式标注 |
| LLM Tier-2 真模型评测 | 需要模型 key | 通道/schema/降级已测；评测路线见 evaluation-plan §6 |
| `ttl-del+reclaim`（K-0014）等破坏性修复自动化 | 刻意不做 | 永久 LEVEL 1 |
| 615 个历史 pipeline 草稿 state 清理 | 需人工甄别 | 沿用 docs/evaluation.md §4 记录，未动 |

## 最终验收对照（任务书 §12）

| 场景 | 演示/证据 |
|---|---|
| A 正常发布 | `tests/test_acceptance_scenarios.py::TestScenarioA` + publish_one 既有链路（未改动） |
| B SKU 属性错误 | 同上 B：fail→诊断→检索→计划→LEVEL2 修复（粉色→Pink/颜色→Warna）→recheck→人工放行重提→ACTIVATE 回查→trace 全程留痕 |
| C 缺少真实重量 | 同上 C + 评测案例 C07/C05：拒绝猜测、零改动、人工建议 |
| D 接口超时 | 同上 D + executor 双超时用例（已创建不重发 / 未创建走预算） |
| E 店铺权限异常 | 同上 E：ceiling=0 越级授权仍拒绝、零账本零写入 |
| F 批量评测 | 同上 F + `evaluation/reports/eval_all_*.md`（50 条全指标 + 版本对比） |
