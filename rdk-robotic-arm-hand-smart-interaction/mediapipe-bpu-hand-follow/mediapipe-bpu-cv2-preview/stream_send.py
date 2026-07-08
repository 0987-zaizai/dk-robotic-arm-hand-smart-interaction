"""
电脑端 - 摄像头推流脚本
=======================
把电脑自带摄像头的画面通过 TCP 推送到 RDK 板端。
与板端 stream_receive.py 配合使用。

用法：
  python stream_send.py --ip 192.168.x.x --port 9999

依赖：
  pip install opencv-python numpy
"""

import socket
import struct
import cv2
import argparse
import time


def parse_args():
    parser = argparse.ArgumentParser(description="电脑摄像头推流 -> RDK 板端")
    parser.add_argument("--ip", required=True, help="RDK 板子的 IP 地址")
    parser.add_argument("--port", type=int, default=9999, help="端口 (默认 9999)")
    parser.add_argument("--camera", type=int, default=0, help="摄像头编号 (默认 0)")
    parser.add_argument("--fps", type=int, default=20, help="推流帧率上限 (默认 20)")
    parser.add_argument("--quality", type=int, default=70, help="JPEG 压缩质量 0-100 (默认 70)")
    return parser.parse_args()


def main():
    args = parse_args()

    # 打开电脑摄像头
    cap = cv2.VideoCapture(args.camera)
    if not cap.isOpened():
        print(f"[错误] 无法打开摄像头 #{args.camera}")
        return

    # 连接板端
    print(f"[连接] 正在连接 RDK 板 {args.ip}:{args.port} ...")
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.connect((args.ip, args.port))
    except Exception as e:
        print(f"[错误] 连接失败: {e}")
        cap.release()
        return
    print(f"[连接] 已连接！按 'q' 退出")

    frame_interval = 1.0 / args.fps
    last_send = 0

    while True:
        ret, frame = cap.read()
        if not ret:
            print("[警告] 摄像头读取失败")
            break

        # 限帧率
        now = time.time()
        if now - last_send < frame_interval:
            continue
        last_send = now

        # 压缩为 JPEG
        ret, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, args.quality])
        if not ret:
            continue

        data = jpeg.tobytes()
        try:
            # 先发 4 字节长度（大端），再发图像数据
            sock.sendall(struct.pack("!I", len(data)))
            sock.sendall(data)
        except (BrokenPipeError, ConnectionResetError):
            print("[断开] 板端连接断开")
            break

        # 在电脑窗口显示本地预览
        cv2.imshow("推流中... (按 q 退出)", frame)
        if cv2.waitKey(1) & 0xFF == ord("q"):
            break

    cap.release()
    sock.close()
    cv2.destroyAllWindows()
    print("[退出] 推流结束")


if __name__ == "__main__":
    main()
