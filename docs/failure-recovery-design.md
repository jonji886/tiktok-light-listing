# Intelligent Failure Recovery — 设计文档

> 2026-11-30 企业级改造交付物。对应代码：`scripts/failure_knowledge.py`、
> `recovery_diagnose.py`、`recovery_tools.py`、`recovery_planner.py`、
> `recovery_executor.py`、`evaluation/mock_erp.py`；数据：`references/failure_knowledge/knowledge.jsonl`、
> `config/recovery_policy.json`。测试：`tests/test_failure_knowledge / test_recovery_diagnose /
> test_recovery_tools / test_recovery_planner / test_recovery_executor / test_acceptance_scenarios`。

## 1. 设计原则（与既有架构的接续关系）

1. **三层分工不变、各补其一**：
   - `failure_router`（已有）= Tier-1 错误码→修复命令的**执行口径**；
   - 新增 **knowledge（口径层）** = 分类体系/根因/前置条件/权限等级/重试策略/来源时效；
   - 新增 **diagnose/planner/executor（恢复层）** = 把「路由到了规则」升级为
     「诊断→计划→授权→修复→验证→重提→回查→留痕」的闭环。
   两层通过 `rule_id` 双向对账（`failure_knowledge.py check` 强制），杜绝口径漂移。
2. **AI 理解、代码执行、评测验证**：LLM 只产受 schema 校验的诊断候选
   （`confidence` 不解锁任何写权限，`auto_fix_allowed` 恒压 False、`requires_human_approval`
   恒 True）；执行权只在下述白名单纯函数手里。
3. **确定性优先**：错误码精确匹配 → 关键词 → 轻量词重合语义（无 embedding/向量库，
   33 条量级全量可路由，超过规模再按 failure_router Tier-3 判据升级）。
4. **默认最保守**：`recovery_policy.default_level = 1`（只出计划）；升级按故障类型逐个
   白名单化（`allowed_level3_knowledge` 目前只有 K-0003 / K-0015，均为产线实测）。

## 2. 故障分类体系（统一 taxonomy）

四大类 + 细分（完整记录见 knowledge.jsonl，33 条：DATA 14 / COMPLIANCE 5 / API 8 / ACCOUNT 5 / UNKNOWN 1）：

| 大类 | 细分（举例） | 默认策略 |
|---|---|---|
| DATA_VALIDATION | attr_value_cjk / duplicate_attr_value / seller_sku_duplicate / sku_value_overlong / stock_out_of_range / package_weight_missing / package_dims_missing / description_empty / item_model_corrupted / missing_required_attribute / price_invalid / data_sync_pending | auto_whitelist（白名单内）或 plan_human |
| PRODUCT_COMPLIANCE | banned_word_content / image_source_unreachable / category_region_unavailable / brand_qualification_missing / attribute_product_mismatch | plan_human（文案/图片/资质判定不归自动修复） |
| API_AND_SYSTEM | api_timeout / rate_limit / network_error / external_service_error / data_format_error / business_rule_generic / erp_request_id_misuse / publish_silently_filtered | retry_verify（纯传输重试，移交 `_post`）或 auto_whitelist（显式重提类） |
| ACCOUNT_AND_PERMISSION | auth_expired(703) / permission_denied(403) / deposit_insufficient / shop_config_missing / shop_suspended | **manual_handoff + 停止重试（永久禁自动修复）** |

每条记录字段：`error_code / error_category / root_cause / evidence(source.ref) /
recovery_strategy / retry_policy{mode≤5 attempts, verify_first} / auto_fix_allowed /
fix_operations / preconditions / verification / permission_level_max / risk_level /
market / verification_status / last_verified_at`——UNKNOWN/UNVERIFIED 记录不参与自动修复
（`effective_auto_fix()` 代码强制）。**ERP 行为与 TikTok 官方规则分开标注**
（`platform` vs `erp` 字段；K-0013/K-0015 属 ERP 侧）。

## 3. 诊断管线（recovery_diagnose）

