#!/bin/bash
# 在访达里双击这个文件，就会打开终端，一步步接入你自己的 AI。
cd "$(dirname "$0")/.." || exit 1
PY=.venv/bin/python
[ -x "$PY" ] || PY=python3
"$PY" hub.py add-agent
echo
read -n 1 -s -r -p "按任意键关闭窗口"
