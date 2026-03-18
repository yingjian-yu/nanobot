#!/bin/bash

# nanobot gateway 自动重启脚本

LOG_FILE="/tmp/nanobot_gateway_auto.log"

echo "=== $(date) ===" >> $LOG_FILE
echo "启动 nanobot gateway..." >> $LOG_FILE

# 停止旧的进程
pkill -f "nanobot.*gateway" >> $LOG_FILE 2>&1
sleep 2

# 启动新的 gateway
nanobot gateway >> $LOG_FILE 2>&1 &
GATEWAY_PID=$!

echo "Gateway PID: $GATEWAY_PID" >> $LOG_FILE
echo "日志文件: $LOG_FILE" >> $LOG_FILE

# 等待启动
sleep 3

# 检查是否成功启动
if ps -p $GATEWAY_PID > /dev/null; then
    echo "✓ Gateway 启动成功 (PID: $GATEWAY_PID)"
    echo "实时查看日志: tail -f $LOG_FILE"
else
    echo "✗ Gateway 启动失败"
    exit 1
fi
