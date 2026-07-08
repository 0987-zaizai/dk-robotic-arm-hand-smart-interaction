# 语音唤醒 → LLM 对话 & 动作组控制

> RDK X5 离线语音唤醒 → 豆包/DeepSeek 大模型 → TTS 语音播报 + 舵机动作组执行

## 目录结构

```
voice-wake-llm-action-match/
├── voice-wakeup-llm-tts/              # 链路③ 语音唤醒→LLM→TTS
│   ├── xiaomo_assistant.py            # "小莫小莫" 语音助手主程序
│   └── app.py                         # 离线语音识别可视化 (voice_app)
└── voice-wakeup-action-group-servo-control/  # 链路④ 语音唤醒→动作组→舵机
    ├── xiaomo_assistant.py            # 语音助手 (含动作组舵机控制)
    ├── hey_moss_integrated.py         # "Hey Moss" 31条指令版 (ASR硬件)
    └── hey_moss_vad.py                # "Hey Moss" VAD版 (纯软件唤醒)
```

---

## 链路③：语音唤醒 → 豆包 LLM → 火山 TTS

### 功能描述
"小莫小莫" 语音助手：Yahboom ASR 硬件唤醒 → INMP441 麦克风录音 → sherpa-onnx 离线 STT → 豆包 Turbo2.1 大模型对话 → 火山引擎 TTS（豆包音色）→ 扬声器播报。

### 硬件依赖
| 组件 | 说明 |
|------|------|
| RDK X5 开发板 | 运行 Ubuntu 22.04 |
| Yahboom ASR 模块 | 离线唤醒词识别硬件 |
| INMP441 麦克风 | I2S 数字麦克风 |
| 扬声器/音箱 | 3.5mm 或 USB 音频输出 |
| 舵机机械手 | 用于动作组执行（可选） |

### 软件流程
```
Yahboom ASR 唤醒 "小莫小莫"
    ↓
INMP441 录音 (5秒, 48kHz 立体声)
    ↓
ffmpeg 降采样 → 16kHz 单声道
    ↓
sherpa-onnx SenseVoice STT (离线)
    ↓
┌─────────────────┬─────────────────────┐
│  链路A: 豆包LLM  │  链路B: 动作组匹配    │
│  Ark Turbo2.1   │  关键词→手势映射      │
│       ↓         │       ↓              │
│  火山TTS 合成   │  串口舵机执行         │
│       ↓         │                      │
│  aplay 播报     │                      │
└─────────────────┴─────────────────────┘
    ↓
Web UI (端口 8080) SSE 实时状态
```

### 启动方式
```bash
# 在 RDK X5 板上运行
python3 xiaomo_assistant.py
```

程序启动后自动打开浏览器 `http://<板端IP>:8080`，显示实时状态：
- 🔵 等待唤醒 → 🟠 正在录音 → 🔵 正在思考 → 🟢 正在播报

### 环境变量
| 变量 | 默认值 | 说明 |
|------|--------|------|
| `ARK_API_KEY` | 已内置 | 豆包/火山 API 密钥 |
| `LLM_ENDPOINT` | Ark Turbo2.1 | 豆包模型端点 |
| `TTS_ENDPOINT` | 火山 TTS | TTS 服务端点 |
| `TTS_VOICE` | `zh_female_shuangkuaisisi_moon_bigtts` | TTS 音色 |
| `XIAOMO_RECORD_SECS` | `5` | 录音时长(秒) |
| `XIAOMO_INPUT_DEVICE` | `hw:1,0` | 录音设备 |
| `XIAOMO_PLAY_DEVICE` | `hw:0,0` | 播放设备 |

### STT 模型
- **模型**：sherpa-onnx SenseVoice INT8（中/英/日/韩/粤 五语）
- **路径**：`/opt/sherpa-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17/`

---

## `app.py` — 离线语音识别可视化应用

### 功能
独立运行的语音识别可视化 Web 应用（板端 `voice_app/app.py` 的副本）。

- **录音**：sounddevice 循环录音 (3秒窗口, 1.5秒滑动, 16kHz 单声道)
- **识别**：sherpa-onnx SenseVoice 离线 STT
- **Web 界面**：Flask + WebSocket，浏览器实时显示波形和识别文本
- **端口**：Web `5000`，WebSocket `8765`

### 启动
```bash
python3 app.py
# 浏览器访问 http://<板端IP>:5000
```

---

## 链路④：语音唤醒 → 动作组匹配 → 舵机控制

### 功能描述
语音指令匹配预定义的本地动作组（灯光/网页/系统/舵机），优先本地执行，未命中再走云端 LLM 兜底。

### 三个实现版本

| 文件 | 唤醒方式 | 指令数量 | TTS 引擎 | 特点 |
|------|----------|----------|----------|------|
| `xiaomo_assistant.py` | Yahboom ASR "小莫小莫" | 8 个手势关键词 | 火山 TTS | 精简版，专注手势+对话 |
| `hey_moss_integrated.py` | Yahboom ASR "hey moss" | 31 条指令 | Edge TTS | 功能最全，灯光/网页/系统控制 |
| `hey_moss_vad.py` | 软件 VAD 能量检测 | 45 条指令 | Edge TTS | 无需 ASR 硬件，纯软件方案 |

### 指令分类（hey_moss 系列）

| 类别 | 示例指令 | 动作 |
|------|----------|------|
| LED 灯光 | "红色灯光" / "关灯" / "闪烁" / "呼吸灯" / "彩虹灯" | RGB 灯效 |
| 桌面/网页 | "打开首页" / "关闭网页" / "打开终端" / "打开编辑器" | xdg-open / xdotool |
| 系统控制 | "重启系统" / "关机" | sudo reboot / poweroff |
| 手势控制 | "张开" / "握拳" | 串口舵机执行 |

### 启动方式
```bash
# ASR 硬件版 (需 Yahboom)
python3 hey_moss_integrated.py

# VAD 纯软件版 (无需额外硬件)
python3 hey_moss_vad.py

# 小莫语音助手版
python3 xiaomo_assistant.py
```

### 环境变量（hey_moss 系列）
| 变量 | 默认值 | 说明 |
|------|--------|------|
| `DEEPSEEK_API_KEY` | 需配置 | DeepSeek API 密钥 |
| `DEEPSEEK_MODEL` | `deepseek-chat` | LLM 模型 |
| `HEY_MOSS_TTS_VOICE` | `zh-CN-XiaoxiaoNeural` | Edge TTS 音色 |
| `HEY_MOSS_VAD_THRESHOLD` | `120` | VAD 能量阈值 |
| `HEY_MOSS_VAD_SCAN_SECS` | `0.4` | VAD 扫描窗口 |

### VAD 版唤醒词
支持多种中文口音变体：`hey moss` / `嘿莫斯` / `黑莫斯` / `海莫斯` / `嘿猫丝` 等。

---

## 共通依赖

```bash
# Python 包
pip install numpy sherpa-onnx requests edge-tts sounddevice flask websockets

# 系统工具
sudo apt install arecord aplay ffmpeg

# STT 模型 (约 228MB)
# 下载到 /opt/sherpa-models/
```

## 网络要求
- **链路③**：需联网访问豆包 API（`ark.cn-beijing.volces.com`）和火山 TTS
- **链路④**（LLM 兜底）：需联网访问 DeepSeek API（`api.deepseek.com`）
- **STT**：sherpa-onnx 完全离线，无需联网
