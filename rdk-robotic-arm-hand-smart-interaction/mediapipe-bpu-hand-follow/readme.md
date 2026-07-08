# MediaPipe BPU 手部随动控制

> RDK X5 视觉感知 → 机械手/舵机实时随动 + 人脸检测 cv2 预览

## 目录结构

```
mediapipe-bpu-hand-follow/
├── mediapipe-bpu-servo-control/    # 链路① BPU手部检测→舵机随动
│   ├── start_bpu_hand_control.sh   # 一键启动脚本
│   └── xiaomo_assistant.py         # 手势舵机执行层
└── mediapipe-bpu-cv2-preview/      # 链路② 人脸检测 cv2 预览
    ├── face_detect.py              # Haar Cascade 实时人脸检测
    ├── face_detect_dnn.py          # DNN (SSD Caffe) 高精度人脸检测
    ├── stream_send.py              # PC端推流发送
    └── stream_receive.py           # 板端接收推流+人脸检测
```

---

## 链路①：BPU 手部检测 → 舵机随动控制

### 功能描述
摄像头 → RDK X5 BPU 加速 MediaPipe 手部关键点检测 → 桥接节点 → 舵机/机械手实时跟随人手运动。

### 硬件依赖
| 组件 | 说明 |
|------|------|
| RDK X5 开发板 | 运行 TROS Humble（`/opt/tros/humble/`） |
| USB 摄像头 | MJPEG 格式，默认 `/dev/video0` |
| 舵机机械手 | 通过串口连接，驱动库位于 `/userdata/dexhand/` |
| INMP441 麦克风 | 用于语音唤醒（可选） |
| Yahboom ASR 模块 | 语音唤醒硬件（可选） |

### 软件栈
```
USB摄像头 (MJPEG)
    ↓
TROS hand_landmarks_mediapipe (BPU 加速，hobot_dnn)
    ↓ /hobot_hand_landmarks
bpu_hand_bridge.py (桥接节点)
    ↓ /mediapipe/points
hand_control_ros2.py (舵机控制节点)
    ↓ 串口
舵机机械手
```

### 启动方式
```bash
# 在 RDK X5 板上运行
cd /path/to/project
chmod +x start_bpu_hand_control.sh
./start_bpu_hand_control.sh
```

脚本自动完成三步：
1. 启动 BPU 手部检测 pipeline（`hand_landmarks_mediapipe` launch，640×480，MJPEG）
2. 启动桥接节点（ROS2 topic 转换）
3. 启动舵机控制节点

按 `Ctrl+C` 停止所有节点。

### 语音手势控制（xiaomo_assistant.py）
通过语音指令控制手势动作：
| 关键词 | 手势 |
|--------|------|
| 张开 / 打开 / 松手 / 放手 | `open`（五指张开） |
| 握拳 / 拳头 / 抓紧 / 捏紧 | `fist`（握拳） |

语音流程：唤醒词 → 录音 → STT → 关键词匹配 → 串口舵机执行

### 环境变量
| 变量 | 默认值 | 说明 |
|------|--------|------|
| `ROS_DOMAIN_ID` | `30` | ROS2 域 ID |
| `XIAOMO_HOST` | `0.0.0.0` | Web UI 监听地址 |
| `XIAOMO_PORT` | `8080` | Web UI 端口 |
| `XIAOMO_INPUT_DEVICE` | `hw:1,0` | 录音设备 |
| `ARK_API_KEY` | 已内置 | 豆包 API 密钥 |

### 注意事项
- `bpu_hand_bridge.py` 和 `hand_control_ros2.py` 需放在脚本同目录下
- 舵机串口路径由 `gesture_hand_control.py` 的 `resolve_serial_port("auto")` 自动探测
- 摄像头须支持 MJPEG 格式，否则需修改 launch 参数

---

## 链路②：人脸检测 cv2 画面预览

### 功能描述
在 PC 或 RDK 板上运行实时人脸检测，使用 OpenCV 显示画面。

### 文件说明

#### 1. `face_detect.py` — Haar Cascade 实时检测
- **方法**：OpenCV Haar Cascade（`haarcascade_frontalface_default.xml`）
- **特点**：无需下载额外模型，开箱即用
- **用法**：`python face_detect.py [--camera 0] [--scale 1.3]`

#### 2. `face_detect_dnn.py` — DNN 高精度检测
- **方法**：OpenCV DNN + Caffe SSD（`res10_300x300_ssd_iter_140000.caffemodel`）
- **特点**：精度更高，支持侧脸，但需下载模型文件
- **用法**：先下载模型，再 `python face_detect_dnn.py`

#### 3. `stream_send.py` — PC 端推流发送
- 将 PC 摄像头画面通过 TCP 推流到 RDK 板
- 用法：`python stream_send.py --host <板端IP> --port 9999`

#### 4. `stream_receive.py` — 板端接收推流+检测
- 在 RDK 板上接收 PC 推流画面并做人脸检测
- 用法：`python stream_receive.py --port 9999`

### 通用快捷键
| 按键 | 功能 |
|------|------|
| `q` / `ESC` | 退出程序 |
| `s` | 保存当前帧截图 |

### 依赖
```bash
pip install opencv-python numpy
```
