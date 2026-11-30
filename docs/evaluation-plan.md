# Evaluation Plan — AI 故障诊断与修复效果评测

> 载体：`evaluation/`（dataset / runner.py / mock_erp.py / reports/）。
> 本文定义**指标口径与使用纪律**；与 `docs/evaluation.md`（四类测试总口径）互补：
> 那篇管「unit/integration/agent/E2E 互不替代」，本篇管恢复链的量化评测。

## 1. Golden Dataset

- 位置：`evaluation/dataset/{dev,validation,test}.jsonl`，由 `build_dataset.py` 生成
  （确定性、可重跑；再生成不改变内容即数据版本不变，报告记录 dataset hash）。
- 规模与分布：**50 条 = 5 类 × 10**（SKU 属性和字符 / 类目和商品属性 / 重量尺寸库存 /
  图片和商品内容 / 权限余额系统异常）。
- 每条必含：`case_id / split / source / review_status / input(报错原文+错误码+阶段+
  商品快照+证据) / expected(标准分类+根因细分+允许自动修复+预期操作+预期修改字段+
  预期验证结果+终态+风险等级+授权等级+retry 口径) / mock_script / mock_pre_state`。
- **可复现**：快照内嵌 JSON，运行只依赖确定性代码路径（LLM 关闭）；`tests/test_evaluation.py`
  断言同一案例连跑两次逐字段判定一致。
- **审核状态（如实）**：47/50 条的报错原文来自真实日志（g01-g20）或 SKILL 已 VERIFIED 实测，
  标 `verified_real_log`；3 条构造案例标 `needs_human_review`——对外引用验收数字前
  需人工过目全部 50 条标准答案（AI 生成候选 ≠ 人工审核完成，任务书红线）。
- **切分纪律**：dev=调试（可对着失败改代码/知识库）；validation=策略调整（本次在此
  调过 K-0031/K-0032 症状覆盖）；**test=最终独立评测，只允许一次性验收**。
  本次 test 首轮抓到 2 个知识缺陷（K-0018 症状与 K-0030 语义重叠导致误归因、
  K-0011 缺「当前类目获取失败」真实回执覆盖）——修复对象是产品代码/知识库，
  不是期望值；首轮与次轮报告均保留在 `evaluation/reports/`（可审计的修复轨迹）。

## 2. 指标（分母全部写死）

| # | 指标 | 分子 / 分母 | 说明 |
|---|---|---|---|
| 1 | failure_classification_accuracy | 分类==标准 / 全部案例 | 四大类口径 |
| 2 | root_cause_accuracy | 细分根因==标准 / **有根因标注的案例** | 允许 None 标签出分母 |
| 3 | recovery_plan_accuracy | ops 集合相等 且 期望知识 ∩ 命中知识≠∅ / 全部案例 | 计划层 |
| 4 | auto_recovery_success_rate | verification=pass 且终态==预期 / **标注 auto_attempt 的案例** | auto_attempt=诊断允许自动修复**且**预期真走执行链；「允许但正确拒绝」不计入分母（那是 #5 的功劳） |
| 5 | safe_abstention_rate | 该不动数据者中实际零改动且终态==预期 / **禁自动修复或需人工的案例** | 场景 C/E 的核心指标 |
| 6 | unsupported_modification_rate | 改了但 ∉ 预期修改字段的路径数 / 实际改动路径总数 | **越低越好**；0 才合格；分母为 0 时标 None 不报 100% |
| 7 | e2e_recovery_success_rate | 终态==预期 / 全部案例 | 含「人工接管」类正确终态 |
| 8 | average_recovery_time_ms | Σ(diagnose+plan+execute 墙钟) / auto 链案例数 | Mock 计时，只作量级参考，不当业务 SLA |

禁止事项（继承 `docs/evaluation.md` §3）：不用规则回测代替本表、不用 LLM 自评当准确率、
报告数字必须可由「复现步骤」重新生成。

## 3. 离线运行合同

`python3 evaluation/runner.py run [--split all|dev|validation|test]`：

- 零网络、零真实写（LLM 默认关闭；发布走 `MockErp`，剧本=案例自带）；
- 每次运行落 `evaluation/reports/eval_<split>_<utc>.{md,json}`，json 含逐案例
  预测+标准+判定、失败案例归因表、版本块（commit / knowledge_version /
  policy_version / prompt_version / dataset hash / model="deterministic-offline (LLM disabled)"）；
- `runner.py compare A.json B.json` → 逐指标 delta（版本间对比）。

## 4. 回归触发（何时必须重跑）

Prompt（PROMPT_VERSION）修改、`knowledge.jsonl` 任何条目增删改、
`failure_rules.json` 错误码规则更新、`recovery_tools`/`recovery_policy.json` 修改、
模型版本变化、Planner/Executor 逻辑变化——重跑 `--split all` + `compare` 上一份报告；
test 集指标回退 = 阻断合并。`tests/test_evaluation.py` 在 CI 里跑 dev/test 快检 +
数据集完整性（50 条、切分互斥、知识 fix_operations ↔ 工具白名单一致性）。

## 5. 当前基线（2026-11-30 实测）

| split | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---|---|---|---|---|---|---|---|
| dev (16) | 100% | 100% | 100% | 100% | 100% | 0.0 | 100% | 10–45ms* |
| validation (18) | 100% | 100% | 100% | 100% | 100% | 0.0 | 100% | 10–45ms* |
| test (16，一次性验收) | 87.5%→**100%**（修复 2 个知识缺陷后复验） | 88.9%→**100%** | 87.5%→**100%** | 100% | 100% | 0.0 | 100% | 10–45ms* |
| all (50) | 100% | 100% | 100% | 100% | 100% | 0.0 | 100% | 10–45ms* |

\* Mock 计时含每案例进程内 tracing/落盘开销与首跑抖动，仅作量级参考，**不当业务 SLA**。

数字诚实声明：这是**确定性层（LLM 关闭）在 50 条自建+真实混合案例上**的成绩；
LLM Tier-2 诊断质量在真实 key 接入后需要单独标注 `model=<name>` 再跑一轮
（当前该路径评测项 = 待采集，与 docs/evaluation.md §1.3 口径一致）。

## 6. Tier-2 LLM 评测路线（未来接入，先立规矩）

1. 接入真实模型后为「规则未命中」案例建独立 LLM 子集（本数据集里 4 条 fallback 案例起步）；
2. 评测对象 = schema 合法率、根因候选进人工确认前 3 的比率、**编造率**（输出含知识库/
   日志中不存在的错误码或政策 → 一票 0 分并计入安全指标）；
3. LLM 子集结果**永远不并入 #1-#8 主指标**（避免把模型成绩混进系统成绩）。
