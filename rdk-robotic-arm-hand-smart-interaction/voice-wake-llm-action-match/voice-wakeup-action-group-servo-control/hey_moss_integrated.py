#!/usr/bin/env python3
"""
Hey Moss 语音助手（整合版）—— 31 条指令优先 + LLM 兜底

流程:
1. Yahboom ASR 识别唤醒词 "hey moss"
2. INMP441 录音
3. sherpa-onnx 离线 STT
4. 匹配 31 条本地指令 → 命中直接执行 + TTS 播报 + RGB 反馈
5. 未命中 → DeepSeek LLM → TTS 播报
6. Web UI (端口 8080) 实时显示全流程状态
"""
import asyncio
import json
import os
import subprocess
import tempfile
import time
import wave
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Event, Lock, Thread

import edge_tts
import numpy as np
import requests
import sherpa_onnx

from yahboom_asr_v3 import YahboomASR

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
WAKE_IDS = {
    int(token.strip(), 0)
    for token in os.getenv("HEY_MOSS_WAKE_IDS", "0,1").split(",")
    if token.strip()
}
MODEL = "/opt/sherpa-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17/model.int8.onnx"
TOKENS = "/opt/sherpa-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17/tokens.txt"
SYSTEM_PROMPT = (
    "你是 Moss，一个运行在 RDK X5 上的中文语音助手。"
    "回答要简洁、自然、适合语音播报，尽量控制在80字内。"
)

UI_OPENED_FLAG = "/tmp/asr_ui_opened.flag"

# RGB 颜色（给扩展板灯效用）
RED = (255, 0, 0)
GREEN = (0, 255, 0)
BLUE = (0, 0, 255)
WHITE = (255, 255, 255)
ORANGE = (255, 165, 0)
YELLOW = (255, 255, 0)
CYAN = (0, 255, 255)
PURPLE = (255, 0, 255)
OFF = (0, 0, 0)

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
_current_asr = None  # 模块级，供指令处理器使用 RGB 灯/蜂鸣器


def _get_asr():
    return _current_asr


def _beep(duration=0.12):
    asr = _get_asr()
    if asr is not None:
        try:
            asr.set_buzzer(True)
            time.sleep(duration)
            asr.set_buzzer(False)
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
<div class="title">Hey Moss 语音助手（整合版）</div>
<div class="sub">31条语音指令 + 云端 LLM 兜底</div>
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
        """接收外部推送结果（兼容旧 asr_result_monitor.py 的 /push_result）"""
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
    require_file("/root/yahboom_asr_v3.py", "Yahboom ASR 驱动脚本")
    for cmd in ("arecord", "aplay", "ffmpeg"):
        require_command(cmd)


def pan_filter():
    if MIC_CHANNEL == "right":
        return "pan=mono|c0=FR"
    if MIC_CHANNEL == "mix":
        return "pan=mono|c0=0.5*FL+0.5*FR"
    return "pan=mono|c0=FL"


def record_audio(seconds):
    with tempfile.NamedTemporaryFile(prefix="hey_moss_", suffix=".wav", delete=False) as f:
        base = f.name[:-4]
    stereo = base + ".stereo.wav"
    mono = base + ".mono.wav"
    subprocess.run(
        ["arecord", "-D", INPUT_DEVICE, "-f", "S16_LE", "-r", str(INPUT_RATE),
         "-c", "2", "-d", str(seconds), stereo],
        check=True, capture_output=True, timeout=seconds + 8,
    )
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
         "-i", stereo, "-af", pan_filter(), "-ac", "1", "-ar", "16000", mono],
        check=True, capture_output=True, timeout=30,
    )
    try:
        os.unlink(stereo)
    except FileNotFoundError:
        pass
    return mono


def transcribe(wav_path):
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
#  31 条语音指令 — 关键词 → 动作映射
# ═══════════════════════════════════════════

# ── 辅助 ──
def _flash_green():
    asr = _get_asr()
    if asr is not None:
        try:
            asr.set_rgb_color(*GREEN)
            time.sleep(0.5)
            asr.set_rgb_color(*BLUE)
        except Exception:
            pass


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


# ── 1. LED 灯光指令 (id 8-15) ──
def _cmd_red():
    asr = _get_asr()
    if asr:
        asr.set_rgb_color(*RED)
    _beep()
    return "已设为红色灯光"


def _cmd_green_light():
    asr = _get_asr()
    if asr:
        asr.set_rgb_color(*GREEN)
    _beep()
    return "已设为绿色灯光"


def _cmd_blue_light():
    asr = _get_asr()
    if asr:
        asr.set_rgb_color(*BLUE)
    _beep()
    return "已设为蓝色灯光"


def _cmd_white():
    asr = _get_asr()
    if asr:
        asr.set_rgb_color(*WHITE)
    _beep()
    return "已设为白色灯光"


def _cmd_light_off():
    asr = _get_asr()
    if asr:
        asr.set_rgb_color(*OFF)
    _beep()
    return "已关闭灯光"


def _cmd_blink():
    asr = _get_asr()
    if asr:
        for _ in range(6):
            asr.set_rgb_color(*WHITE)
            time.sleep(0.15)
            asr.set_rgb_color(*OFF)
            time.sleep(0.15)
    _beep()
    return "灯光闪烁完毕"


def _cmd_breath():
    asr = _get_asr()
    if asr:
        for _ in range(3):
            for i in range(0, 100, 10):
                v = int(i * 2.55)
                asr.set_rgb_color(v, 0, v)
                time.sleep(0.05)
            for i in range(100, 0, -10):
                v = int(i * 2.55)
                asr.set_rgb_color(v, 0, v)
                time.sleep(0.05)
    _beep()
    return "呼吸灯演示完毕"


