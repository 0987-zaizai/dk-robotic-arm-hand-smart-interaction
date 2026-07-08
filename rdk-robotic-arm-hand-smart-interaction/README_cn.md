# RDK 机械臂手部智能交互项目

本仓库汇总了一个面向 `RDK X5` 的多模态交互实验项目，围绕“看得见、听得懂、能执行”三条能力链路展开：

- 视觉感知：MediaPipe + BPU 手部关键点检测、人脸检测预览
- 语音交互：离线唤醒、离线语音识别、LLM 对话、TTS 播报
- 执行控制：机械手舵机控制、机械臂动作组、ROS 2 可视化与遥控

仓库当前更适合作为多个可独立运行的功能模块集合，而不是单一的一键式完整应用。建议先根据目标场景选择子模块，再进入对应目录阅读详细说明。

## 仓库结构

```text
rdk-robotic-arm-hand-smart-interaction/
├── mediapipe-bpu-hand-follow/          # 视觉感知：手部跟随 + 人脸检测预览
├── robotic-arm/
│   └── jixiebi/                        # 机械臂 ROS 2 包：URDF、RViz、遥控器、动作组
└── voice-wake-llm-action-match/       # 语音唤醒、LLM 对话、TTS、动作组控制
```

## 子模块概览

### 1. `mediapipe-bpu-hand-follow`

用途：

- 在 `RDK X5` 上使用 BPU 加速的 MediaPipe 手部关键点检测
- 将手部关键点结果桥接为控制信号，驱动舵机机械手实时跟随
- 提供基于 OpenCV 的人脸检测预览与推流示例

包含两条子链路：

- 链路 1：BPU 手部检测 -> 桥接节点 -> 舵机/机械手跟随
- 链路 2：PC 或板端摄像头画面 -> OpenCV 人脸检测预览

适用场景：

- 手势驱动机械手
- 摄像头图像处理验证
- RDK X5 BPU 推理链路联调

详细说明见：`./mediapipe-bpu-hand-follow/readme.md`

### 2. `robotic-arm/jixiebi`

用途：

- 提供机械臂的 `URDF`、`STL` 模型和 `RViz` 显示配置
- 提供实体机械臂遥控界面与纯仿真遥控界面
- 提供预定义动作组执行脚本

主要内容：

- 模型显示：`display.launch.py`
- 硬件联动：`display_with_hw_remote.launch.py`
- 硬件遥控器：`arm_remote_gui.py`
- 仿真遥控器：`arm_sim_remote.py`
- 动作组执行：`action_group.py`

适用场景：

- 机械臂模型可视化
- 实体机械臂联动调试
- 动作组演示与测试

详细说明见：`./robotic-arm/jixiebi/readme.md`

### 3. `voice-wake-llm-action-match`

用途：

- 实现离线语音唤醒、离线 STT、在线 LLM 对话与 TTS 播报
- 将语音指令匹配到本地动作组、系统控制或舵机控制

包含两条子链路：

- 链路 3：语音唤醒 -> STT -> 豆包 LLM -> 火山 TTS
- 链路 4：语音唤醒 -> 指令匹配 -> 动作组/舵机控制，未命中时可回退到 LLM

典型能力：

- “小莫小莫” 语音助手
- “hey moss” 指令控制
- 离线识别可视化 Web 页面

详细说明见：`./voice-wake-llm-action-match/readme.md`

## 技术路线总览

按功能可大致分为以下四条链路：

1. 视觉手部跟随：摄像头 -> MediaPipe BPU -> 关键点桥接 -> 舵机机械手
2. 视觉预览检测：摄像头/推流 -> OpenCV -> 人脸检测与画面显示
3. 语音对话：唤醒 -> 录音 -> sherpa-onnx STT -> LLM -> TTS -> 播报
4. 动作执行：语音指令/本地命令 -> 动作组或舵机控制 -> 机械执行

## 环境说明

不同子模块面向的运行环境并不完全一致，使用前请先确认：

- `mediapipe-bpu-hand-follow`
  - 主要面向 `RDK X5`
  - 依赖 `TROS Humble`
  - 摄像头、串口舵机、可选语音硬件

- `voice-wake-llm-action-match`
  - 主要面向 `RDK X5`
  - 需要音频输入输出设备
  - 部分链路依赖联网访问 LLM / TTS 服务

- `robotic-arm/jixiebi`
  - README 中给出的参考环境为 `Ubuntu 20.04 + ROS 2 Foxy`
  - 更偏向 PC 端或标准 ROS 2 工作站环境

这意味着仓库中的内容是“同一项目方向下的多个子系统”，不一定在完全相同的软件栈中直接混合运行。

## 快速开始建议

如果你第一次接触本仓库，建议按下面顺序阅读和验证：

1. 先看机械臂包，确认模型和动作组可以独立运行
2. 再看视觉模块，验证摄像头、人脸检测和手部检测链路
3. 最后看语音模块，逐步打通唤醒、识别、对话和控制

推荐入口：

- 想看机械臂模型与动作组：`./robotic-arm/jixiebi/readme.md`
- 想看手势跟随机械手：`./mediapipe-bpu-hand-follow/readme.md`
- 想看语音助手与指令控制：`./voice-wake-llm-action-match/readme.md`

## 典型使用方式

### 机械臂显示与联动

- 使用 `jixiebi` 包加载模型、打开 `RViz`
- 根据需要启动硬件遥控器或仿真遥控器
- 通过动作组脚本执行预设动作

### 手势控制机械手

- 在 `RDK X5` 上启动 BPU 手部检测
- 通过桥接节点转换话题数据
- 将手势结果发送到舵机控制节点

### 语音唤醒控制

- 通过 ASR 硬件或软件 VAD 完成唤醒
- 使用离线 STT 获取文本
- 本地规则优先匹配动作，必要时调用云端 LLM 兜底
- 用 TTS 回播结果，并触发动作组或舵机控制

## 依赖提示

本仓库没有统一的根级依赖安装脚本，不同模块依赖差异较大，常见依赖包括：

- ROS 2 Foxy / TROS Humble
- OpenCV、NumPy
- `sherpa-onnx`
- `Flask`、`websockets`
- `sounddevice`
- `ffmpeg`、`arecord`、`aplay`
- 串口通信相关 Python 库

请以各子目录 README 的说明为准。

## 硬件提示

项目中可能涉及以下硬件：

- `RDK X5` 开发板
- USB 摄像头
- 机械臂 / 舵机机械手
- 串口控制板
- `INMP441` 麦克风
- `Yahboom ASR` 语音唤醒模块
- 扬声器或 USB 音频设备

## 文档入口

- 中文总览：`README_cn.md`
- English overview: `README.md`
- 视觉模块：`./mediapipe-bpu-hand-follow/readme.md`
- 机械臂模块：`./robotic-arm/jixiebi/readme.md`
- 语音模块：`./voice-wake-llm-action-match/readme.md`

## 说明

- 当前各子模块的 README 详细程度高于本总览文档
- 若需要完整部署，请优先参考对应子模块目录中的说明
- 若后续准备把多个模块整合为统一系统，建议再补充一份系统级部署文档、硬件接线图和模块联调流程图
