"""
人脸检测 - 本地摄像头实时检测
===============================
使用 OpenCV Haar Cascade 实现，无需额外下载模型。

快捷键：
  q / ESC  退出
  s        保存当前帧到 screenshots/ 目录
  r        重置检测参数
"""

import os
import cv2
import datetime
import argparse


def parse_args():
    parser = argparse.ArgumentParser(description="实时人脸检测")
    parser.add_argument("--camera", type=int, default=0, help="摄像头编号 (默认 0)")
    parser.add_argument("--scale", type=float, default=1.3, help="图像缩放系数 (默认 1.3, 越大越快但可能漏检)")
    parser.add_argument("--min-neighbors", type=int, default=5,
                        help="最小邻域数 (默认 5, 越大误检越少但可能漏检)")
    parser.add_argument("--min-size", type=int, default=30, help="最小人脸像素 (默认 30)")
    parser.add_argument("--cascade", type=str, default=None,
                        help="Haar Cascade XML 路径 (默认使用 OpenCV 内置 haarcascade_frontalface_default.xml)")
    parser.add_argument("--save-dir", type=str, default="screenshots", help="截图保存目录")
    return parser.parse_args()


def get_cascade_path(cascade_arg: str | None) -> str:
    """获取 Haar Cascade 文件路径。"""
    if cascade_arg and os.path.exists(cascade_arg):
        return cascade_arg

    # 使用 OpenCV 内置的正面人脸检测模型
    paths = [
        cv2.data.haarcascades + "haarcascade_frontalface_default.xml",
        cv2.data.haarcascades + "haarcascade_frontalface_alt2.xml",
        cv2.data.haarcascades + "haarcascade_frontalface_alt.xml",
    ]
    for p in paths:
        if os.path.exists(p):
            return p
    raise FileNotFoundError("未找到 Haar Cascade 模型文件。请确认 opencv-python 已正确安装。")


def draw_face_info(frame, faces, fps):
    """在画面上绘制人脸框和信息。"""
    for i, (x, y, w, h) in enumerate(faces):
        # 人脸框
        cv2.rectangle(frame, (x, y), (x + w, y + h), (0, 255, 0), 2)
        # 标注编号
        label = f"Face #{i + 1}"
        cv2.putText(frame, label, (x, y - 10),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)

    # 左上角信息
    info_lines = [
        f"Faces: {len(faces)}",
        f"FPS: {fps:.1f}",
        "q/ESC: 退出 | s: 截图",
    ]
    for i, text in enumerate(info_lines):
        cv2.putText(frame, text, (10, 30 + i * 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 200, 255), 2)


def main():
    args = parse_args()

    # 加载 Haar Cascade 分类器
    cascade_path = get_cascade_path(args.cascade)
    print(f"[INFO] 加载模型: {cascade_path}")
    face_cascade = cv2.CascadeClassifier(cascade_path)
    if face_cascade.empty():
        raise RuntimeError(f"无法加载 Cascade 分类器: {cascade_path}")

    # 打开摄像头
    cap = cv2.VideoCapture(args.camera)
    if not cap.isOpened():
        raise RuntimeError(f"无法打开摄像头 #{args.camera}。\n"
                           "检查项：\n"
                           "  1) 摄像头是否已连接\n"
                           "  2) 是否有其他程序占用摄像头\n"
                           "  3) 尝试 --camera 1 切换设备")

    print(f"[INFO] 摄像头 #{args.camera} 已打开")
    print(f"[INFO] 分辨率: {int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))}x"
          f"{int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))}")
    print("[INFO] 按 'q' 或 ESC 退出，按 's' 截图\n")

    os.makedirs(args.save_dir, exist_ok=True)

    # FPS 计算
    fps_counter = 0
    fps_timer = cv2.getTickCount()
    fps_display = 0.0
    frame_count = 0

    while True:
        ret, frame = cap.read()
        if not ret:
            print("[WARN] 无法读取帧，摄像头可能断开")
            break

        frame_count += 1
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

        # --- 人脸检测 ---
        faces = face_cascade.detectMultiScale(
            gray,
            scaleFactor=args.scale,
            minNeighbors=args.min_neighbors,
            minSize=(args.min_size, args.min_size),
        )

        # --- FPS 计算（每秒刷新一次）---
        fps_counter += 1
        if frame_count % 30 == 0:
            t = cv2.getTickCount()
            fps_display = fps_counter / ((t - fps_timer) / cv2.getTickFrequency())
            fps_timer = t
            fps_counter = 0

        # --- 绘制 ---
        draw_face_info(frame, faces, fps_display)
        cv2.imshow("人脸检测 - Face Detection", frame)

        # --- 按键处理 ---
        key = cv2.waitKey(1) & 0xFF
        if key in (ord("q"), 27):  # q 或 ESC
            print("[INFO] 用户退出")
            break
        elif key == ord("s"):  # 截图
            timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = os.path.join(args.save_dir, f"face_{timestamp}.jpg")
            cv2.imwrite(filename, frame)
            print(f"[INFO] 截图已保存: {filename}")

    cap.release()
    cv2.destroyAllWindows()
    print("[INFO] 程序已退出")


if __name__ == "__main__":
    main()
