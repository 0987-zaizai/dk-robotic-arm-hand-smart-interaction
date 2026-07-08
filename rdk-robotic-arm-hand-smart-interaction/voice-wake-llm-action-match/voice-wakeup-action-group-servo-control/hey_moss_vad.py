#!/usr/bin/env python3
"""
Hey Moss 语音助手（整合版）—— 31 条指令优先 + LLM 兜底
VAD 版：能量检测 → STT → 唤醒词匹配（无需 Yahboom ASR 硬件）

流程:
1. 麦克风循环监听，能量触发 → 短录音 → sherpa-onnx STT
2. 检测唤醒词 "hey moss" → beep 进入交互
3. INMP441 录音 → sherpa-onnx STT
4. 匹配 31 条本地指令 → 命中直接执行 + TTS 播报
5. 未命中 → DeepSeek LLM → TTS 播报
6. Web UI (端口 8080) 实时显示全流程状态
"""
import asyncio
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
import wave
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Event, Lock, Thread
from typing import Optional

import edge_tts
import numpy as np
import requests
import sherpa_onnx

# ═══════════════════════════════════════════
#  环境变量 / 常量
# ═══════════════════════════════════════════
HOST = os.getenv("HEY_MOSS_HOST", "0.0.0.0")
PORT = int(os.getenv("HEY_MOSS_PORT", "8080"))
RECORD_SECS = int(os.getenv("HEY_MOSS_RECORD_SECS", "5"))
INPUT_DEVICE = os.getenv("HEY_MOSS_INPUT_DEVICE", "hw:1,0")
INPUT_RATE = int(os.getenv("HEY_MOSS_INPUT_RATE", "48000"))
PLAY_DEVICE = os.getenv("HEY_MOSS_PLAY_DEVICE", "hw:0,0")
MIC_CHANNEL = os.getenv("HEY_MOSS_CHANNEL", "left").lower()
TTS_VOICE = os.getenv("HEY_MOSS_TTS_VOICE", "zh-CN-XiaoxiaoNeural")
LLM_URL = os.getenv("DEEPSEEK_API_URL", "https://api.deepseek.com/v1/chat/completions")
LLM_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
LLM_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
LLM_TIMEOUT = int(os.getenv("HEY_MOSS_LLM_TIMEOUT", "20"))

# VAD 参数
VAD_SAMPLE_RATE = int(os.getenv("HEY_MOSS_VAD_RATE", "16000"))
VAD_ENERGY_THRESHOLD = int(os.getenv("HEY_MOSS_VAD_THRESHOLD", "120"))
VAD_SCAN_SECS = float(os.getenv("HEY_MOSS_VAD_SCAN_SECS", "0.4"))
VAD_MIN_SILENCE = int(os.getenv("HEY_MOSS_VAD_SILENCE_FRAMES", "12"))
# 唤醒词列表（小写匹配）
WAKE_PHRASES = [
    "hey moss", "嘿莫斯", "hey 莫斯", "黑莫斯", "海莫斯",
    "嘿猫丝", "嘿moss", "hay moss", "hei moss",
]

MODEL = "/opt/sherpa-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17/model.int8.onnx"
TOKENS = "/opt/sherpa-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17/tokens.txt"
SYSTEM_PROMPT = (
    "你是 Moss，一个运行在 RDK X5 上的中文语音助手。"
    "回答要简洁、自然、适合语音播报，尽量控制在80字内。"
)

UI_OPENED_FLAG = "/tmp/asr_ui_opened.flag"

# ═══════════════════════════════════════════
#  全局状态
# ═══════════════════════════════════════════
shutdown_event = Event()
history_lock = Lock()
conversation = []
ui_state = {
    "state": "waiting",
    "hint": '说 "hey moss" 唤醒',
    "heard": "",
    "reply": "",
    "ts": int(time.time() * 1000),
}


def _beep_audio():
    """用 aplay 播放短促 beep 音（替代硬件蜂鸣器）"""
    try:
        subprocess.run(
            ["aplay", "-D", PLAY_DEVICE, "-f", "S16_LE", "-r", "8000", "-c", "1",
             "-d", "0.08", "/dev/zero"],
            capture_output=True, timeout=2,
        )
    except Exception:
        pass


