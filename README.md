# RDK Robotic Arm Smart Interaction

This repository collects several experimental modules for a multimodal interaction system built around `RDK X5`. The overall goal is to combine three kinds of capabilities:

- Vision perception: MediaPipe hand tracking on BPU and face detection preview
- Voice interaction: offline wake-up, offline speech recognition, LLM dialogue, and TTS playback
- Motion execution: servo hand control, robotic arm action groups, ROS 2 visualization, and remote control

At the current stage, the repository is best understood as a set of independently runnable modules rather than a single one-click integrated product. It is recommended to choose a target scenario first and then continue with the README inside the corresponding subdirectory.

## Repository Layout

```text
rdk-robotic-arm-hand-smart-interaction/
├── mediapipe-bpu-hand-follow/          # Vision: hand following and face preview
├── robotic-arm/
│   └── jixiebi/                        # ROS 2 arm package: URDF, RViz, remotes, action groups
└── voice-wake-llm-action-match/       # Wake word, LLM, TTS, and action control
```

## Module Overview

### 1. `mediapipe-bpu-hand-follow`

Purpose:

- Runs MediaPipe hand landmark detection accelerated by the `RDK X5` BPU
- Bridges hand landmark results into control signals for a servo-driven robotic hand
- Provides OpenCV-based face detection preview and video streaming examples

It contains two main pipelines:

- Pipeline 1: BPU hand detection -> bridge node -> servo / robotic hand following
- Pipeline 2: PC or board camera stream -> OpenCV face detection preview

Typical use cases:

- Gesture-driven robotic hand control
- Camera pipeline validation
- RDK X5 BPU inference integration testing

Detailed guide: `./mediapipe-bpu-hand-follow/readme.md`

### 2. `robotic-arm/jixiebi`

Purpose:

- Provides the robotic arm `URDF`, `STL` meshes, and `RViz` display setup
- Includes a hardware remote GUI and a simulation-only remote GUI
- Includes predefined action group scripts

Main components:

- Model display: `display.launch.py`
- Hardware-linked launch: `display_with_hw_remote.launch.py`
- Hardware remote: `arm_remote_gui.py`
- Simulation remote: `arm_sim_remote.py`
- Action group runner: `action_group.py`

Typical use cases:

- Robotic arm model visualization
- Real hardware debugging with RViz linkage
- Action group demos and testing

Detailed guide: `./robotic-arm/jixiebi/readme.md`

### 3. `voice-wake-llm-action-match`

Purpose:

- Implements offline wake word detection, offline STT, online LLM dialogue, and TTS playback
- Maps voice commands to local action groups, system actions, or servo control

It contains two main pipelines:

- Pipeline 3: wake word -> STT -> Doubao LLM -> Volcano TTS
- Pipeline 4: wake word -> command matching -> action group / servo control, with LLM fallback when needed

Typical capabilities:

- "Xiao Mo" voice assistant
- "hey moss" command control
- Offline speech recognition visualization web app

Detailed guide: `./voice-wake-llm-action-match/readme.md`

## System-Level View

The repository can be roughly understood as four functional paths:

1. Vision hand following: camera -> MediaPipe BPU -> landmark bridge -> servo hand
2. Vision preview detection: camera / streamed video -> OpenCV -> face detection and display
3. Voice dialogue: wake-up -> recording -> sherpa-onnx STT -> LLM -> TTS -> audio playback
4. Motion execution: voice command / local command -> action group or servo control -> mechanical motion

## Environment Notes

The submodules do not all target the exact same runtime environment, so check before deployment:

- `mediapipe-bpu-hand-follow`
  - Mainly targets `RDK X5`
  - Depends on `TROS Humble`
  - Uses camera, serial servos, and optionally voice hardware

- `voice-wake-llm-action-match`
  - Mainly targets `RDK X5`
  - Requires audio input and output devices
  - Some paths require network access to LLM and TTS services

- `robotic-arm/jixiebi`
  - Its README uses `Ubuntu 20.04 + ROS 2 Foxy` as the reference environment
  - It is more oriented to a PC-side or standard ROS 2 workstation setup

In other words, this repository contains multiple subsystems under one project direction, and they are not necessarily intended to run together in exactly the same software stack out of the box.

## Suggested Reading Order

If you are new to this repository, this sequence is the easiest starting point:

1. Start with the robotic arm package and confirm the model and action groups work on their own
2. Move to the vision module and verify camera, face detection, and hand detection pipelines
3. Finish with the voice module and connect wake-up, recognition, dialogue, and control

Recommended entry points:

- For arm model and action groups: `./robotic-arm/jixiebi/readme.md`
- For gesture-driven hand following: `./mediapipe-bpu-hand-follow/readme.md`
- For voice assistant and command control: `./voice-wake-llm-action-match/readme.md`

## Typical Workflows

### Robotic Arm Visualization and Control

- Launch the `jixiebi` package to load the model and open `RViz`
- Start the hardware remote GUI or simulation remote as needed
- Run predefined action groups for motion testing

### Gesture Control for the Robotic Hand

- Start BPU-based hand detection on `RDK X5`
- Convert ROS topic output through the bridge node
- Send gesture results to the servo control node

### Voice Wake-Up and Command Execution

- Wake the system through ASR hardware or software VAD
- Use offline STT to obtain text
- Match commands locally first and fall back to cloud LLM when needed
- Play the response through TTS and trigger action groups or servo motions

## Dependency Hints

There is no single root-level installer for all modules. Dependencies differ by submodule, and common requirements include:

- ROS 2 Foxy / TROS Humble
- OpenCV and NumPy
- `sherpa-onnx`
- `Flask` and `websockets`
- `sounddevice`
- `ffmpeg`, `arecord`, and `aplay`
- Python libraries for serial communication

Please follow the README inside each subdirectory for actual installation details.

## Hardware Hints

The project may involve the following hardware:

- `RDK X5` development board
- USB camera
- Robotic arm or servo-driven robotic hand
- Serial control board
- `INMP441` microphone
- `Yahboom ASR` wake-word module
- Speaker or USB audio device

## Documentation Entry Points

- Chinese overview: `README_cn.md`
- English overview: `README.md`
- Vision module: `./mediapipe-bpu-hand-follow/readme.md`
- Robotic arm module: `./robotic-arm/jixiebi/readme.md`
- Voice module: `./voice-wake-llm-action-match/readme.md`

## Notes

- The submodule READMEs are more detailed than this root overview
- For real deployment, always prioritize the instructions inside the target module directory
- If you plan to merge the modules into a single system later, it is worth adding a dedicated deployment guide, wiring diagram, and integration flow document
