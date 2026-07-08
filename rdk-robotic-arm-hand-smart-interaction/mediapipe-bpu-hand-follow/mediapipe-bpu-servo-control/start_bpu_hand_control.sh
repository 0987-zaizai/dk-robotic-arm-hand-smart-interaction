#!/bin/bash
# ============================================
# BPU 加速手部随动控制 - 一键启动脚本
# 摄像头 → BPU 手部检测 → 桥接 → 舵机控制
# ============================================
# 用法: 双击运行 或 ./start_bpu_hand_control.sh
# 停止: Ctrl+C
# ============================================

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

source /opt/tros/humble/setup.bash
export ROS_DOMAIN_ID=30

echo "============================================"
echo "  BPU 加速手部随动控制 - 启动中..."
echo "============================================"

# 1. 启动 BPU 手部检测 pipeline（USB 摄像头 + 手掌检测 + 手部关键点）
echo "[1/3] 启动 BPU 手部检测..."
CAM_TYPE=usb ros2 launch hand_landmarks_mediapipe hand_landmarks.launch.py \
    hand_lmk_width:=640 hand_lmk_height:=480 \
    palm_min_score:=0.6 \
    usb_video_device:=/dev/video0 \
    usb_pixel_format:=mjpeg \
    2>&1 &
HAND_LMK_PID=$!
sleep 5

# 2. 启动桥接节点（/hobot_hand_landmarks → /mediapipe/points）
echo "[2/3] 启动桥接节点..."
source install/setup.bash 2>/dev/null || true
python3 bpu_hand_bridge.py &
BRIDGE_PID=$!
sleep 2

# 3. 启动舵机控制节点
echo "[3/3] 启动舵机控制..."
python3 hand_control_ros2.py &
CONTROL_PID=$!

echo ""
echo "============================================"
echo "  ✅ 随动控制已启动！"
echo "  📷 摄像头     PID: $HAND_LMK_PID"
echo "  🔗 桥接节点   PID: $BRIDGE_PID"
echo "  🖐️ 舵机控制   PID: $CONTROL_PID"
echo ""
echo "  把手放到摄像头前，机械手就会跟随运动"
echo "  按 Ctrl+C 停止所有节点"
echo "============================================"

trap "echo ''; echo '正在停止所有节点...'; kill $HAND_LMK_PID $BRIDGE_PID $CONTROL_PID 2>/dev/null; echo '已停止'; exit 0" SIGINT SIGTERM
wait
