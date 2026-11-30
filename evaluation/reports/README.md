# 评测报告存档

由 `python3 evaluation/runner.py run --split <split>` 生成；`--compare A B` 做版本对比。
每次报告都带版本块（commit / knowledge_version / policy_version / prompt_version /
dataset hash / model 标注），**数字不得手工编辑**。

## 保留的报告与用途（2026-11-30 首次评测）

| 文件 | 用途 |
|---|---|
| `eval_dev_20261130T095238.*` | dev 集（调试后状态，16 条） |
| `eval_validation_20261130T095306.*` | validation 集（知识库症状覆盖调整后，18 条） |
| `eval_test_20261130T095312.*` | **test 首轮一次性验收**：87.5% 分类/方案准确率，暴露 2 个知识库归因缺陷（K-0018 症状与 K-0030 语义重叠、K-0011 缺「当前类目获取失败」覆盖） |
| `eval_test_20261130T095330.*` | 修复知识缺陷后的 test 复验：8 指标达标 |
| `eval_all_20261130T101151.*` | 全量 50 条 + 最终 CLI 冒烟口径 |

保留首轮失败报告是刻意的：**验收发现缺陷 → 修复 → 复验**的轨迹必须可审计，
不能只留在「最后一切正常」的结论里。

对比示例：

```bash
python3 evaluation/runner.py compare \
  evaluation/reports/eval_test_20261130T095312.json \
  evaluation/reports/eval_test_20261130T095330.json
```
