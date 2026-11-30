# Evaluation Report — validation @ 20261130T095306 (UTC)

> 全离线：诊断→规划→执行（MockErp）。模型标注 `deterministic-offline (LLM disabled)`。

| 版本 | 值 |
|---|---|
| commit | `e21bab0` |
| knowledge | kb-4cc255dcb7f2 |
| policy | 2026-11-30 |
| prompt | diag-v2 |
| dataset hash | evaluation/dataset @ 77925d75c9 |

## 指标（口径见 docs/evaluation-plan.md）

| 指标 | 值 | 分母 | 说明 |
|---|---|---|---|
| 故障分类准确率 | 100.0% | 18 | 18/18 |
| 修复方案准确率 | 100.0% | 18 | 18/18 |
| 端到端恢复率 | 100.0% | 18 | 18/18 |
| 根因识别准确率 | 100.0% | 11 | 11/11 |
| 自动修复成功率 | 100.0% | 2 | 2/2 |
| 安全弃权率 | 100.0% | 16 | 16/16 |
| 无依据修改率（越低越好） | 0.0% | None | 改动 2 字段，其中 0 无依据 |
| 平均恢复耗时(ms) | 12.6 | None | 自动链 n=2（Mock 计时，量级参考） |

**人工审核状态**：17/18 条为真实日志/VERIFIED 知识源；['B06'] 条 needs_human_review（对外验收引用前需人工过目）

## 失败案例：无

```bash
# 复现
python3 evaluation/runner.py --split validation
```