```
输入 {task_id, product_id, error_code, error_message, current_stage,
      product_snapshot, evidence, execution_logs}
  │ ① failure_router.classify（同一张规则表，含全角归一/多码复合命中）
  │ ② failure_knowledge.search（精确码 100 分 > 关键词 10 分 > 词重合 Jaccard 兜底）
  │ ③ check_snapshot 确定性核对（CJK/长度/重复/货号重复/重量/尺寸/库存/描述）
  │    —— 无报错原文也能从快照单独出诊断（场景 C/D 前置）
  │ ④ 合成：阻断域优先（ACCOUNT > COMPLIANCE > DATA/API）；
  │    证据闸（补重量/尺寸必须有 source∈白名单 + unit=g|kg 的证据，否则拒）；
  │    auto_fix_allowed = 全部命中记录 VERIFIED 且允许 ∧ 快照在场（重提类除外）
  │ ⑤ 全空 → Tier-2 LLM（可选，默认离线关）：
  │    llm_client.chat_json（OpenAI 兼容/超时/有限退避/降级）
  │    → 输出必经 jsonschema_lite 校验 → auto_fix 恒 False / 必须人工 / confidence≤0.5
  │    无效输出 → fallback（UNKNOWN + 人工 + 回填指引）
  ▼
诊断 JSON（DIAGNOSIS_SCHEMA 校验后输出；含 knowledge_version/prompt_version/model_name）
```

LLM 输出校验失败、网络失败、无 key 三种情况统一降级为 fallback 诊断——**降级是合同**。
退出码：0=存在可自动执行策略；1=需人工；2=用法/schema 错误。

## 4. 分级授权模型（recovery_policy.json）

| LEVEL | 含义 | 谁解锁 |
|---|---|---|
| 0 | 只诊断 | ACCOUNT_AND_PERMISSION 类上限（executor 对任何写直接拒绝） |
| 1 | 计划+建议，人工确认（**默认**） | 所有类型起点 |
| 2 | 白名单确定性修复（本地快照+复检，不发布） | 该类型 `permission_level_max≥2` |
| 3 | 修复+重提（先查远端+幂等+预算） | `allowed_level3_knowledge` 显式列出的类型（当前 K-0003/K-0015） |

等级链：`ceiling = min(知识记录上限, 分类上限, 诊断上限)`；
`level = min(ceiling, default_level)`；执行时必须显式 `--authorize-level ≤ ceiling`，
越级 → `stage=authorization` 拒绝且零写入。高风险（risk=high）/合规/资质/账号类
**任何授权都不解锁自动修复**（双保险：planner 不产 ops + executor basis 校验）。

## 5. Planner / Executor 职责分离

**Planner**（`recovery_planner.build_plan`）：只读。把诊断+快照变成计划：
操作候选 = 知识 `fix_operations` ∩ `recovery_tools.OPS` 白名单；**对着缺陷才开刀**
（`_OP_DETECT` 存在性检测），每个操作先在副本上真实演算，把 before/after 变化写进
`expected_before/expected_after`（不是文案，Executor 重放可复算，测试钉死）；
演算被拒的操作转为 `escalation`（含「拒绝猜测」原因）。输出过 `PLAN_SCHEMA`。

**Executor**（`recovery_executor.execute`）：唯一执行者。合同链：
计划 schema → 白名单 → LEVEL 授权 → 依据核验（basis ∈ 知识库、非账号域）→
before 快照落盘 → tasklock → **幂等账本**（`erp_data/_run/recovery/ledger.jsonl`，
`plan_id:op_id` 为键；applied_verified → 重跑 SKIP 且不再触远端；
applied_unverified 超 `max_recovery_attempts` → 冻结转人工）→ 逐操作应用 →
**整体 recheck 复检** → after 快照落盘 → LEVEL 3 才走重提：
`query_state` 先查远端（ACTIVATE 跳过防双链接 / INITIAL 等待审核）→ save → publish →
**超时=unknown 再回查**（回查命中已创建即停，绝不盲重发）→ 终态回查（on_sale / pending_review /
publish_failed / human_handoff）。每一步都落 agentlog 事件（ctx 携带 operation_id /
before/after 快照引用 / verification_result / knowledge_version / policy_version /
model_name / prompt_version）。

