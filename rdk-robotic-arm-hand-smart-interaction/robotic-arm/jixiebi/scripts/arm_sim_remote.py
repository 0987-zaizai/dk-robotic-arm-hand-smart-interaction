#!/usr/bin/env python3
"""
纯仿真 GUI 遥控器 —— 无需硬件，通过发布 /joint_states 控制 RViz 中的机械臂模型。
"""
import os
import time
import math
import queue
import threading
import argparse
import xml.etree.ElementTree as ET
import tkinter as tk
from tkinter import ttk

import rclpy
from rclpy.node import Node
from sensor_msgs.msg import JointState


# ---- 默认参数 ----
DEFAULT_BASE_DEG = 4.0
DEFAULT_ARM_DEG = 2.0
DEFAULT_WRIST_DEG = 3
DEFAULT_SPIN_PERCENT = 30
DEFAULT_REPEAT_S = 0.06
DEFAULT_LOOP_S = 0.02
DEFAULT_TIME_SCALE = 60.0

JOINT_MAP = {
    # 轴名 -> URDF 关节名
    "base":   "j1",
    "big":    "j2",
    "small":  "j3",
    "spin":   "j4",
    "wrist":  "j5",
}


# ================================================================
#  仿真关节发布器
# ================================================================
class SimJointPublisher:
    def __init__(self, urdf_path: str, topic: str, time_scale: float):
        if not rclpy.ok():
            rclpy.init()

        self._node = Node("sim_remote_joint_states")
        self._pub = self._node.create_publisher(JointState, str(topic), 10)

        self._limits = self._parse_limits(urdf_path)
        self._pos = {}
        for name, lim in self._limits.items():
            lo, hi = lim["lower"], lim["upper"]
            self._pos[name] = 0.0 if lo <= 0.0 <= hi else lo

        self._spin_dir = 0
        self._spin_rad_s = 0.0
        self._spin_max = 6.0
        self._time_scale = float(time_scale) if time_scale and float(time_scale) > 0 else 1.0

        self._last_time = time.time()
        self._last_pub = 0.0
        self._pub_rate = 30.0

    def _parse_limits(self, path):
        with open(path, "r", encoding="utf-8") as f:
            root = ET.fromstring(f.read())
        limits = {}
        for j in root.findall("joint"):
            tp = j.get("type", "")
            if tp not in ("revolute", "continuous", "prismatic"):
                continue
            nm = j.get("name")
            if not nm:
                continue
            lim = j.find("limit")
            if lim is None:
                lo, hi = -math.pi, math.pi
            else:
                lo = float(lim.get("lower", "0"))
                hi = float(lim.get("upper", "0"))
            limits[nm] = {"lower": lo, "upper": hi, "type": tp}
        return limits

    def set_joint(self, name, rad):
        if name not in self._pos:
            return
        lo, hi = self._limits[name]["lower"], self._limits[name]["upper"]
        v = float(rad)
        self._pos[name] = max(lo, min(hi, v)) if lo != 0.0 or hi != 0.0 else v

    def step_joint(self, name, delta_rad):
        if name in self._pos:
            self.set_joint(name, self._pos[name] + float(delta_rad))

    def set_spin(self, direction, percent):
        self._spin_dir = int(direction)
        self._spin_rad_s = (abs(int(percent)) / 100.0) * self._spin_max

    def soft_stop(self):
        self._spin_dir = 0
        self._spin_rad_s = 0.0

    def set_time_scale(self, time_scale: float):
        self._time_scale = float(time_scale) if time_scale and float(time_scale) > 0 else 1.0

    def tick(self):
        now = time.time()
        dt = (now - self._last_time) / self._time_scale
        self._last_time = now

        j4 = JOINT_MAP["spin"]
        if self._spin_dir != 0 and j4 in self._pos:
            self._pos[j4] += self._spin_rad_s * dt * self._spin_dir

        if now - self._last_pub >= 1.0 / self._pub_rate:
            self._publish()
            self._last_pub = now

    def _publish(self):
        msg = JointState()
        msg.header.stamp = self._node.get_clock().now().to_msg()
        msg.name = list(self._pos.keys())
        msg.position = list(self._pos.values())
        self._pub.publish(msg)

    def close(self):
        try:
            self._node.destroy_node()
        except Exception:
            pass
        try:
            if rclpy.ok():
                rclpy.shutdown()
        except Exception:
            pass


