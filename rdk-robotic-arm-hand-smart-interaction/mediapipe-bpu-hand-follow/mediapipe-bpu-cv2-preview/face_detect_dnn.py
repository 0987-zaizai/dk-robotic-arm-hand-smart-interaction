"""
人脸检测 - DNN 版（精度更高，支持侧脸）
===========================================
使用 OpenCV DNN + Caffe SSD 模型。
需要手动下载模型文件：
  wget https://github.com/opencv/opencv_3rdparty/raw/dnn_samples_face_detector_20170830/res10_300x300_ssd_iter_140000.caffemodel
  wget https://raw.githubusercontent.com/opencv/opencv/master/samples/dnn/face_detector/deploy.prototxt
"""

import cv2
import argparse
import datetime
import os
from pathlib import Path


def parse_args():
    parser = argparse.ArgumentParser(description="DNN 人脸检测（更高精度）")
    parser.add_argument("--camera", type=int, default=0)
    parser.add_argument("--model", type=str, default="res10_300x300_ssd_iter_140000.caffemodel")
    parser.add_argument("--config", type=str, default="deploy.prototxt")
    parser.add_argument("--confidence", type=float, default=0.5, help="置信度阈值")
    return parser.parse_args()


def main():
    args = parse_args()

    # 检查模型文件
    if not Path(args.model).exists() or not Path(args.config).exists():
        print("[ERROR] 模型文件不存在！请先下载：")
        print(f"  wget https://github.com/opencv/opencv_3rdparty/raw/"
              f"dnn_samples_face_detector_20170830/{args.model}")
        print(f"  wget https://raw.githubusercontent.com/opencv/opencv/"
              f"master/samples/dnn/face_detector/{args.config}")
        return

    # 加载 DNN 模型
    net = cv2.dnn.readNetFromCaffe(args.config, args.model)
    print(f"[INFO] 已加载模型: {args.model}")

    cap = cv2.VideoCapture(args.camera)
    if not cap.isOpened():
        print(f"[ERROR] 无法打开摄像头 #{args.camera}")
        return

    os.makedirs("screenshots", exist_ok=True)

    while True:
        ret, frame = cap.read()
        if not ret:
            break

        h, w = frame.shape[:2]

        # 构建 blob 并推理
        blob = cv2.dnn.blobFromImage(frame, 1.0, (300, 300), (104.0, 177.0, 123.0))
        net.setInput(blob)
        detections = net.forward()

        # 绘制检测结果
        face_count = 0
        for i in range(detections.shape[2]):
            confidence = detections[0, 0, i, 2]
            if confidence < args.confidence:
                continue
            face_count += 1
            box = detections[0, 0, i, 3:7] * [w, h, w, h]
            x1, y1, x2, y2 = box.astype(int)

            cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 255, 0), 2)
            cv2.putText(frame, f"Face #{face_count} {confidence:.2f}",
                        (x1, y1 - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)

        # 信息
        cv2.putText(frame, f"Faces: {face_count} | q:退出 s:截图",
                    (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 200, 255), 2)

        cv2.imshow("Face Detection (DNN)", frame)

        key = cv2.waitKey(1) & 0xFF
        if key in (ord("q"), 27):
            break
        elif key == ord("s"):
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            cv2.imwrite(f"screenshots/dnn_face_{ts}.jpg", frame)
            print(f"[INFO] 截图已保存")

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
