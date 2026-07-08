#!/usr/bin/env python3
"""
小莫小莫 语音助手 —— 双链路版

流程:
1. Yahboom ASR 识别唤醒词 "小莫小莫"
2. INMP441 录音
3. sherpa-onnx 离线 STT
4. 双链路并行:
   - 链路A: 豆包 Turbo2.1 → 火山 TTS（豆包音色）→ aplay 播报
   - 链路B: 动作组关键词匹配 → 手势舵机控制
5. Web UI (端口 8080) 实时显示全流程状态
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Event, Lock, Thread

import numpy as np
import requests
import sherpa_onnx
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

from yahboom_asr_v3 import YahboomASR

# ═══════════════════════════════════════════
#  环境变量 / 常量
# ═══════════════════════════════════════════
HOST = os.getenv("XIAOMO_HOST", "0.0.0.0")
PORT = int(os.getenv("XIAOMO_PORT", "8080"))
RECORD_SECS = int(os.getenv("XIAOMO_RECORD_SECS", "5"))
INPUT_DEVICE = os.getenv("XIAOMO_INPUT_DEVICE", "hw:1,0")
INPUT_RATE = int(os.getenv("XIAOMO_INPUT_RATE", "48000"))
PLAY_DEVICE = os.getenv("XIAOMO_PLAY_DEVICE", "hw:0,0")
MIC_CHANNEL = os.getenv("XIAOMO_CHANNEL", "left").lower()

# ── 豆包 LLM ──
ARK_API_KEY = os.getenv("ARK_API_KEY", "2gl0uO1ttWZxFxvJKuH0W-3k39xh8LEG")
ARK_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"
LLM_ENDPOINT = os.getenv("LLM_ENDPOINT", "ark-97987619-357c-4e09-b369-3d8c44232f70-b32fe")
LLM_TIMEOUT = int(os.getenv("XIAOMO_LLM_TIMEOUT", "20"))

# ── 火山 TTS ──
TTS_ENDPOINT = os.getenv("TTS_ENDPOINT", "ep-m-20260630183434-f4lv4")
TTS_VOICE = os.getenv("TTS_VOICE", "zh_female_shuangkuaisisi_moon_bigtts")

# ── 唤醒 ──
WAKE_WORD_INDEX = int(os.getenv("XIAOMO_WAKE_INDEX", "2"))
WAKE_IDS = {
    int(token.strip(), 0)
    for token in os.getenv("XIAOMO_WAKE_IDS", str(WAKE_WORD_INDEX)).split(",")
    if token.strip()
}

# ── STT 模型 ──
MODEL = "/opt/sherpa-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17/model.int8.onnx"
TOKENS = "/opt/sherpa-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17/tokens.txt"

SYSTEM_PROMPT = (
    "你是小莫，一个运行在 RDK X3 上的中文语音助手。"
    "回答要简洁、自然、适合语音播报，尽量控制在80字内。"
)

UI_OPENED_FLAG = "/tmp/xiaomo_ui_opened.flag"

# ── RGB 颜色 ──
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
#  手势控制（延迟导入，避免 I2C 冲突）
# ═══════════════════════════════════════════
_gesture_bus = None


def _init_gesture():
    """延迟初始化手势控制总线。Returns True on success."""
    global _gesture_bus
    if _gesture_bus is not None:
        return True
    try:
        sys.path.insert(0, "/userdata/dexhand")
        import gesture_hand_control as ghc
        port = ghc.resolve_serial_port("auto")
        _gesture_bus = ghc.SCSBus(port=port, baud=1000000)
        log(f"[GESTURE] 串口已连接: {ghc.describe_serial_port_choice(port)}")
        return True
    except Exception as e:
        log(f"[GESTURE] 连接失败: {e}")
        _gesture_bus = None
        return False


def _do_gesture(gesture_name):
    """执行单个手势动作。gesture_name: 'open' | 'fist'"""
    if not _init_gesture():
        return
    try:
        sys.path.insert(0, "/userdata/dexhand")
        import gesture_hand_control as ghc
        pose = ghc.build_pose(gesture_name)
        speed = ghc.build_speed_map(pose)
        _gesture_bus.sync_write_pos_speed(pose, speed=speed)
        log(f"[GESTURE] 执行完成: {gesture_name}")
    except Exception as e:
        log(f"[GESTURE] 执行失败 ({gesture_name}): {e}")


# ── 动作组关键词 → 手势映射 ──
ACTION_KEYWORDS = [
    ("张开", "open"), ("打开", "open"), ("松手", "open"), ("放手", "open"),
    ("握拳", "fist"), ("拳头", "fist"), ("抓紧", "fist"), ("捏紧", "fist"),
]


def match_action(text: str):
    """匹配动作组关键词，返回 (关键词, gesture_name) 或 None。"""
    text = text.strip()
    for keyword, gesture in ACTION_KEYWORDS:
        if keyword in text:
            return keyword, gesture
    return None


# ═══════════════════════════════════════════
#  全局状态
# ═══════════════════════════════════════════
shutdown_event = Event()
history_lock = Lock()
conversation = []
ui_state = {
    "state": "waiting",
    "hint": '说 "小莫小莫" 唤醒',
    "heard": "",
    "reply": "",
    "ts": int(time.time() * 1000),
}
_current_asr = None

_executor = ThreadPoolExecutor(max_workers=2)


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
<title>小莫小莫 语音助手</title>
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
<div class="title">小莫小莫 语音助手</div>
<div class="sub">豆包 LLM + 火山 TTS + 手势控制</div>
<div class="card">
  <div class="row">
    <div class="dot waiting" id="dot"></div>
    <div class="label" id="status">等待唤醒</div>
  </div>
  <div class="box">
    <div class="cap">提示</div>
    <div class="txt hint" id="hint">说 "小莫小莫" 唤醒</div>
  </div>
  <div class="box">
    <div class="cap">识别到的话</div>
    <div class="txt heard" id="heard">-</div>
  </div>
  <div class="box">
    <div class="cap">小莫回复</div>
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

    def log_message(self, fmt, *args):
        pass


# ═══════════════════════════════════════════
#  音频 — 录音 / STT（复用旧版）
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
    with tempfile.NamedTemporaryFile(prefix="xiaomo_", suffix=".wav", delete=False) as f:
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
#  豆包 LLM
# ═══════════════════════════════════════════
def ask_doubao(user_text):
    if not ARK_API_KEY:
        return "还没有配置豆包 API Key。"

    with history_lock:
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        messages.extend(conversation[-8:])
        messages.append({"role": "user", "content": user_text})

    resp = requests.post(
        f"{ARK_BASE_URL}/chat/completions",
        headers={"Authorization": f"Bearer {ARK_API_KEY}", "Content-Type": "application/json"},
        json={
            "model": LLM_ENDPOINT,
            "messages": messages,
            "temperature": 0.7,
            "max_tokens": 256,
        },
        timeout=LLM_TIMEOUT,
        verify=False,
    )
    resp.raise_for_status()
    data = resp.json()
    reply = data["choices"][0]["message"]["content"].strip()

    with history_lock:
        conversation.append({"role": "user", "content": user_text})
        conversation.append({"role": "assistant", "content": reply})
        del conversation[:-12]
    return reply


# ═══════════════════════════════════════════
#  火山 TTS（豆包音色）
# ═══════════════════════════════════════════
def volc_tts(text):
    """火山 TTS → 返回 wav 文件路径"""
    resp = requests.post(
        f"{ARK_BASE_URL}/audio/speech",
        headers={"Authorization": f"Bearer {ARK_API_KEY}", "Content-Type": "application/json"},
        json={
            "model": TTS_ENDPOINT,
            "input": text,
            "voice": TTS_VOICE,
            "response_format": "wav",
        },
        timeout=30,
        verify=False,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"TTS 失败 ({resp.status_code}): {resp.text[:200]}")
    wav_path = tempfile.mktemp(prefix="xiaomo_tts_", suffix=".wav")
    with open(wav_path, "wb") as f:
        f.write(resp.content)
    return wav_path


def speak_text(text):
    if not text.strip():
        return
    wav = None
    try:
        wav = volc_tts(text)
        # 转 24kHz 单声道给 aplay
        out = tempfile.mktemp(prefix="xiaomo_play_", suffix=".wav")
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
             "-i", wav, "-ar", "24000", "-ac", "1", out],
            check=True, capture_output=True, timeout=30,
        )
        subprocess.run(
            ["aplay", "-D", PLAY_DEVICE, out],
            check=True, capture_output=True, timeout=60,
        )
        try:
            os.unlink(out)
        except FileNotFoundError:
            pass
    except Exception as e:
        log(f"[TTS] 播放失败: {e}")
    finally:
        if wav:
            try:
                os.unlink(wav)
            except FileNotFoundError:
                pass


# ═══════════════════════════════════════════
#  主流程 — 一次完整的唤醒→双链路执行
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


def process_once():
    update_ui(state="listening", hint=f"正在录音 {RECORD_SECS} 秒...", heard="", reply="")
    wav = None
    try:
        wav = record_audio(RECORD_SECS)
        heard = transcribe(wav)
        if not heard:
            update_ui(state="waiting", hint='没听清楚，再说一次 "小莫小莫"', heard="", reply="")
            return
        log(f"[STT] {heard}")

        # ── 链路B: 动作组关键词匹配 ──
        action = match_action(heard)
        if action:
            kw, gesture = action
            log(f"[ACTION] 命中 '{kw}' → {gesture}")
            # 异步执行手势（不阻塞语音播报）
            _executor.submit(_do_gesture, gesture)

        # ── 链路A: 豆包 LLM ──
        update_ui(state="thinking", hint="正在思考...", heard=heard, reply="")
        reply = ask_doubao(heard)

        # 如果命中了动作，在回复前加一句确认
        if action:
            kw, gesture = action
            reply = f"好的，{kw}。{reply}"

        log(f"[LLM] {reply}")
        update_ui(state="speaking", hint="正在播报...", heard=heard, reply=reply)
        speak_text(reply)
        update_ui(state="waiting", hint='说 "小莫小莫" 唤醒', heard=heard, reply=reply)

    except Exception as exc:
        log(f"[ERROR] {exc}")
        update_ui(state="error", hint=str(exc), reply="处理失败")
        time.sleep(2)
        update_ui(state="waiting", hint='说 "小莫小莫" 唤醒')
    finally:
        if wav:
            try:
                os.unlink(wav)
            except FileNotFoundError:
                pass


# ═══════════════════════════════════════════
#  唤醒监听循环
# ═══════════════════════════════════════════
def _register_wake_word(asr):
    """向 Yahboom ASR 注册「小莫小莫」唤醒词。"""
    try:
        count = asr.read_word_count()
        log(f"[WAKE] 当前词条数: {count}")
        if WAKE_WORD_INDEX >= count:
            log(f"[WAKE] 正在注册唤醒词 ID={WAKE_WORD_INDEX}: 小莫小莫")
            asr.add_word(WAKE_WORD_INDEX, "小莫小莫")
            time.sleep(0.5)
            log("[WAKE] 注册完成")
        else:
            log(f"[WAKE] ID={WAKE_WORD_INDEX} 已存在，跳过注册")
    except Exception as e:
        log(f"[WAKE] 注册唤醒词失败: {e}")


def wake_loop():
    global _current_asr
    update_ui(state="waiting", hint='说 "小莫小莫" 唤醒')
    asr = None
    try:
        while not shutdown_event.is_set():
            try:
                if asr is None:
                    asr = YahboomASR()
                    _current_asr = asr
                    _register_wake_word(asr)
                    asr.set_rgb_color(*BLUE)
                    log(f"[WAKE] Yahboom ASR 已连接, WAKE_IDS={sorted(WAKE_IDS)}")
                    update_ui(state="waiting", hint='说 "小莫小莫" 唤醒')
                result = asr.read_result()
                if result in WAKE_IDS:
                    log(f"[WAKE] result={result}")
                    _open_visual_ui()
                    process_once()
                time.sleep(0.12)
            except OSError as exc:
                log(f"[WAKE-ERROR] {exc}")
                update_ui(state="error", hint="唤醒模块通信异常，正在重连...")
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
    log(f"[xiaomo] web=http://{HOST}:{PORT}")
    log(f"[xiaomo] input={INPUT_DEVICE} channel={MIC_CHANNEL} play={PLAY_DEVICE}")
    log(f"[xiaomo] wake_ids={sorted(WAKE_IDS)}")
    log(f"[xiaomo] LLM={LLM_ENDPOINT}  TTS={TTS_ENDPOINT} voice={TTS_VOICE}")

    Thread(target=wake_loop, daemon=True).start()
    server = HTTPServer((HOST, PORT), SSEHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        shutdown_event.set()
        _executor.shutdown(wait=False)
        server.shutdown()


if __name__ == "__main__":
    main()
