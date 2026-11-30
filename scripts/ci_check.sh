#!/usr/bin/env bash
# 离线 CI 检查：测试套件 + 定价自洽 + 配置/数据契约漂移自检 + 文档与指标对账。
# 不需要网络、不需要 ERP token；WARNING（未核实费率等）不阻断，FAIL 才退出非 0。
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== 1/6 离线测试套件 =="
python3 tests/run.py

echo "== 2/6 定价配置自洽 =="
python3 scripts/pricing_calc.py --check

echo "== 3/6 配置与数据契约漂移自检（离线） =="
python3 scripts/health_check.py --skip-net --ci

echo "== 4/6 故障知识库 schema/规则对账（2026-11-30 新增） =="
python3 scripts/failure_knowledge.py check

echo "== 5/6 恢复链评测 dev 快检（指标门禁；报告写临时目录不入库） =="
python3 evaluation/runner.py run --split dev --gate --out "$(mktemp -d)/reports"

echo "== 6/6 文档与指标对账（绑定点必须等于现算值 + 过期口径黑名单） =="
python3 scripts/doc_consistency.py check

echo "== CI 全绿 =="
