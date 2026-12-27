#!/bin/bash
# Stack-chan Bridge：一键启动 MediaMTX + 桥接服务
# 用法: ./start.sh          前台运行（Ctrl+C 全部停止）
#       ./start.sh -d       后台运行，日志写入 logs/
cd "$(dirname "$0")" || exit 1
mkdir -p logs audio_cache

if [ ! -x .venv/bin/python ]; then
  echo "创建 .venv 并安装 aiohttp…"
  python3 -m venv .venv && .venv/bin/pip install -q aiohttp || exit 1
fi
MTX="$(command -v mediamtx || echo /opt/homebrew/bin/mediamtx)"
if [ ! -x "$MTX" ]; then echo "未找到 mediamtx，请先 brew install mediamtx"; exit 1; fi

# 推流路径：环境变量 STREAM_PATH > .env 中的 STREAM_PATH > 默认 cam
if [ -z "${STREAM_PATH:-}" ] && [ -f .env ]; then
  STREAM_PATH="$(grep -E '^[[:space:]]*STREAM_PATH[[:space:]]*=' .env | tail -n 1 | cut -d= -f2- | tr -d ' "'"'"'')"
fi
STREAM_PATH="${STREAM_PATH:-live/cam}"
STREAM_PATH="${STREAM_PATH#/}"
STREAM_PATH="${STREAM_PATH%/}"
case "$STREAM_PATH" in (*[!A-Za-z0-9_/-]*|*//*|"") STREAM_PATH="live/cam" ;; esac

# 已在运行则先停掉旧进程（只停本项目启动的）
./stop.sh >/dev/null 2>&1

"$MTX" "$PWD/mediamtx.yml" >> logs/mediamtx.log 2>&1 &
MTX_PID=$!
echo $MTX_PID > logs/mediamtx.pid

if [ "$1" = "-d" ]; then
  nohup .venv/bin/python server.py >> logs/server.log 2>&1 &
  echo $! > logs/server.pid
  sleep 2
  IP="$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null)"
  echo "已后台启动。"
  echo "控制台: http://${IP}:8080/"
  echo "RTMP 推流: rtmp://${IP}:1935/${STREAM_PATH}"
  echo "停止: ./stop.sh"
  exit 0
fi

trap 'kill $MTX_PID 2>/dev/null; [ -n "$SRV_PID" ] && kill $SRV_PID 2>/dev/null; rm -f logs/*.pid' INT TERM EXIT
.venv/bin/python server.py 2>&1 | tee -a logs/server.log &
SRV_PID=$!
wait $SRV_PID