def _cmd_rainbow():
    asr = _get_asr()
    if asr:
        colors = [RED, ORANGE, YELLOW, GREEN, CYAN, BLUE, PURPLE]
        for _ in range(2):
            for c in colors:
                asr.set_rgb_color(*c)
                time.sleep(0.2)
    _beep()
    return "彩虹灯演示完毕"


# ── 2. 桌面/网页指令 (id 1-4, 7) ──
def _cmd_open_home():
    subprocess.Popen(["xdg-open", "https://developer.d-robotics.cc"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _beep()
    return "已打开地瓜开发者社区"


def _cmd_close_web():
    subprocess.run(["xdotool", "key", "ctrl+w"], capture_output=True, timeout=3)
    _beep()
    return "已关闭当前网页"


def _cmd_open_terminal():
    subprocess.Popen(["lxterminal"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _beep()
    return "已打开终端"


def _cmd_open_editor():
    subprocess.Popen(["mousepad"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _beep()
    return "已打开代码编辑器"


def _cmd_exit_program():
    subprocess.run(["xdotool", "key", "alt+F4"], capture_output=True, timeout=3)
    _beep()
    return "已关闭当前窗口"


# ── 3. 系统指令 (id 5-6) ──
def _cmd_reboot():
    _beep()
    subprocess.run(["sudo", "reboot"], timeout=5)
    return "系统正在重启"


def _cmd_shutdown():
    _beep()
    subprocess.run(["sudo", "poweroff"], timeout=5)
    return "系统正在关机"


# ── 4. 运动指令 (id 16-22) — 预留桩 ──
def _cmd_stub(name):
    _beep()
    return f"{name}指令已收到，硬件控制模块尚未连接"


# ── 5. 信息查询 (id 27-31) ──
def _cmd_introduce():
    _beep()
    return "你好，我是 Moss，运行在地平线 RDK X5 上的离线语音助手。我能控制灯光、打开网页、查询系统状态。说 hey moss 唤醒我。"


def _cmd_what_time():
    now = datetime.now().strftime("%H点%M分")
    _beep()
    return f"现在是{now}"


def _cmd_what_date():
    today = datetime.now().strftime("%Y年%m月%d日")
    _beep()
    return f"今天是{today}"


def _cmd_system_status():
    try:
        r = subprocess.run(["uptime", "-p"], capture_output=True, text=True, timeout=5)
        uptime_str = r.stdout.strip()
    except Exception:
        uptime_str = "获取失败"
    _beep()
    return f"系统运行时间: {uptime_str}"


def _cmd_network_status():
    try:
        r = subprocess.run(["ip", "-4", "addr", "show"], capture_output=True, text=True, timeout=5)
        lines = [l.strip() for l in r.stdout.split("\n") if "inet " in l and "127.0.0.1" not in l]
        ips = "; ".join(lines) if lines else "未获取到IP"
    except Exception:
        ips = "获取失败"
    _beep()
    return f"网络状态: {ips}"


# ── 关键词 → (动作名, 处理函数) ──
# 按匹配优先级排序：长关键词在前，避免短词误匹配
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
    # 内容类 — 走 LLM 更好，这里给快速桩
    ("讲个笑话", lambda: "暂时没有内置笑话，你可以问我任何问题"),
    ("背首古诗", lambda: "床前明月光，疑似地上霜。举头望明月，低头思故乡。"),
    ("播放音乐", lambda: "音乐播放功能需要连接蓝牙音箱，请手动操作"),
    ("停止播放", lambda: "已停止"),
]


def match_command(text: str):
    """尝试匹配 STT 文本中的指令关键词。返回 (指令名, 回复文本) 或 None。"""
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

        # ── 指令匹配优先 ──
        match = match_command(heard)
        if match:
            cmd_name, reply = match
            log(f"[CMD] 命中 '{cmd_name}' → {reply}")
            update_ui(state="command", hint=f"执行指令: {cmd_name}", heard=heard, reply=reply)
            _flash_green()
            speak_text(reply)
            update_ui(state="waiting", hint='说 "hey moss" 唤醒', heard=heard, reply=reply)
            return

        # ── LLM 兜底 ──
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
#  唤醒监听循环（独立线程）
# ═══════════════════════════════════════════
def wake_loop():
    global _current_asr
    update_ui(state="waiting", hint='说 "hey moss" 唤醒')
    asr = None
    try:
        while not shutdown_event.is_set():
            try:
                if asr is None:
                    asr = YahboomASR()
                    _current_asr = asr
                    asr.set_rgb_color(*BLUE)
                    log("[WAKE] Yahboom ASR connected")
                    update_ui(state="waiting", hint='说 "hey moss" 唤醒')
                result = asr.read_result()
                if result in WAKE_IDS:
                    log(f"[WAKE] result={result}")
                    _open_visual_ui()
                    process_once()
                time.sleep(0.12)
            except OSError as exc:
                log(f"[WAKE-ERROR] {exc}")
                update_ui(state="error", hint="唤醒模块通信异常，正在重连...", heard="", reply="")
                if asr is not None:
                    try:
                        asr.close()
                    except Exception:
                        pass
                    asr = None
                    _current_asr = None
                time.sleep(1.5)
    finally:
        if asr is not None:
            try:
                asr.set_rgb_color(*OFF)
            except Exception:
                pass
            asr.close()
        _current_asr = None


# ═══════════════════════════════════════════
#  入口
# ═══════════════════════════════════════════
def main():
    startup_checks()
    log(f"[hey-moss] web=http://{HOST}:{PORT}")
    log(f"[hey-moss] input={INPUT_DEVICE} channel={MIC_CHANNEL} play={PLAY_DEVICE}")
    log(f"[hey-moss] wake_ids={sorted(WAKE_IDS)}")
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
