# 结构化故障知识库

> 数据文件：`knowledge.jsonl`（一行一条 JSON 记录）。
> 读写入口：`scripts/failure_knowledge.py`（纯标准库，零依赖）。
> 定位：**诊断与规划的口径层**。修复命令执行口径仍在 `config/failure_rules.json`
> + `scripts/failure_router.py`，两者用 `rule_id` 双向对账（`check` 子命令强制）。

## 记录 schema（必填字段加粗）

| 字段 | 含义 | 约束 |
|---|---|---|
| **knowledge_id** | K-xxxx 稳定 ID | 唯一；引用进诊断/评测/trace |
| **version** | 记录级版本 | 内容变更时 +1 |
| error_code | 平台/ERP 错误码（主码） | 无码（快照检测型）填 null；多码在 symptoms 原文中含码即可路由 |
| **error_category** | 统一分类体系 | DATA_VALIDATION / PRODUCT_COMPLIANCE / API_AND_SYSTEM / ACCOUNT_AND_PERMISSION / UNKNOWN |
| error_subcategory | 细分 | 小写下划线 |
| rule_id | 关联 failure_rules.json 规则 | 规则存在则必须回填 |
| platform / erp / market | 归属边界 | **禁止把 ERP 特有行为写成 TikTok 官方规则**（platform=tiktok_shop 但 erp=kuaidizs 表示 ERP 侧观测）；market 未知填 ALL，禁止跨国套用 |
| title / symptoms / root_cause / solution | 语义内容 | symptoms 必须含报错原文片段（关键词命中靠它） |
| **auto_fix_allowed** | 是否允许自动修复 | ACCOUNT_AND_PERMISSION 恒 false；非 VERIFIED 恒 false（`effective_auto_fix` 代码强制） |
| fix_operations | 白名单修复操作 | 必须是 `scripts/recovery_tools.py` 已实现的操作名 |
| preconditions | 自动修复前置条件 | 执行器逐条核对 |
| **verification** | 修复后验证方法 | 空 = 不允许进入 LEVEL 2+ |
| **retry_policy** | {mode, max_attempts, verify_before_retry} | mode ∈ none/backoff/verify_first；mode≠none 时 max_attempts≥1（杜绝无限重试） |
| risk_level | low/medium/high | high 不进自动修复 |
| **permission_level_max** | 该故障允许的最高自动化等级 0-3 | 默认体系见 `config/recovery_policy.json` |
| **source** | {type, url, ref, last_verified_at} | type ∈ project_log/erp_faq/official_doc/project_config/taxonomy；ref 必填（可溯源） |
| **verification_status** | VERIFIED / UNVERIFIED / STALE / SUPERSEDED | UNVERIFIED = 分类占位（无实测样本），**不得参与自动修复与评测标准答案** |

## 纪律（与 SKILL.md 同源）

1. **只收实测**。规则/知识来源 = erp_data 真实 fail 日志、SKILL.md 已标 VERIFIED 的结论、
   agentlog/erp_client 已代码化并有测试钉死的行为。未经验证的错误码、修复规则、平台政策
   **禁止标记为官方结论**；需要占位时用 `verification_status: UNVERIFIED` +
   `source.type: taxonomy`（例：K-0028 店铺停用——分类体系要求存在，但项目日志无样本）。
2. **TikTok 官方 vs ERP 限制分开**。`collect_record_not_found`（K-0013）是 kuaidizs ERP 行为，
   `filterAlreadyPublish`（K-0015）是 ERP 参数语义——都不是 TikTok 官方限制。
3. **升级路径**：LLM/人工确诊新故障 → 先回填本表（source 写清证据出处）→
   再回填 `config/failure_rules.json`（可路由）→ 加 golden case → `check` + `backtest` 全绿才算闭环。
4. **过期识别**：`python3 scripts/failure_knowledge.py stale --days 120`（退出码 1=有待核实项，可挂 CI/定时）。
5. 评测数据集（`evaluation/dataset/`）的标准答案只能引用本表 VERIFIED 记录。

## CLI

```bash
python3 scripts/failure_knowledge.py check                 # schema + 规则表对账（CI）
python3 scripts/failure_knowledge.py match --text "<报错原文>" [--code 12052250]
python3 scripts/failure_knowledge.py code 12052055         # 精确查询
python3 scripts/failure_knowledge.py stale [--days 120]    # 待核实清单
python3 scripts/failure_knowledge.py stats                 # 分布 + 可自动修复清单
```
