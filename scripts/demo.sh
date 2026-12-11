#!/bin/sh
# 一键离线 demo：全部使用 mock 工人，状态写在 .demo/ 里，不影响正式账本。
cd "$(dirname "$0")/.."
PY=.venv/bin/python
[ -x "$PY" ] || PY=python3
export AGENT_HUB_MOCK=1 AGENT_HUB_STATE=.demo
rm -rf .demo

step() { printf '\n\033[1;36m== %s ==\033[0m\n' "$1"; }
hub()  { printf '\033[2m$ python hub.py %s\033[0m\n' "$*"; "$PY" hub.py "$@" </dev/null; }

step "1. 检查本机 CLI"
hub doctor

step "2. 代码任务：codex 写 → claude 审，第 1 轮打回，第 2 轮通过"
hub run "实现一个斐波那契函数并附测试"

step "3. 同一任务重跑：账本里已完成的步骤全部跳过"
hub run "实现一个斐波那契函数并附测试"

step "4. 发布任务：评审通过后停在 HUMAN_GATE 等人确认"
hub run "发布本周更新说明"

step "5. 人工放行后重跑，从断点继续"
hub approve
hub run "发布本周更新说明"

step "6. 评审一直不通过：2 轮后停下交给人"
AGENT_HUB_MOCK_REVIEW=reject hub run "重构日志模块的代码"

step "7. 任务状态与账本"
hub status
printf '\033[2m$ tail -n 3 .demo/ledger.jsonl\033[0m\n'
tail -n 3 .demo/ledger.jsonl