真实 ERP 接线刻意**不存在**：executor 只认 adapter 接口合同
（`get_item/save_item/query_state/publish`，`evaluation/mock_erp.py` 为实现示例）。
把 erp_client 桥接进 adapter 属部署期人工授权动作（README 标注为未完成项）。

## 6. 白名单修复操作（第一批三场景 + 两个已产线实测）

| 操作 | 场景 | 判定规则（全部拒绝路径见 tests） |
|---|---|---|
| `translate_attr_cjk` | SKU 属性中文字符映射 | 词表唯一命中（i18n 全值 or ms_terms 成分替换后无中文残留；货号必须有审核码表映射）；**任一字段映射不了 → 整体放弃（原子性）** |
| `shorten_overlong_value` | SKU 属性长度超限 | 只认词表已审短值或纯尺寸保形；截尾砍语义一律拒绝 |
| `fill_weight_from_evidence` / `fill_dims_from_evidence` | 重量/尺寸缺失 | 证据 `source ∈ {detail_param_table, supplier_written_confirm, package_image_ocr, erp_weight_record}` + 值域（重量必须带 unit=g|kg）；否则拒绝（场景 C） |
| `dedupe_attr_values` / `dedupe_seller_sku` | 12052251 重复值 / 货号重复 | 首个保留、后续确定性加后缀且预留截断位（D7 教训）；仍撞车 → 放弃 |
| `cap_stock` | 12052055 库存超限 | 收敛到业务默认值（非按品猜测） |
| （执行链动作）`resubmit_force` | K-0015 静默跳过 / K-0013 ID 用错 | 只在 LEVEL 3 + 先回查 + 幂等账本 + 预算内可达 |

词表唯一出处与生产同源（`i18n.py` / `ms_terms.py`），**禁止 AI 猜测重量/尺寸/库存/价格**。
审计顺带修复的真实缺陷：`ms.csv` 带 UTF-8 BOM 导致 `i18n._load` 整表静默失效——已改
`utf-8-sig` 并加回归（`tests/test_recovery_tools.py`）。

## 7. 重新提交与最终状态判定

纪律不变且代码化：修复 → 字段校验（recheck）→（授权检查）→ 幂等检查（ledger）→
重提（先 `query_state`）→ 状态回查。**ERP 受理成功 ≠ 发布成功**：终态唯一口径仍是
平台侧 `productStatus == ACTIVATE`（`site_goods.py status`，真实链路）/
mock 下同接口合同。超时三分法（成功/失败/**未知**）在本层同样成立：
`publish` 异常 → 先回查 → 已创建=pending_review（零重发）；未创建=达预算转人工。

## 8. 与 observability / evaluation 的咬合

- 诊断/计划/执行全部事件进同一 task_id 轨迹（`agentlog.py timeline` 一条命令还原
  阶段×attempt×耗时×verify）；快照只落文件，trace 记 ref（行保持轻量）。
- 评测 harness（`evaluation/runner.py`）驱动的就是这三个函数——评测通过 = 这条链
  在 50 个可复现案例上全绿；每次运行记录 `knowledge_version / policy_version /
  prompt_version / commit / model 标注`，回归触发（知识库/policy/工具/prompt 变更）
  时新旧报告 `runner.py compare` 出 delta（真实示例：首轮 test 验收抓到
  K-0018/K-0011 两处知识缺陷，修复前后 classify 0.875→1.0，报告保留在
  `evaluation/reports/`）。

## 9. 威胁模型与边界（不夸大）

- 评测全 Mock：无真实写；真实店铺数据修复的最后一公里（ERP adapter 桥接）未接线，
  需要人工授权部署——这是刻意的，不是遗漏。
- LLM 不可用/被污染 → 系统退化为「规则+快照确定性层 + 人工」，核心链路无损。
- 知识库时效：`failure_knowledge.py stale --days 120` 退出码 1 = 有待核实项（可挂 CI/定时）。
- 日志永不比业务重要：trace 写入全 try/except 静默（继承 agentlog 既有合同）。