# ================================================================
#  GUI 主窗口
# ================================================================
class SimRemoteGUI:
    def __init__(self, root, urdf_path: str, topic: str):
        self.root = root
        self.root.title("机械臂仿真遥控器")
        self.root.geometry("1000x780")
        self.root.minsize(900, 680)
        self.root.configure(bg="#0f172a")

        self.urdf_path = urdf_path
        self.log_q = queue.Queue()
        self.worker_running = True

        # 轴状态
        self._lock = threading.Lock()
        self._axes = {
            "base":  {"dir": 0, "last": 0.0},
            "big":   {"dir": 0, "last": 0.0},
            "small": {"dir": 0, "last": 0.0},
            "wrist": {"dir": 0, "last": 0.0},
            "sync":  {"dir": 0, "last": 0.0},
            "spin":  {"dir": 0, "last_sent": 0},
        }

        # 参数
        self.base_deg = tk.DoubleVar(value=DEFAULT_BASE_DEG)
        self.arm_deg = tk.DoubleVar(value=DEFAULT_ARM_DEG)
        self.wrist_deg = tk.DoubleVar(value=DEFAULT_WRIST_DEG)
        self.spin_pct = tk.IntVar(value=DEFAULT_SPIN_PERCENT)
        self.time_scale = tk.DoubleVar(value=DEFAULT_TIME_SCALE)
        self.status_var = tk.StringVar(value="初始化中...")

        # 日志
        self._log_path = None
        self._log_file = None
        self._init_log()

        self.sim = SimJointPublisher(urdf_path, topic=topic, time_scale=self.time_scale.get())
        self.status_var.set("仿真已就绪")
        self.log("仿真模式已启动")

        self._build_ui()
        self._bind_keys()

        self.worker = threading.Thread(target=self._control_loop, daemon=True)
        self.worker.start()
        self.root.after(50, self._poll_logs)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------- 日志 ----------
    def _init_log(self):
        logs_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "logs")
        try:
            os.makedirs(logs_dir, exist_ok=True)
        except Exception:
            logs_dir = "/tmp"
        ts = time.strftime("%Y%m%d_%H%M%S")
        self._log_path = os.path.join(logs_dir, f"sim_remote_{ts}.log")
        self._log_file = open(self._log_path, "w", encoding="utf-8", buffering=1)

    def log(self, msg):
        line = str(msg)
        print(line, flush=True)
        if self._log_file:
            self._log_file.write(line + "\n")
        self.log_q.put(line)

    def _poll_logs(self):
        while not self.log_q.empty():
            try:
                line = self.log_q.get_nowait()
            except queue.Empty:
                break
            try:
                self.log_text.configure(state="normal")
                self.log_text.insert("end", line + "\n")
                self.log_text.see("end")
                self.log_text.configure(state="disabled")
            except Exception:
                pass
        self.root.after(50, self._poll_logs)

    # ---------- UI 构建 ----------
    def _build_ui(self):
        main = tk.Frame(self.root, bg="#0f172a")
        main.pack(fill="both", expand=True, padx=18, pady=18)

        # 标题
        tk.Label(main, text="机械臂仿真遥控器",
                 bg="#0f172a", fg="#f8fafc", font=("Arial", 22, "bold")).pack(anchor="w")

        # 状态栏
        status_frame = tk.Frame(main, bg="#1e293b", padx=14, pady=8)
        status_frame.pack(fill="x", pady=(10, 8))
        tk.Label(status_frame, text="状态  ", bg="#1e293b", fg="#94a3b8",
                 font=("Arial", 11)).pack(side="left")
        tk.Label(status_frame, textvariable=self.status_var, bg="#1e293b", fg="#34d399",
                 font=("Arial", 11, "bold")).pack(side="left")

        # 控制 + 参数 横排
        row = tk.Frame(main, bg="#0f172a")
        row.pack(fill="both", expand=True, pady=(0, 8))

        self._build_control_panel(row)
        self._build_param_panel(row)

        # 日志
        self._build_log_panel(main)

    def _card(self, parent, **kw):
        return tk.LabelFrame(parent, bg="#1e293b", fg="#e2e8f0",
                             font=("Arial", 12, "bold"), padx=14, pady=12, bd=0, **kw)

    # ---------- 控制面板 ----------
    def _build_control_panel(self, parent):
        card = self._card(parent, text="轴控制", width=420, height=420)
        card.pack(side="left", fill="both", expand=True, padx=(0, 8))
        card.pack_propagate(False)

        inner = tk.Frame(card, bg="#1e293b")
        inner.pack(fill="both", expand=True)

        # 底座
        self._section(inner, "底座")
        self._cross(inner, "左转", "右转", "base")

        # 大臂 / 小臂
        self._section(inner, "大臂 / 小臂")
        self._vert4(inner, "大臂上抬", "大臂下压", "小臂上抬", "小臂下压",
                    ["big", +1], ["big", -1], ["small", +1], ["small", -1],
                    ["#0f766e", "#115e59", "#047857", "#065f46"])

        # 手腕 / 自旋
        self._section(inner, "手腕 / 自旋（关节4）")
        self._vert4(inner, "手腕上抬", "手腕下压", "自旋正转", "自旋反转",
                    ["wrist", +1], ["wrist", -1], ["spin", +1], ["spin", -1],
                    ["#7c3aed", "#6d28d9", "#ea580c", "#c2410c"])

        # 同步
        self._section(inner, "同步（大臂+小臂）")
        sync_row = tk.Frame(inner, bg="#1e293b")
        sync_row.pack(fill="x", pady=(2, 0))
        self._hold_btn(sync_row, "同步上抬", "sync", +1, "#1d4ed8").pack(
            side="left", fill="x", expand=True, padx=(0, 6))
        self._hold_btn(sync_row, "同步下压", "sync", -1, "#1e40af").pack(
            side="left", fill="x", expand=True, padx=(6, 0))

    # ---------- 参数面板 ----------
    def _build_param_panel(self, parent):
        card = self._card(parent, text="参数", width=220, height=420)
        card.pack(side="left", fill="y", padx=(8, 0))
        card.pack_propagate(False)

        inner = tk.Frame(card, bg="#1e293b")
        inner.pack(fill="both", expand=True)

        self._slider(inner, "底座步距 (°)", self.base_deg, 0.5, 15.0, 0.5)
        self._slider(inner, "臂部步距 (°)", self.arm_deg, 0.5, 10.0, 0.5)
        self._slider(inner, "手腕步距 (°)", self.wrist_deg, 1, 15, 1)
        self._slider(inner, "自旋速度 (%)", self.spin_pct, 5, 100, 5)
        self._slider(inner, "仿真速度倍率 (x)", self.time_scale, 1, 50, 1)

        # 辅助按钮
        btn_frame = tk.Frame(inner, bg="#1e293b")
        btn_frame.pack(fill="x", pady=(20, 0))

        self._action_btn(btn_frame, "停止自旋", self._stop_spin, "#92400e").pack(fill="x", pady=3)
        self._action_btn(btn_frame, "手腕回中", self._center_wrist, "#4338ca").pack(fill="x", pady=3)
        self._action_btn(btn_frame, "急停", self._emergency_stop, "#b91c1c", h=2).pack(fill="x", pady=(12, 0))

        tk.Label(inner, text="提示: 鼠标按住按钮持续运动\n键盘: Q/A W/S E/D R/F U/J Z/C\nSpace 急停",
                 bg="#0f172a", fg="#94a3b8", font=("Arial", 9),
                 justify="left", anchor="w", padx=10, pady=10).pack(fill="x", pady=(14, 0))

    # ---------- 日志面板 ----------
    def _build_log_panel(self, parent):
        card = self._card(parent, text="日志")
        card.pack(fill="both", expand=True)

        self.log_text = tk.Text(card, height=10, bg="#020617", fg="#dbeafe",
                                insertbackground="#dbeafe", relief="flat",
                                font=("Consolas", 10), padx=10, pady=10)
        self.log_text.pack(fill="both", expand=True, pady=(4, 0))
        self.log_text.configure(state="disabled")

    # ---------- 小组件 ----------
    def _section(self, parent, text):
        tk.Label(parent, text=text, bg="#1e293b", fg="#cbd5e1",
                 font=("Arial", 11, "bold"), anchor="w").pack(fill="x", pady=(8, 2))

    def _cross(self, parent, left_label, right_label, axis):
        row = tk.Frame(parent, bg="#1e293b")
        row.pack(fill="x", pady=(2, 6))
        self._hold_btn(row, left_label, axis, +1, "#0369a1").pack(
            side="left", fill="x", expand=True, padx=(0, 6))
        self._hold_btn(row, right_label, axis, -1, "#0284c7").pack(
            side="left", fill="x", expand=True, padx=(6, 0))

    def _vert4(self, parent, t1, t2, t3, t4, a1, a2, a3, a4, colors):
        row = tk.Frame(parent, bg="#1e293b")
        row.pack(fill="x", pady=(2, 6))
        left = tk.Frame(row, bg="#1e293b")
        left.pack(side="left", fill="x", expand=True, padx=(0, 6))
        right = tk.Frame(row, bg="#1e293b")
        right.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self._hold_btn(left, t1, a1[0], a1[1], colors[0]).pack(fill="x", pady=2)
        self._hold_btn(left, t2, a2[0], a2[1], colors[1]).pack(fill="x", pady=2)
        self._hold_btn(right, t3, a3[0], a3[1], colors[2]).pack(fill="x", pady=2)
        self._hold_btn(right, t4, a4[0], a4[1], colors[3]).pack(fill="x", pady=2)

    def _hold_btn(self, parent, text, axis, direction, color):
        btn = tk.Button(parent, text=text, bg=color, fg="white",
                        activebackground=color, activeforeground="white",
                        relief="flat", bd=0, font=("Arial", 12, "bold"),
                        cursor="hand2", padx=6, pady=6)
        btn.bind("<ButtonPress-1>", lambda _e, a=axis, d=direction: self._press(a, d))
        btn.bind("<ButtonRelease-1>", lambda _e, a=axis: self._release(a))
        btn.bind("<Leave>", lambda _e, a=axis: self._release(a))
        return btn

    def _action_btn(self, parent, text, cmd, color, h=1):
        return tk.Button(parent, text=text, command=cmd, bg=color, fg="white",
                         activebackground=color, activeforeground="white",
                         relief="flat", bd=0, font=("Arial", 11, "bold"),
                         cursor="hand2", padx=10, pady=4 * h)

    def _slider(self, parent, label, var, lo, hi, res):
        frm = tk.Frame(parent, bg="#1e293b")
        frm.pack(fill="x", pady=(10, 0))
        tk.Label(frm, text=label, bg="#1e293b", fg="#e2e8f0", anchor="w").pack(fill="x")
        tk.Scale(frm, variable=var, from_=lo, to=hi, orient="horizontal",
                 resolution=res, bg="#1e293b", fg="#f8fafc",
                 troughcolor="#0f172a", highlightthickness=0, length=180).pack(fill="x")

    # ---------- 键盘绑定 ----------
    def _bind_keys(self):
        kb = {
            "q": ("base", +1), "a": ("base", -1),
            "w": ("big", +1),  "s": ("big", -1),
            "e": ("small", +1), "d": ("small", -1),
            "r": ("wrist", +1), "f": ("wrist", -1),
            "u": ("spin", +1),  "j": ("spin", -1),
            "z": ("sync", +1),  "c": ("sync", -1),
        }
        for k, (ax, d) in kb.items():
            self.root.bind_all(f"<KeyPress-{k}>", lambda _e, a=ax, dd=d: self._press(a, dd))
            self.root.bind_all(f"<KeyRelease-{k}>", lambda _e, a=ax: self._release(a))
        self.root.bind_all("<KeyPress-space>", lambda _e: self._emergency_stop())
        self.root.bind_all("<KeyPress-k>", lambda _e: self._stop_spin())

    # ---------- 轴状态控制 ----------
    def _press(self, axis, direction):
        with self._lock:
            self._axes[axis]["dir"] = direction

    def _release(self, axis):
        with self._lock:
            self._axes[axis]["dir"] = 0

    def _stop_spin(self):
        with self._lock:
            self._axes["spin"]["dir"] = 0
        self.sim.set_spin(0, 0)
        self.log("已停止关节4自旋")

    def _center_wrist(self):
        with self._lock:
            self._axes["wrist"]["dir"] = 0
        j = JOINT_MAP["wrist"]
        self.sim.set_joint(j, 0.0)
        self.log("手腕已回中")

    def _emergency_stop(self):
        with self._lock:
            for a in self._axes:
                self._axes[a]["dir"] = 0
        self.sim.soft_stop()
        self.log("急停")

    # ---------- 控制循环 ----------
    def _control_loop(self):
        while self.worker_running:
            now = time.time()
            with self._lock:
                base = dict(self._axes["base"])
                big = dict(self._axes["big"])
                small = dict(self._axes["small"])
                wrist = dict(self._axes["wrist"])
                sync = dict(self._axes["sync"])
                spin = dict(self._axes["spin"])

            base_deg = self.base_deg.get()
            arm_deg = self.arm_deg.get()
            wrist_deg = self.wrist_deg.get()
            spin_pct = self.spin_pct.get()
            interval = DEFAULT_REPEAT_S * (self.time_scale.get() if self.time_scale.get() > 0 else 1.0)
            self.sim.set_time_scale(self.time_scale.get())

            try:
                if sync["dir"] != 0:
                    if now - sync["last"] >= interval:
                        self.sim.step_joint(JOINT_MAP["big"], math.radians(arm_deg * sync["dir"]))
                        self.sim.step_joint(JOINT_MAP["small"], -math.radians(arm_deg * sync["dir"]))
                        with self._lock:
                            self._axes["sync"]["last"] = now
                else:
                    if base["dir"] != 0 and now - base["last"] >= interval:
                        self.sim.step_joint(JOINT_MAP["base"], math.radians(base_deg * base["dir"]))
                        with self._lock:
                            self._axes["base"]["last"] = now
                    if big["dir"] != 0 and now - big["last"] >= interval:
                        self.sim.step_joint(JOINT_MAP["big"], math.radians(arm_deg * big["dir"]))
                        with self._lock:
                            self._axes["big"]["last"] = now
                    if small["dir"] != 0 and now - small["last"] >= interval:
                        self.sim.step_joint(JOINT_MAP["small"], -math.radians(arm_deg * small["dir"]))
                        with self._lock:
                            self._axes["small"]["last"] = now

                if wrist["dir"] != 0 and now - wrist["last"] >= interval:
                    self.sim.step_joint(JOINT_MAP["wrist"], math.radians(wrist_deg * wrist["dir"]))
                    with self._lock:
                        self._axes["wrist"]["last"] = now

                target = spin["dir"]
                if target != spin["last_sent"]:
                    self.sim.set_spin(target, spin_pct)
                    with self._lock:
                        self._axes["spin"]["last_sent"] = target

                self.sim.tick()
            except Exception as exc:
                self.log(f"控制异常: {exc}")
                self._emergency_stop()

            time.sleep(DEFAULT_LOOP_S)

    def _on_close(self):
        self.worker_running = False
        self._emergency_stop()
        if self.sim:
            self.sim.close()
        if self._log_file:
            self._log_file.close()
        self.root.destroy()


# ================================================================
#  入口
# ================================================================
def main():
    # 尝试从 jixiebi 包找 URDF
    try:
        from ament_index_python.packages import get_package_share_directory
        default_urdf = os.path.join(
            get_package_share_directory("jixiebi"),
            "urdf", "装配体1.SLDASM.urdf")
    except Exception:
        default_urdf = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..", "urdf", "装配体1.SLDASM.urdf")

    parser = argparse.ArgumentParser(description="机械臂仿真遥控器（纯窗口模式）")
    parser.add_argument("--urdf-path", default=default_urdf)
    parser.add_argument("--topic", default="cmd_joint_states")
    args = parser.parse_args()

    if not os.path.exists(args.urdf_path):
        print(f"URDF 文件不存在: {args.urdf_path}")
        print("请通过 --urdf-path 指定正确的 URDF 路径")
        return

    root = tk.Tk()
    SimRemoteGUI(root, urdf_path=args.urdf_path, topic=args.topic)
    root.mainloop()


if __name__ == "__main__":
    main()
