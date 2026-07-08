"""
RDK 板端 - 接收推流 + 人脸检测
===============================
接收电脑端推来的摄像头画面，实时做人脸检测。
与电脑端的 stream_send.py 配合使用。

用法（在 RDK 板上运行）：
  python stream_receive.py --port 9999

依赖：
  pip install opencv-python numpy
"""

import socket
import struct
import cv2
import numpy as np
import argparse
import datetime
import os


def parse_args():
    parser = argparse.ArgumentParser(description="RDK 板端接收推流 + 人脸检测")
    parser.add_argument("--port", type=int, default=9999, help="监听端口 (默认 9999)")
    parser.add_argument("--save-dir", type=str, default="screenshots", help="截图保存目录")
    return parser.parse_args()


def main():
    args = parse_args()
    os.makedirs(args.save_dir, exist_ok=True)

    # 加载 Haar Cascade（OpenCV 内置的人脸检测模型）
    cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
    face_cascade = cv2.CascadeClassifier(cascade_path)
    if face_cascade.empty():
        print("[错误] 无法加载人脸检测模型")
        return
    print("[模型] 人脸检测模型已加载")

    # 监听端口
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("0.0.0.0", args.port))
    server.listen(1)
    print(f"[监听] 等待电脑端连接 0.0.0.0:{args.port} ...")

    conn, addr = server.accept()
    print(f"[连接] 电脑端已连接: {addr}")
    print("[操作] q 退出 | s 截图")

    fps_counter = 0
    fps_timer = cv2.getTickCount()
    fps_display = 0.0
    frame_count = 0

    # 接收缓冲区
    data_buffer = b""

    while True:
        try:
            # 先收 4 字节长度
            while len(data_buffer) < 4:
                chunk = conn.recv(4096)
                if not chunk:
                    raise ConnectionResetError
                data_buffer += chunk

            # 解析帧长度
            frame_len = struct.unpack("!I", data_buffer[:4])[0]
            data_buffer = data_buffer[4:]

            # 收完整个 JPEG
            while len(data_buffer) < frame_len:
                chunk = conn.recv(min(65536, frame_len - len(data_buffer)))
                if not chunk:
                    raise ConnectionResetError
                data_buffer += chunk

            # 取出完整帧
            jpeg_data = data_buffer[:frame_len]
            data_buffer = data_buffer[frame_len:]

        except (ConnectionResetError, BrokenPipeError, OSError):
            print("[断开] 电脑端连接断开")
            break

        # 解码 JPEG
        frame = cv2.imdecode(np.frombuffer(jpeg_data, dtype=np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            continue

        frame_count += 1
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

        # --- 人脸检测 ---
        faces = face_cascade.detectMultiScale(
            gray, scaleFactor=1.3, minNeighbors=5, minSize=(30, 30)
        )

        # 画人脸框
        for i, (x, y, w, h) in enumerate(faces):
            cv2.rectangle(frame, (x, y), (x + w, y + h), (0, 255, 0), 2)
            cv2.putText(frame, f"Face #{i+1}", (x, y - 10),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)

        # FPS
        fps_counter += 1
        if frame_count % 30 == 0:
            t = cv2.getTickCount()
            fps_display = fps_counter / ((t - fps_timer) / cv2.getTickFrequency())
            fps_timer = t
            fps_counter = 0

        # 信息
        cv2.putText(frame, f"Faces: {len(faces)} | FPS: {fps_display:.1f}",
                    (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 200, 255), 2)
        cv2.putText(frame, "q:退出  s:截图",
                    (10, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 200, 255), 2)

        cv2.imshow("RDK 端 - 人脸检测 (推流)", frame)

        key = cv2.waitKey(1) & 0xFF
        if key == ord("q") or key == 27:
            break
        elif key == ord("s"):
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            path = os.path.join(args.save_dir, f"stream_face_{ts}.jpg")
            cv2.imwrite(path, frame)
            print(f"[截图] {path}")

    conn.close()
    server.close()
    cv2.destroyAllWindows()
    print("[退出] 接收结束")


if __name__ == "__main__":
    main()
