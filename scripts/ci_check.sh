#!/usr/bin/env bash
# 离线 CI 检查：静态 lint + 测试套件 + 定价自洽 + 配置/数据契约漂移自检 + 文档与指标对账。
# 不需要网络、不需要 ERP token；WARNING（未核实费率等）不阻断，FAIL 才退出非 0。
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== 0/7 ruff 静态检查（语法级/未定义名/重复键/重复import；配置见 pyproject.toml） =="
if command -v ruff >/dev/null 2>&1; then
  ruff check .
elif python3 -c "import ruff" >/dev/null 2>&1; then
  python3 -m ruff check .
else
  # 本地未装 ruff 时降级为提示（不阻断离线自检）；CI workflow 里已 pip 安装，必跑。
  echo "SKIP: 未找到 ruff（本地可 pip install ruff；CI 中此项已安装并强制执行）"
fi

echo "== 1/7 离线测试套件 =="
python3 tests/run.py

echo "== 2/7 定价配置自洽 =="
python3 scripts/pricing_calc.py --check

echo "== 3/7 配置与数据契约漂移自检（离线） =="
python3 scripts/health_check.py --skip-net --ci

echo "== 4/7 故障知识库 schema/规则对账（2026-11-30 新增） =="
python3 scripts/failure_knowledge.py check

echo "== 5/7 恢复链评测 dev 快检（指标门禁；报告写临时目录不入库） =="
python3 evaluation/runner.py run --split dev --gate --out "$(mktemp -d)/reports"

echo "== 6/7 文档与指标对账（绑定点必须等于现算值 + 过期口径黑名单） =="
python3 scripts/doc_consistency.py check

echo "== CI 全绿 =="