# ═══════════════════════════════════════════
#  Web UI（SSE 推送）
# ═══════════════════════════════════════════
PAGE_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Hey Moss 语音助手</title>
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{background:#0f1220;color:#e6e9f2;font-family:'Segoe UI','PingFang SC',sans-serif;min-height:100vh;display:flex;align-items:center;justify-content:center}
.wrap{width:min(920px,92vw);padding:28px}
.title{font-size:28px;font-weight:700;margin-bottom:10px}
.sub{color:#9aa4bf;margin-bottom:20px}
.card{background:#171b2d;border:1px solid #2a3152;border-radius:18px;padding:22px;box-shadow:0 12px 40px rgba(0,0,0,.25)}
.row{display:flex;gap:16px;align-items:center;margin-bottom:16px}
.dot{width:12px;height:12px;border-radius:50%}
.dot.waiting{background:#76809b}
.dot.listening{background:#ff9f43;box-shadow:0 0 12px #ff9f43}
.dot.thinking{background:#54a0ff;box-shadow:0 0 12px #54a0ff}
.dot.speaking{background:#1dd1a1;box-shadow:0 0 12px #1dd1a1}
.dot.command{background:#f368e0;box-shadow:0 0 12px #f368e0}
.dot.error{background:#ee5253;box-shadow:0 0 12px #ee5253}
.label{font-size:15px;color:#aab3cc}
.box{background:#111527;border:1px solid #252d49;border-radius:14px;padding:16px;margin-top:12px}
.cap{font-size:13px;color:#8a94b2;margin-bottom:8px}
.txt{font-size:22px;line-height:1.5;word-break:break-word}
.reply{color:#7bed9f}
.heard{color:#feca57}
.hint{color:#c8d0e4}
.foot{margin-top:16px;color:#7f88a5;font-size:12px}
</style>
</head>
<body>
<div class="wrap">
<div class="title">Hey Moss 语音助手（VAD 版）</div>
<div class="sub">能量检测唤醒 + 31条语音指令 + 云端 LLM 兜底</div>
<div class="card">
  <div class="row">
    <div class="dot waiting" id="dot"></div>
    <div class="label" id="status">等待唤醒</div>
  </div>
  <div class="box">
    <div class="cap">提示</div>
    <div class="txt hint" id="hint">说 "hey moss" 唤醒</div>
  </div>
  <div class="box">
    <div class="cap">识别到的话</div>
    <div class="txt heard" id="heard">-</div>
  </div>
  <div class="box">
    <div class="cap">Moss 回复</div>
    <div class="txt reply" id="reply">-</div>
  </div>
  <div class="foot" id="ts"></div>
</div>
</div>
<script>
const statusMap={waiting:"等待唤醒",listening:"正在录音",thinking:"正在思考",speaking:"正在播报",command:"执行指令",error:"处理失败"};
const es=new EventSource("/events");
es.onmessage=(e)=>{
  const d=JSON.parse(e.data);
  document.getElementById("dot").className="dot "+d.state;
  document.getElementById("status").textContent=statusMap[d.state]||d.state;
  document.getElementById("hint").textContent=d.hint||"-";
  document.getElementById("heard").textContent=d.heard||"-";
  document.getElementById("reply").textContent=d.reply||"-";
  document.getElementById("ts").textContent=new Date(d.ts).toLocaleString();
};
</script>
</body>
</html>
"""


def log(msg):
    print(msg, flush=True)


def update_ui(state=None, hint=None, heard=None, reply=None):
    with history_lock:
        if state is not None:
            ui_state["state"] = state
        if hint is not None:
            ui_state["hint"] = hint
        if heard is not None:
            ui_state["heard"] = heard
        if reply is not None:
            ui_state["reply"] = reply
        ui_state["ts"] = int(time.time() * 1000)


class SSEHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(PAGE_HTML.encode("utf-8"))
            return
        if self.path == "/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            last = None
            while not shutdown_event.is_set():
                with history_lock:
                    cur = dict(ui_state)
                if cur != last:
                    payload = json.dumps(cur, ensure_ascii=False)
                    try:
                        self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    last = cur
                time.sleep(0.15)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        if self.path == "/push_result":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                data = {}
            state = data.get("state", "")
            text = data.get("text", "")
            if state == "L":
                update_ui(state="listening", hint="唤醒成功！请说出指令...", heard="", reply="")
            elif state == "D":
                update_ui(state="command", hint=f"识别到指令: {text}", heard=text, reply="")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, fmt, *args):
        pass


# ═══════════════════════════════════════════
#  音频 — 录音 / STT
# ═══════════════════════════════════════════
def require_file(path, desc):
    if not os.path.isfile(path):
        raise FileNotFoundError(f"{desc} 不存在: {path}")


def require_command(name):
    for directory in os.get_exec_path():
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return
    raise FileNotFoundError(f"系统命令不存在: {name}")


def startup_checks():
    require_file(MODEL, "STT 模型")
    require_file(TOKENS, "STT tokens")
    for cmd in ("arecord", "aplay", "ffmpeg"):
        require_command(cmd)


def pan_filter():
    if MIC_CHANNEL == "right":
        return "pan=mono|c0=FR"
    if MIC_CHANNEL == "mix":
        return "pan=mono|c0=0.5*FL+0.5*FR"
    return "pan=mono|c0=FL"


def record_audio(seconds: float, sample_rate: int = 16000) -> str:
    """录制指定时长音频 → 返回单声道 16kHz WAV 路径"""
    base = os.path.join(tempfile.gettempdir(), f"hey_moss_{int(time.time()*1000)}")
    stereo = base + ".stereo.wav"
    mono = base + ".mono.wav"
    subprocess.run(
        ["arecord", "-D", INPUT_DEVICE, "-f", "S16_LE", "-r", str(INPUT_RATE),
         "-c", "2", "-d", str(seconds), stereo],
        check=True, capture_output=True, timeout=int(seconds) + 8,
    )
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
         "-i", stereo, "-af", pan_filter(), "-ac", "1", "-ar", str(sample_rate), mono],
        check=True, capture_output=True, timeout=30,
    )
    try:
        os.unlink(stereo)
    except FileNotFoundError:
        pass
    return mono


def record_mono_raw(seconds: float, sample_rate: int = 16000) -> bytes:
    """录制指定时长 → 返回原始 PCM 字节 (16-bit signed LE mono)"""
    proc = subprocess.run(
        ["arecord", "-D", INPUT_DEVICE, "-f", "S16_LE", "-r", str(sample_rate),
         "-c", "1", "-d", str(seconds), "-t", "raw"],
        capture_output=True, timeout=int(seconds) + 5, check=True,
    )
    return proc.stdout


def transcribe(wav_path: str) -> str:
    recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=MODEL, tokens=TOKENS, use_itn=True, debug=False,
    )
    with wave.open(wav_path, "rb") as f:
        frames = f.readframes(f.getnframes())
    samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    stream = recognizer.create_stream()
    stream.accept_waveform(16000, samples)
    recognizer.decode_stream(stream)
    return stream.result.text.strip()


def transcribe_raw(raw_data: bytes, sample_rate: int = 16000) -> str:
    """从原始 PCM 字节直接做 STT（省去写 WAV 文件的步骤）"""
    recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=MODEL, tokens=TOKENS, use_itn=True, debug=False,
    )
    samples = np.frombuffer(raw_data, dtype=np.int16).astype(np.float32) / 32768.0
    stream = recognizer.create_stream()
    stream.accept_waveform(sample_rate, samples)
    recognizer.decode_stream(stream)
    return stream.result.text.strip()


def rms_energy(raw_data: bytes) -> float:
    """计算 16-bit PCM 的 RMS 能量"""
    samples = np.frombuffer(raw_data, dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(samples ** 2)))


# ═══════════════════════════════════════════
#  LLM / TTS
# ═══════════════════════════════════════════
def ask_llm(user_text):
    if not LLM_API_KEY:
        return "还没有配置 DeepSeek API Key，请先在环境变量里设置。"

    with history_lock:
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        messages.extend(conversation[-8:])
        messages.append({"role": "user", "content": user_text})

    resp = requests.post(
        LLM_URL,
        headers={"Authorization": f"Bearer {LLM_API_KEY}", "Content-Type": "application/json"},
        json={"model": LLM_MODEL, "messages": messages, "temperature": 0.7, "max_tokens": 256, "stream": False},
        timeout=LLM_TIMEOUT,
    )
    resp.raise_for_status()
    data = resp.json()
    reply = data["choices"][0]["message"]["content"].strip()

    with history_lock:
        conversation.append({"role": "user", "content": user_text})
        conversation.append({"role": "assistant", "content": reply})
        del conversation[:-12]
    return reply


async def tts_to_mp3(text, mp3_path):
    communicate = edge_tts.Communicate(text=text, voice=TTS_VOICE)
    await communicate.save(mp3_path)


def speak_text(text):
    if not text.strip():
        return
    with tempfile.NamedTemporaryFile(prefix="hey_moss_tts_", suffix=".mp3", delete=False) as f:
        mp3 = f.name
    wav = mp3[:-4] + ".wav"
    try:
        asyncio.run(tts_to_mp3(text, mp3))
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
             "-i", mp3, "-ar", "24000", "-ac", "1", wav],
            check=True, capture_output=True, timeout=30,
        )
        subprocess.run(
            ["aplay", "-D", PLAY_DEVICE, wav],
            check=True, capture_output=True, timeout=60,
        )
    finally:
        for path in (mp3, wav):
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass


# ═══════════════════════════════════════════
#  45 条语音指令 — 关键词 → 动作映射
# ═══════════════════════════════════════════

def _open_visual_ui():
    if os.path.exists(UI_OPENED_FLAG):
        return
    try:
        subprocess.Popen(["xdg-open", f"http://{HOST}:{PORT}"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with open(UI_OPENED_FLAG, "w") as f:
            f.write(f"opened at {time.time()}\n")
    except Exception as e:
        log(f"[UI] open failed: {e}")


# ── 1. LED 灯光指令（桩：无 Yahboom 硬件，仅 TTS 反馈）──
def _cmd_red():
    _beep_audio()
    return "已设为红色灯光"


def _cmd_green_light():
    _beep_audio()
    return "已设为绿色灯光"


def _cmd_blue_light():
    _beep_audio()
    return "已设为蓝色灯光"


def _cmd_white():
    _beep_audio()
    return "已设为白色灯光"


def _cmd_light_off():
    _beep_audio()
    return "已关闭灯光"


def _cmd_blink():
    _beep_audio()
    return "灯光闪烁完毕"


def _cmd_breath():
    _beep_audio()
    return "呼吸灯演示完毕"


def _cmd_rainbow():
    _beep_audio()
    return "彩虹灯演示完毕"


# ── 2. 桌面/网页指令 ──
def _cmd_open_home():
    subprocess.Popen(["xdg-open", "https://developer.d-robotics.cc"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _beep_audio()
    return "已打开地瓜开发者社区"


def _cmd_close_web():
    subprocess.run(["xdotool", "key", "ctrl+w"], capture_output=True, timeout=3)
    _beep_audio()
    return "已关闭当前网页"


def _cmd_open_terminal():
    subprocess.Popen(["lxterminal"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _beep_audio()
    return "已打开终端"


def _cmd_open_editor():
    subprocess.Popen(["mousepad"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _beep_audio()
    return "已打开代码编辑器"


def _cmd_exit_program():
    subprocess.run(["xdotool", "key", "alt+F4"], capture_output=True, timeout=3)
    _beep_audio()
    return "已关闭当前窗口"


# ── 3. 系统指令 ──
def _cmd_reboot():
    _beep_audio()
    subprocess.run(["sudo", "reboot"], timeout=5)
    return "系统正在重启"


def _cmd_shutdown():
    _beep_audio()
    subprocess.run(["sudo", "poweroff"], timeout=5)
    return "系统正在关机"


# ── 4. 运动指令 — 预留桩 ──
def _cmd_stub(name):
    _beep_audio()
    return f"{name}指令已收到，硬件控制模块尚未连接"


# ── 5. 信息查询 ──
def _cmd_introduce():
    _beep_audio()
    return "你好，我是 Moss，运行在 RDK X5 上的离线语音助手。我能控制灯光、打开网页、查询系统状态。说 hey moss 唤醒我。"


def _cmd_what_time():
    now = datetime.now().strftime("%H点%M分")
    _beep_audio()
    return f"现在是{now}"


def _cmd_what_date():
    today = datetime.now().strftime("%Y年%m月%d日")
    _beep_audio()
    return f"今天是{today}"


def _cmd_system_status():
    try:
        r = subprocess.run(["uptime", "-p"], capture_output=True, text=True, timeout=5)
        uptime_str = r.stdout.strip()
    except Exception:
        uptime_str = "获取失败"
    _beep_audio()
    return f"系统运行时间: {uptime_str}"


def _cmd_network_status():
    try:
        r = subprocess.run(["ip", "-4", "addr", "show"], capture_output=True, text=True, timeout=5)
        lines = [l.strip() for l in r.stdout.split("\n") if "inet " in l and "127.0.0.1" not in l]
        ips = "; ".join(lines) if lines else "未获取到IP"
    except Exception:
        ips = "获取失败"
    _beep_audio()
    return f"网络状态: {ips}"


CMD_TABLE = [
    # 灯光
    ("红色灯光", _cmd_red), ("红色", _cmd_red),
    ("绿色灯光", _cmd_green_light), ("绿色", _cmd_green_light),
    ("蓝色灯光", _cmd_blue_light), ("蓝色", _cmd_blue_light),
    ("白色灯光", _cmd_white), ("白色", _cmd_white),
    ("关闭灯光", _cmd_light_off), ("关灯", _cmd_light_off),
    ("灯光闪烁", _cmd_blink), ("闪烁", _cmd_blink),
    ("呼吸灯", _cmd_breath),
    ("彩虹灯", _cmd_rainbow), ("彩虹", _cmd_rainbow),
    # 桌面/网页
    ("打开主页", _cmd_open_home), ("主页", _cmd_open_home),
    ("关闭网页", _cmd_close_web),
    ("打开终端", _cmd_open_terminal), ("终端", _cmd_open_terminal),
    ("打开编辑器", _cmd_open_editor), ("代码编辑器", _cmd_open_editor),
    ("退出程序", _cmd_exit_program),
    # 系统
    ("系统重启", _cmd_reboot), ("重启", _cmd_reboot),
    ("系统关机", _cmd_shutdown), ("关机", _cmd_shutdown),
    # 信息查询
    ("自我介绍", _cmd_introduce),
    ("现在几点", _cmd_what_time), ("几点", _cmd_what_time),
    ("今天几号", _cmd_what_date), ("几号", _cmd_what_date),
    ("系统状态", _cmd_system_status),
    ("网络状态", _cmd_network_status),
    # 运动 (桩)
    ("前进", lambda: _cmd_stub("前进")),
    ("后退", lambda: _cmd_stub("后退")),
    ("左转", lambda: _cmd_stub("左转")),
    ("右转", lambda: _cmd_stub("右转")),
    ("停止", lambda: _cmd_stub("停止")),
    ("点头", lambda: _cmd_stub("点头")),
    ("摇头", lambda: _cmd_stub("摇头")),
    # 内容类
    ("讲个笑话", lambda: "暂时没有内置笑话，你可以问我任何问题"),
    ("背首古诗", lambda: "床前明月光，疑似地上霜。举头望明月，低头思故乡。"),
    ("播放音乐", lambda: "音乐播放功能需要连接蓝牙音箱，请手动操作"),
    ("停止播放", lambda: "已停止"),
]


def match_command(text: str):
    text = text.strip()
    for keyword, handler in CMD_TABLE:
        if keyword in text:
            try:
                reply = handler()
                return (keyword, reply)
            except Exception as e:
                log(f"[CMD] {keyword} 执行失败: {e}")
                return (keyword, f"执行 {keyword} 失败: {e}")
    return None


# ═══════════════════════════════════════════
#  主流程 — 一次完整的唤醒→执行→播报
# ═══════════════════════════════════════════
def process_once():
    update_ui(state="listening", hint=f"正在录音 {RECORD_SECS} 秒...", heard="", reply="")
    wav = None
    try:
        wav = record_audio(RECORD_SECS)
        heard = transcribe(wav)
        if not heard:
            update_ui(state="waiting", hint='没听清楚，再说一次 "hey moss"', heard="", reply="")
            return
        log(f"[STT] {heard}")

        match = match_command(heard)
        if match:
            cmd_name, reply = match
            log(f"[CMD] 命中 '{cmd_name}' → {reply}")
            update_ui(state="command", hint=f"执行指令: {cmd_name}", heard=heard, reply=reply)
            speak_text(reply)
            update_ui(state="waiting", hint='说 "hey moss" 唤醒', heard=heard, reply=reply)
            return

        update_ui(state="thinking", hint="正在思考...", heard=heard, reply="")
        reply = ask_llm(heard)
        log(f"[LLM] {reply}")
        update_ui(state="speaking", hint="正在播报...", heard=heard, reply=reply)
        speak_text(reply)
        update_ui(state="waiting", hint='说 "hey moss" 唤醒', heard=heard, reply=reply)

    except Exception as exc:
        log(f"[ERROR] {exc}")
        update_ui(state="error", hint=str(exc), reply="处理失败")
        time.sleep(2)
        update_ui(state="waiting", hint='说 "hey moss" 唤醒')
    finally:
        if wav:
            try:
                os.unlink(wav)
            except FileNotFoundError:
                pass


# ═══════════════════════════════════════════
#  VAD 唤醒监听循环
# ═══════════════════════════════════════════
def wake_loop():
    """
    纯软件 VAD 唤醒：
    1. arecord 持续采集 mono 16kHz PCM
    2. 每 0.4s 计算 RMS 能量
    3. 能量超过阈值 → 累积语音 → 沉默 N 帧后结束 → STT
    4. 识别到唤醒词 → 调用 process_once()
    """
    update_ui(state="waiting", hint='说 "hey moss" 唤醒')
    log(f"[WAKE] VAD 模式已启动 | device={INPUT_DEVICE} rate={VAD_SAMPLE_RATE} threshold={VAD_ENERGY_THRESHOLD}")

    chunk_frames = int(VAD_SAMPLE_RATE * VAD_SCAN_SECS)
    chunk_bytes = chunk_frames * 2

    buffer: list = []
    in_speech = False
    silence_count = 0

    proc = subprocess.Popen(
        ["arecord", "-D", INPUT_DEVICE, "-f", "S16_LE",
         "-r", str(VAD_SAMPLE_RATE), "-c", "1", "-t", "raw"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
    )

    try:
        while not shutdown_event.is_set():
            raw = proc.stdout.read(chunk_bytes)
            if len(raw) < chunk_bytes:
                break

            energy = rms_energy(raw)
            buffer.append(raw)

            if energy > VAD_ENERGY_THRESHOLD:
                if not in_speech:
                    in_speech = True
                    silence_count = 0
                    log(f"[VAD] 检测到语音 (energy={energy:.0f})")
                else:
                    silence_count = 0
            elif in_speech:
                silence_count += 1
                if silence_count >= VAD_MIN_SILENCE:
                    in_speech = False
                    all_raw = b"".join(buffer)
                    buffer = []

                    total_secs = len(all_raw) / (VAD_SAMPLE_RATE * 2)
                    if total_secs < 0.6:
                        log(f"[VAD] 语音过短 ({total_secs:.1f}s)，忽略")
                        continue

                    log(f"[VAD] 语音段结束 ({total_secs:.1f}s)，正在识别...")
                    try:
                        heard = transcribe_raw(all_raw, VAD_SAMPLE_RATE)
                    except Exception as exc:
                        log(f"[VAD] STT 失败: {exc}")
                        heard = ""

                    heard_lower = heard.lower()
                    log(f"[VAD] 识别文本: {heard}")

                    if any(phrase in heard_lower for phrase in WAKE_PHRASES):
                        log(f"[WAKE] 唤醒词命中: {heard}")
                        update_ui(state="listening", hint="唤醒成功！请说出指令...")
                        _beep_audio()
                        _open_visual_ui()
                        process_once()
                        update_ui(state="waiting", hint='说 "hey moss" 唤醒')
                    else:
                        log(f"[VAD] 非唤醒词，继续监听")

    finally:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            proc.kill()


# ═══════════════════════════════════════════
#  入口
# ═══════════════════════════════════════════
def main():
    startup_checks()
    log(f"[hey-moss] web=http://{HOST}:{PORT}")
    log(f"[hey-moss] input={INPUT_DEVICE} channel={MIC_CHANNEL} play={PLAY_DEVICE}")
    log(f"[hey-moss] VAD 唤醒模式 | threshold={VAD_ENERGY_THRESHOLD} scan={VAD_SCAN_SECS}s")
    log(f"[hey-moss] 已加载 {len(CMD_TABLE)} 条指令关键词")

    Thread(target=wake_loop, daemon=True).start()
    server = HTTPServer((HOST, PORT), SSEHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        shutdown_event.set()
        server.shutdown()


if __name__ == "__main__":
    main()
