#!/bin/bash
cd "$(dirname "$0")" || exit 1
for f in logs/server.pid logs/mediamtx.pid; do
  if [ -f "$f" ]; then kill "$(cat "$f")" 2>/dev/null; rm -f "$f"; fi
done
# 兜底：按命令行匹配本项目进程
pkill -f "$PWD/mediamtx.yml" 2>/dev/null
pkill -f "$PWD/.venv/bin/python server.py" 2>/dev/null
echo "已停止"
