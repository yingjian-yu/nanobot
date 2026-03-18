#!/bin/bash

# nanobot 钉钉机器人启动脚本

# 创建日志目录
mkdir -p ~/.nanobot/logs

# 停止已存在的进程
pkill -f "nanobot gateway" 2>/dev/null
sleep 1

# 后台启动网关
echo "启动 nanobot 网关..."
nohup nanobot gateway > ~/.nanobot/logs/gateway_$(date +%Y%m%d_%H%M%S).log 2>&1 &
GATEWAY_PID=$!

echo "网关已启动 (PID: $GATEWAY_PID)"
echo "日志文件: ~/.nanobot/logs/gateway_*.log"
echo ""
echo "查看实时日志: tail -f ~/.nanobot/logs/gateway_*.log"
echo "停止网关: pkill -f 'nanobot gateway'"
echo "查看状态: ps aux | grep nanobot"

# 等待启动并检查
sleep 2
if ps -p $GATEWAY_PID > /dev/null 2>&1; then
    echo "✅ 网关运行中"
else
    echo "❌ 网关启动失败，请查看日志"
fi