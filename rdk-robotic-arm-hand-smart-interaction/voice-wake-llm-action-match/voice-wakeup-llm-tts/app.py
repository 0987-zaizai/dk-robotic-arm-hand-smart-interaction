#!/usr/bin/env python3
"""RDK X5 离线语音识别可视化应用"""

import asyncio, json, os, threading, time
import numpy as np
import sounddevice as sd
import sherpa_onnx
from flask import Flask, render_template, send_from_directory
import websockets

SAMPLE_RATE = 16000
CHANNELS = 1
DTYPE = "int16"
RECORD_SECONDS = 3
SLIDE_SECONDS = 1.5
DEVICE = 0  # sounddevice 索引: 0 = ES8326 HiFi

MODEL_DIR = "/opt/sherpa-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
MODEL_PATH = os.path.join(MODEL_DIR, "model.int8.onnx")
TOKENS_PATH = os.path.join(MODEL_DIR, "tokens.txt")
WS_PORT = 8765
HTTP_PORT = 5000

recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
    model=MODEL_PATH, tokens=TOKENS_PATH,
    num_threads=4, sample_rate=SAMPLE_RATE, feature_dim=80,
    decoding_method="greedy_search", debug=False, provider="cpu",
    language="zh", use_itn=True,
)

connected = set()
latest_audio = np.zeros(SAMPLE_RATE * RECORD_SECONDS, dtype=np.int16)
latest_text = ""
lock = threading.Lock()

async def broadcast(msg):
    if not connected: return
    data = json.dumps(msg, ensure_ascii=False)
    dead = set()
    for ws in connected:
        try: await ws.send(data)
        except websockets.exceptions.ConnectionClosed: dead.add(ws)
    connected.difference_update(dead)

async def ws_handler(ws):
    connected.add(ws)
    try:
        with lock:
            if len(latest_audio) > 0:
                await ws.send(json.dumps({"type":"waveform","data":latest_audio[:8000].tolist()}, ensure_ascii=False))
            if latest_text:
                await ws.send(json.dumps({"type":"text","text":latest_text}, ensure_ascii=False))
        async for _ in ws: pass
    except: pass
    finally: connected.discard(ws)

def capture_loop():
    global latest_audio, latest_text
    print(f"[录音] 设备索引={DEVICE}, {SAMPLE_RATE}Hz")
    try:
        t = sd.rec(int(0.5*SAMPLE_RATE), samplerate=SAMPLE_RATE, channels=CHANNELS, dtype=DTYPE, device=DEVICE)
        sd.wait()
        print(f"[录音] 测试通过, RMS={np.sqrt(np.mean(t.astype(float)**2)):.1f}")
    except Exception as e:
        print(f"[录音] 测试失败: {e}")
        return

    frame = int(SAMPLE_RATE * RECORD_SECONDS)
    slide = int(SAMPLE_RATE * SLIDE_SECONDS)

    while True:
        try:
            rec = sd.rec(frame, samplerate=SAMPLE_RATE, channels=CHANNELS, dtype=DTYPE, device=DEVICE)
            sd.wait()
            a = rec.flatten()
            with lock:
                latest_audio = a.copy()
                step = max(1, len(a)//8000)
                wf = a[::step].tolist()

            stream = recognizer.create_stream()
            stream.accept_waveform(SAMPLE_RATE, a.tolist())
            recognizer.decode_stream(stream)
            result = stream.result.text.strip()

            if result:
                print(f"[识别] {result}")
                with lock: latest_text = result
                msg = {"type":"result","text":result,"waveform":wf}
            else:
                msg = {"type":"waveform","data":wf}

            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            loop.run_until_complete(broadcast(msg))
            loop.close()
            time.sleep(SLIDE_SECONDS)
        except KeyboardInterrupt: break
        except Exception as e:
            print(f"[错误] {e}")
            time.sleep(1)

app = Flask(__name__)
@app.route("/")
def index(): return render_template("index.html", ws_port=WS_PORT)
@app.route("/static/<path:f>")
def static_files(f): return send_from_directory("static", f)

def main():
    t = threading.Thread(target=capture_loop, daemon=True); t.start()
    async def run_ws():
        async with websockets.serve(ws_handler, "0.0.0.0", WS_PORT):
            print(f"[WS] ws://0.0.0.0:{WS_PORT}")
            await asyncio.Future()
    threading.Thread(target=lambda: asyncio.run(run_ws()), daemon=True).start()
    print(f"[Web] http://0.0.0.0:{HTTP_PORT}")
    app.run(host="0.0.0.0", port=HTTP_PORT, debug=False, use_reloader=False)

if __name__ == "__main__": main()
