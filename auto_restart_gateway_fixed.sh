#!/bin/bash

# nanobot gateway 自动重启守护脚本（修复版）
# 每 5 分钟检查一次 gateway 状态，如果不工作就重启

LOG_FILE="/tmp/nanobot_gateway_auto.log"
PID_FILE="/tmp/nanobot_gateway.pid"

check_gateway() {
    # 检查进程是否存在
    if ! pgrep -f "nanobot.*gateway" > /dev/null; then
        echo "⚠️  Gateway 进程不存在"
        return 1
    fi
    
    # 检查日志文件是否存在
    if [ ! -f "$LOG_FILE" ]; then
        echo "⚠️  日志文件不存在"
        return 1
    fi
    
    # 检查最后一条消息的时间
    # 如果最后一条消息是错误或连接断开，认为有问题
    local last_message=$(tail -1 "$LOG_FILE" | grep -E "ERROR|FAILED|Exception|Traceback")
    if [ -n "$last_message" ]; then
        echo "⚠️  检测到错误消息"
        return 1
    fi
    
    # 检查日志文件的最后活动时间
    # 如果日志超过 30 分钟没有新消息，认为可能有问题
    local last_activity=$(stat -f "%m" "$LOG_FILE" 2>/dev/null || echo "0")
    local current_time=$(date +%s)
    local diff=$((current_time - last_activity))
    
    if [ $diff -gt 1800 ]; then
        echo "⚠️  警告: Gateway 可能无响应（最后活动: $((diff/60)) 分钟前）"
        return 1
    fi
    
    return 0
}

restart_gateway() {
    echo "=== $(date) ===" >> $LOG_FILE
    echo "重启 gateway..." >> $LOG_FILE
    
    # 停止旧的进程
    pkill -f "nanobot.*gateway" >> $LOG_FILE 2>&1
    sleep 2
    
    # 启动新的 gateway
    nohup nanobot gateway >> $LOG_FILE 2>&1 &
    GATEWAY_PID=$!
    
    echo $GATEWAY_PID > $PID_FILE
    echo "Gateway PID: $GATEWAY_PID" >> $LOG_FILE
    
    # 等待启动
    sleep 3
    
    # 检查是否成功启动
    if ps -p $GATEWAY_PID > /dev/null 2>&1; then
        echo "✓ Gateway 启动成功" >> $LOG_FILE
        echo "✓ Gateway 已重启 (PID: $GATEWAY_PID)"
    else
        echo "✗ Gateway 启动失败" >> $LOG_FILE
        echo "✗ Gateway 启动失败"
    fi
}

# 主循环
echo "=== 守护进程启动 ===" >> $LOG_FILE
echo "检查间隔: 5 分钟" >> $LOG_FILE
echo "无响应阈值: 30 分钟" >> $LOG_FILE

while true; do
    if ! check_gateway; then
        restart_gateway
    fi
    
    # 每 5 分钟检查一次
    sleep 300
done
