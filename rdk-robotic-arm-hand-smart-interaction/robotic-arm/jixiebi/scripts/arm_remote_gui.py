import os
import glob
import time
import queue
import threading
import math
import argparse
import tkinter as tk
from tkinter import ttk, messagebox

import action_group as ag


DEFAULT_REMOTE_BASE_DEG = 6.0
DEFAULT_REMOTE_ARM_DEG = 3.0
DEFAULT_REMOTE_SERVO_DEG = 5
DEFAULT_REMOTE_BASE_RPM = 200
DEFAULT_REMOTE_ARM_RPM = 300
DEFAULT_REMOTE_SPIN_SPEED = 30

DEFAULT_REMOTE_BASE_REPEAT_S = 0.08
DEFAULT_REMOTE_ARM_REPEAT_S = 0.08
DEFAULT_REMOTE_SERVO_REPEAT_S = 0.08
DEFAULT_REMOTE_LOOP_SLEEP_S = 0.02
DEFAULT_SIM_TIME_SCALE = 60.0


def list_serial_ports():
    ports = []
    try:
        ports.extend(glob.glob("/dev/ttyACM*"))
        ports.extend(glob.glob("/dev/ttyUSB*"))
    except Exception:
        pass

    try:
        import serial.tools.list_ports

        for item in serial.tools.list_ports.comports():
            if item.device not in ports:
                ports.append(item.device)
    except Exception:
        pass

    if ag.PORT and ag.PORT not in ports:
        ports.insert(0, ag.PORT)
    return ports


class GuiLogger:
    def __init__(self, sink):
        self._sink = sink
        os.makedirs("logs", exist_ok=True)
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        self._path = os.path.join("logs", f"arm_gui_{timestamp}.log")
        self._file = open(self._path, "w", encoding="utf-8", buffering=1)

    def log(self, msg: str):
        line = str(msg)
        print(line, flush=True)
        self._file.write(line + "\n")
        self._sink(line)

    def close(self):
        try:
            self._file.close()
        except Exception:
            pass


class ArmRemoteGUI:
    def __init__(self, root, mode: str, urdf_path: str):
        self.root = root
        self.root.title("Yahboom 机械臂遥控器")
        self.root.geometry("1380x880")
        self.root.minsize(980, 680)
        self.root.configure(bg="#111827")

        self.mode = str(mode or "serial").strip().lower()
        self.urdf_path = urdf_path

        self.log_queue = queue.Queue()
        self.logger = GuiLogger(self.log_queue.put)
        ag.Logger._instance = self.logger

        self.controller = None
        self.sim_publisher = None
        self.controller_lock = threading.Lock()
        self.state_lock = threading.Lock()
        self.worker_running = True
        self.axis_state = {
            "base": {"dir": 0, "last": 0.0},
            "big_arm": {"dir": 0, "last": 0.0},
            "small_arm": {"dir": 0, "last": 0.0},
            "wrist": {"dir": 0, "last": 0.0},
            "sync_arm": {"dir": 0, "last": 0.0},
            "spin": {"dir": 0, "last_sent": 0},
        }

        self.base_deg = float(getattr(ag, "REMOTE_BASE_DEG", DEFAULT_REMOTE_BASE_DEG))
        self.arm_deg = float(getattr(ag, "REMOTE_ARM_DEG", DEFAULT_REMOTE_ARM_DEG))
        self.servo_deg = int(getattr(ag, "REMOTE_SERVO_DEG", DEFAULT_REMOTE_SERVO_DEG))
        self.base_rpm = int(getattr(ag, "REMOTE_BASE_RPM", DEFAULT_REMOTE_BASE_RPM))
        self.arm_rpm = int(getattr(ag, "REMOTE_ARM_RPM", DEFAULT_REMOTE_ARM_RPM))
        self.spin_speed = int(getattr(ag, "REMOTE_SPIN_SPEED", DEFAULT_REMOTE_SPIN_SPEED))

        self.base_repeat_s = float(getattr(ag, "REMOTE_BASE_REPEAT_S", DEFAULT_REMOTE_BASE_REPEAT_S))
        self.arm_repeat_s = float(getattr(ag, "REMOTE_ARM_REPEAT_S", DEFAULT_REMOTE_ARM_REPEAT_S))
        self.servo_repeat_s = float(getattr(ag, "REMOTE_SERVO_REPEAT_S", DEFAULT_REMOTE_SERVO_REPEAT_S))
        self.loop_sleep_s = float(getattr(ag, "REMOTE_LOOP_SLEEP_S", DEFAULT_REMOTE_LOOP_SLEEP_S))

        self.port_var = tk.StringVar(value=getattr(ag, "PORT", "") or "")
        self.status_var = tk.StringVar(value="未连接")
        self.tip_var = tk.StringVar(value="提示: 关节4自旋实际下位机命令是 `SU 2`；仿真模式会发布 /joint_states")
        self.base_deg_var = tk.DoubleVar(value=self.base_deg)
        self.arm_deg_var = tk.DoubleVar(value=self.arm_deg)
        self.servo_deg_var = tk.DoubleVar(value=self.servo_deg)
        self.base_rpm_var = tk.IntVar(value=self.base_rpm)
        self.arm_rpm_var = tk.IntVar(value=self.arm_rpm)
        self.spin_speed_var = tk.IntVar(value=self.spin_speed)
        self.sim_time_scale = float(getattr(ag, "SIM_TIME_SCALE", DEFAULT_SIM_TIME_SCALE))
        self.sim_time_scale_var = tk.DoubleVar(value=self.sim_time_scale)

        self._build_styles()
        self._build_ui()
        self._bind_keys()
        self._refresh_ports()

        self.worker = threading.Thread(target=self._control_loop, daemon=True)
        self.worker.start()

        self.root.after(50, self._poll_logs)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        if self.mode == "sim":
            self.root.after(0, self._connect_sim)

    def _build_styles(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass

        style.configure("Dark.TFrame", background="#111827")
        style.configure("Title.TLabel", background="#111827", foreground="#f8fafc", font=("Arial", 22, "bold"))
        style.configure("Hero.TLabel", background="#111827", foreground="#94a3b8", font=("Arial", 10))
        style.configure("SubTitle.TLabel", background="#172033", foreground="#f8fafc", font=("Arial", 12, "bold"))
        style.configure("Text.TLabel", background="#172033", foreground="#cbd5e1", font=("Arial", 10))
        style.configure("StatusOk.TLabel", background="#172033", foreground="#34d399", font=("Arial", 11, "bold"))
        style.configure("StatusBad.TLabel", background="#172033", foreground="#f87171", font=("Arial", 11, "bold"))
        style.configure("Dark.TCombobox", fieldbackground="#0b1220", background="#0b1220", foreground="#f8fafc")

    def _build_ui(self):
        outer = tk.Frame(self.root, bg="#111827", padx=18, pady=16)
        outer.pack(fill="both", expand=True)

        header = tk.Frame(outer, bg="#111827")
        header.pack(fill="x", pady=(0, 12))
        ttk.Label(header, text="机械臂遥控器", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="支持实体机械臂与仿真联动，窗口支持分栏拖拽缩放，长按按钮连续运动。",
            style="Hero.TLabel",
        ).pack(anchor="w", pady=(4, 0))

        main_split = tk.PanedWindow(
            outer,
            orient="vertical",
            sashwidth=8,
            sashrelief="flat",
            bg="#111827",
            bd=0,
        )
        main_split.pack(fill="both", expand=True)

        top_split = tk.PanedWindow(
            main_split,
            orient="horizontal",
            sashwidth=8,
            sashrelief="flat",
            bg="#111827",
            bd=0,
        )
        mid_split = tk.PanedWindow(
            main_split,
            orient="horizontal",
            sashwidth=8,
            sashrelief="flat",
            bg="#111827",
            bd=0,
        )

        conn_card = self._build_connection_card(top_split)
        param_card = self._build_param_card(top_split)
        motion_card = self._build_motion_card(mid_split)
        aux_card = self._build_aux_card(mid_split)
        log_card = self._build_log_card(main_split)

        top_split.add(conn_card, minsize=360)
        top_split.add(param_card, minsize=320)
        mid_split.add(motion_card, minsize=560)
        mid_split.add(aux_card, minsize=260)

        main_split.add(top_split, minsize=200, height=230)
        main_split.add(mid_split, minsize=320, height=380)
        main_split.add(log_card, minsize=170, height=240)

    def _card(self, parent):
        frame = tk.Frame(
            parent,
            bg="#172033",
            padx=16,
            pady=14,
            highlightbackground="#25314a",
            highlightthickness=1,
            bd=0,
        )
        return frame

    def _build_connection_card(self, parent):
        card = self._card(parent)
        ttk.Label(card, text="连接", style="SubTitle.TLabel").grid(row=0, column=0, sticky="w")

        ttk.Label(card, text="串口", style="Text.TLabel").grid(row=1, column=0, sticky="w", pady=(12, 6))
        self.port_combo = ttk.Combobox(card, textvariable=self.port_var, style="Dark.TCombobox", width=20)
        self.port_combo.grid(row=1, column=1, sticky="ew", pady=(12, 6))

        refresh_btn = self._make_action_button(card, "刷新串口", self._refresh_ports, "#334155")
        refresh_btn.grid(row=1, column=2, padx=(8, 0), pady=(12, 6), sticky="ew")

        connect_btn = self._make_action_button(card, "连接", self._connect, "#2563eb")
        connect_btn.grid(row=2, column=1, sticky="ew", pady=6)

        disconnect_btn = self._make_action_button(card, "断开", self._disconnect, "#475569")
        disconnect_btn.grid(row=2, column=2, padx=(8, 0), pady=6, sticky="ew")

        ttk.Label(card, text="状态", style="Text.TLabel").grid(row=3, column=0, sticky="w", pady=(10, 0))
        self.status_label = ttk.Label(card, textvariable=self.status_var, style="StatusBad.TLabel")
        self.status_label.grid(row=3, column=1, columnspan=2, sticky="w", pady=(10, 0))

        tip = ttk.Label(card, textvariable=self.tip_var, style="Text.TLabel", wraplength=450, justify="left")
        tip.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(12, 0))

        card.columnconfigure(1, weight=1)
        card.columnconfigure(2, weight=1)
        return card

    def _build_param_card(self, parent):
        card = self._card(parent)
        ttk.Label(card, text="参数", style="SubTitle.TLabel").pack(anchor="w")

        self._make_slider(card, "底座步距 (°)", self.base_deg_var, 1, 15, self._update_base_deg)
        self._make_slider(card, "大/小臂步距 (°)", self.arm_deg_var, 1, 10, self._update_arm_deg)
        self._make_slider(card, "手腕步距 (°)", self.servo_deg_var, 1, 15, self._update_servo_deg)
        self._make_slider(card, "底座速度 (step/s)", self.base_rpm_var, 80, 400, self._update_base_rpm)
        self._make_slider(card, "臂部速度 (step/s)", self.arm_rpm_var, 100, 600, self._update_arm_rpm)
        self._make_slider(card, "自旋速度 (%)", self.spin_speed_var, 5, 100, self._update_spin_speed)
        self._make_slider(card, "仿真速度倍率 (x)", self.sim_time_scale_var, 1, 50, self._update_sim_time_scale)

        note = ttk.Label(
            card,
            text="界面按钮支持鼠标长按；也支持键盘长按。\n键位: Q/A 底座, W/S 大臂, E/D 小臂, R/F 手腕, U/J 自旋, Z/C 同步, Space 急停。",
            style="Text.TLabel",
            wraplength=430,
            justify="left",
        )
        note.pack(anchor="w", pady=(8, 0))
        return card

    def _build_motion_card(self, parent):
        card = self._card(parent)
        ttk.Label(card, text="主控区", style="SubTitle.TLabel").pack(anchor="w")

        content = tk.Frame(card, bg="#1f2937")
        content.pack(fill="both", expand=True, pady=(14, 0))

        left = tk.Frame(content, bg="#1f2937")
        left.pack(side="left", fill="both", expand=True, padx=(0, 12))
        right = tk.Frame(content, bg="#1f2937")
        right.pack(side="left", fill="both", expand=True, padx=(12, 0))

        self._section_label(left, "底座")
        self._build_cross_pad(left, ("左转", lambda: self._press_axis("base", +1), lambda: self._release_axis("base")),
                                   ("右转", lambda: self._press_axis("base", -1), lambda: self._release_axis("base")))

        self._section_label(left, "大臂 / 小臂")
        self._build_vertical_group(left, [
            ("大臂上抬", lambda: self._press_axis("big_arm", +1), lambda: self._release_axis("big_arm"), "#0f766e"),
            ("大臂下压", lambda: self._press_axis("big_arm", -1), lambda: self._release_axis("big_arm"), "#115e59"),
            ("小臂上抬", lambda: self._press_axis("small_arm", +1), lambda: self._release_axis("small_arm"), "#047857"),
            ("小臂下压", lambda: self._press_axis("small_arm", -1), lambda: self._release_axis("small_arm"), "#065f46"),
        ])

        self._section_label(right, "手腕 / 自旋")
        self._build_vertical_group(right, [
            ("手腕上抬", lambda: self._press_axis("wrist", +1), lambda: self._release_axis("wrist"), "#7c3aed"),
            ("手腕下压", lambda: self._press_axis("wrist", -1), lambda: self._release_axis("wrist"), "#6d28d9"),
            ("自旋正转", lambda: self._press_axis("spin", +1), lambda: self._release_axis("spin"), "#ea580c"),
            ("自旋反转", lambda: self._press_axis("spin", -1), lambda: self._release_axis("spin"), "#c2410c"),
        ])

        self._section_label(right, "同步控制")
        sync_box = tk.Frame(right, bg="#1f2937")
        sync_box.pack(fill="x", pady=(6, 0))
        self._make_hold_button(sync_box, "同步上抬", lambda: self._press_axis("sync_arm", +1), lambda: self._release_axis("sync_arm"), "#1d4ed8").pack(fill="x", pady=4)
        self._make_hold_button(sync_box, "同步下压", lambda: self._press_axis("sync_arm", -1), lambda: self._release_axis("sync_arm"), "#1e40af").pack(fill="x", pady=4)

        return card

    def _build_aux_card(self, parent):
        card = self._card(parent)
        ttk.Label(card, text="辅助控制", style="SubTitle.TLabel").pack(anchor="w")

        box = tk.Frame(card, bg="#1f2937")
        box.pack(fill="both", expand=True, pady=(14, 0))

        self._make_action_button(box, "停止自旋", self._stop_spin, "#92400e", width=18, height=2).pack(fill="x", pady=6)
        self._make_action_button(box, "软停止", self._soft_stop, "#4b5563", width=18, height=2).pack(fill="x", pady=6)
        self._make_action_button(box, "手腕回中 (50°)", self._center_wrist, "#4338ca", width=18, height=2).pack(fill="x", pady=6)
        self._make_action_button(box, "急停", self._emergency_stop, "#b91c1c", width=18, height=3).pack(fill="x", pady=(20, 6))

        help_text = (
            "说明:\n"
            "1. 鼠标按住按钮时会持续运动，松开即停。\n"
            "2. 360 自旋不是 `SA 4`，而是 `SU 2`。\n"
            "3. 同步按钮会走 `MM` 并行命令。\n"
            "4. 建议先低速测试方向。"
        )
        help_label = tk.Label(box, text=help_text, bg="#0f172a", fg="#cbd5e1", justify="left", anchor="nw", padx=12, pady=12)
        help_label.pack(fill="both", expand=True, pady=(18, 0))
        return card

    def _build_log_card(self, parent):
        card = self._card(parent)
        ttk.Label(card, text="运行日志", style="SubTitle.TLabel").pack(anchor="w")
        log_wrap = tk.Frame(card, bg="#172033")
        log_wrap.pack(fill="both", expand=True, pady=(12, 0))
        self.log_text = tk.Text(
            log_wrap,
            height=12,
            bg="#020617",
            fg="#dbeafe",
            insertbackground="#dbeafe",
            relief="flat",
            font=("Consolas", 10),
            padx=12,
            pady=12,
        )
        log_scroll = tk.Scrollbar(log_wrap, command=self.log_text.yview, bg="#0f172a", troughcolor="#0b1220")
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")
        self.log_text.configure(state="disabled")
        return card

    def _make_slider(self, parent, title, variable, from_, to, callback):
        wrapper = tk.Frame(parent, bg="#172033")
        wrapper.pack(fill="x", pady=(10, 0))
        label = tk.Label(wrapper, text=title, bg="#172033", fg="#e5e7eb", anchor="w", font=("Arial", 10, "bold"))
        label.pack(fill="x")
        scale = tk.Scale(
            wrapper,
            variable=variable,
            from_=from_,
            to=to,
            orient="horizontal",
            resolution=1,
            bg="#172033",
            fg="#f9fafb",
            troughcolor="#0b1220",
            highlightthickness=0,
            command=callback,
        )
        scale.pack(fill="x")

    def _section_label(self, parent, text):
        label = tk.Label(parent, text=text, bg="#172033", fg="#f9fafb", font=("Arial", 12, "bold"), anchor="w")
        label.pack(fill="x", pady=(8, 4))

    def _build_cross_pad(self, parent, left_spec, right_spec):
        box = tk.Frame(parent, bg="#1f2937")
        box.pack(fill="x", pady=(2, 10))
        self._make_hold_button(box, left_spec[0], left_spec[1], left_spec[2], "#0369a1", width=14, height=3).pack(side="left", expand=True, fill="x", padx=(0, 6))
        self._make_hold_button(box, right_spec[0], right_spec[1], right_spec[2], "#0284c7", width=14, height=3).pack(side="left", expand=True, fill="x", padx=(6, 0))

    def _build_vertical_group(self, parent, specs):
        box = tk.Frame(parent, bg="#1f2937")
        box.pack(fill="x", pady=(2, 10))
        for text, on_press, on_release, color in specs:
            self._make_hold_button(box, text, on_press, on_release, color).pack(fill="x", pady=4)

    def _make_hold_button(self, parent, text, on_press, on_release, bg, width=16, height=2):
        btn = tk.Button(
            parent,
            text=text,
            width=width,
            height=height,
            bg=bg,
            fg="white",
            activebackground=bg,
            activeforeground="white",
            relief="flat",
            bd=0,
            font=("Arial", 12, "bold"),
            cursor="hand2",
            padx=8,
            pady=6,
        )
        btn.bind("<ButtonPress-1>", lambda _e: on_press())
        btn.bind("<ButtonRelease-1>", lambda _e: on_release())
        btn.bind("<Leave>", lambda _e: on_release())
        return btn

    def _make_action_button(self, parent, text, command, bg, width=12, height=1):
        return tk.Button(
            parent,
            text=text,
            command=command,
            width=width,
            height=height,
            bg=bg,
            fg="white",
            activebackground=bg,
            activeforeground="white",
            relief="flat",
            bd=0,
            font=("Arial", 11, "bold"),
            cursor="hand2",
            padx=8,
            pady=4,
        )

    def _bind_keys(self):
        mapping = {
            "q": ("base", +1),
            "a": ("base", -1),
            "w": ("big_arm", +1),
            "s": ("big_arm", -1),
            "e": ("small_arm", +1),
            "d": ("small_arm", -1),
            "r": ("wrist", +1),
            "f": ("wrist", -1),
            "u": ("spin", +1),
            "j": ("spin", -1),
            "z": ("sync_arm", +1),
            "c": ("sync_arm", -1),
        }
        for key, (name, direction) in mapping.items():
            self.root.bind_all(f"<KeyPress-{key}>", lambda _e, n=name, d=direction: self._press_axis(n, d))
            self.root.bind_all(f"<KeyRelease-{key}>", lambda _e, n=name: self._release_axis(n))

        self.root.bind_all("<KeyPress-space>", lambda _e: self._emergency_stop())
        self.root.bind_all("<KeyPress-k>", lambda _e: self._stop_spin())

    def _poll_logs(self):
        while not self.log_queue.empty():
            try:
                line = self.log_queue.get_nowait()
            except queue.Empty:
                break
            self.log_text.configure(state="normal")
            self.log_text.insert("end", line + "\n")
            self.log_text.see("end")
            self.log_text.configure(state="disabled")
        self.root.after(50, self._poll_logs)

    def _update_base_deg(self, value):
        self.base_deg = float(value)

    def _update_arm_deg(self, value):
        self.arm_deg = float(value)

    def _update_servo_deg(self, value):
        self.servo_deg = int(float(value))

    def _update_base_rpm(self, value):
        self.base_rpm = int(float(value))

    def _update_arm_rpm(self, value):
        self.arm_rpm = int(float(value))

    def _update_spin_speed(self, value):
        self.spin_speed = int(float(value))

    def _update_sim_time_scale(self, value):
        self.sim_time_scale = float(value)
        if self.mode == "sim" and self.sim_publisher:
            try:
                self.sim_publisher.set_time_scale(self.sim_time_scale)
            except Exception:
                pass

    def _set_status(self, text, ok=False):
        self.status_var.set(text)
        self.status_label.configure(style="StatusOk.TLabel" if ok else "StatusBad.TLabel")

    def _refresh_ports(self):
        if self.mode == "sim":
            self.port_combo["values"] = []
            return
        ports = list_serial_ports()
        self.port_combo["values"] = ports
        if ports and not self.port_var.get():
            self.port_var.set(ports[0])

    def _connect(self):
        if self.mode == "sim":
            self._connect_sim()
            return
        port = self.port_var.get().strip()
        if not port:
            messagebox.showwarning("提示", "请先选择串口")
            return
        self._set_status("连接中...", ok=False)
        threading.Thread(target=self._connect_worker, args=(port,), daemon=True).start()

    def _connect_worker(self, port):
        try:
            ctrl = ag.ArmController(port=port, baud=ag.BAUD, enable_hotkeys=False, enable_ros=True)
            with self.controller_lock:
                old = self.controller
                self.controller = ctrl
            if old:
                try:
                    old.close()
                except Exception:
                    pass
            self.root.after(0, lambda: self._set_status(f"已连接: {port}", ok=True))
            ag.Logger.write(f"[GUI] 已连接 {port}")
        except Exception as exc:
            self.root.after(0, lambda: self._set_status("连接失败", ok=False))
            self.root.after(0, lambda: messagebox.showerror("连接失败", str(exc)))

    def _disconnect(self):
        if self.mode == "sim":
            self._disconnect_sim()
            return
        threading.Thread(target=self._disconnect_worker, daemon=True).start()

    def _disconnect_worker(self, update_ui=True):
        self._clear_states()
        with self.controller_lock:
            ctrl = self.controller
            self.controller = None
        if ctrl:
            try:
                ctrl.j4_spin_nowait(0)
            except Exception:
                pass
            try:
                ctrl.close()
            except Exception:
                pass
        if update_ui:
            self.root.after(0, lambda: self._set_status("未连接", ok=False))
        ag.Logger.write("[GUI] 已断开")

    def _connect_sim(self):
        if self.sim_publisher:
            self._set_status("仿真已连接", ok=True)
            return

        try:
            self.sim_publisher = SimJointPublisher(urdf_path=self.urdf_path, time_scale=self.sim_time_scale)
            self._set_status("仿真已连接", ok=True)
            ag.Logger.write("[GUI] 仿真模式已就绪")
        except Exception as exc:
            self.sim_publisher = None
            self._set_status("仿真连接失败", ok=False)
            messagebox.showerror("仿真连接失败", str(exc))

    def _disconnect_sim(self):
        self._clear_states()
        sim = self.sim_publisher
        self.sim_publisher = None
        if sim:
            try:
                sim.close()
            except Exception:
                pass
        self._set_status("未连接", ok=False)
        ag.Logger.write("[GUI] 已断开仿真")

    def _get_controller(self):
        with self.controller_lock:
            return self.controller

    def _clear_states(self):
        with self.state_lock:
            for name in ("base", "big_arm", "small_arm", "wrist", "sync_arm"):
                self.axis_state[name]["dir"] = 0
            self.axis_state["spin"]["dir"] = 0

    def _press_axis(self, name, direction):
        if self.mode != "sim" and not self._get_controller():
            self._set_status("未连接，无法控制", ok=False)
            return
        with self.state_lock:
            self.axis_state[name]["dir"] = direction

    def _release_axis(self, name):
        with self.state_lock:
            self.axis_state[name]["dir"] = 0

    def _move_motor_deg(self, ctrl, motor_id, deg, rpm):
        steps = ag._motor_deg_to_steps(motor_id, 1 if deg >= 0 else -1, abs(deg))
        ctrl.motor_nowait(motor_id, steps, rpm)

    def _move_sync_arms(self, ctrl, direction):
        big_steps = ag._motor_deg_to_steps(3, 1 if direction >= 0 else -1, abs(self.arm_deg))
        small_steps = ag._motor_deg_to_steps(2, 1 if direction >= 0 else -1, abs(self.arm_deg))
        ctrl.motors_parallel_nowait((3, big_steps, self.arm_rpm), (2, small_steps, self.arm_rpm))

    def _control_loop(self):
        while self.worker_running:
            ctrl = None
            sim = None
            if self.mode == "sim":
                sim = self.sim_publisher
                if not sim:
                    time.sleep(0.03)
                    continue
            else:
                ctrl = self._get_controller()
                if not ctrl:
                    time.sleep(0.03)
                    continue

            now = time.time()
            with self.state_lock:
                base = dict(self.axis_state["base"])
                big_arm = dict(self.axis_state["big_arm"])
                small_arm = dict(self.axis_state["small_arm"])
                wrist = dict(self.axis_state["wrist"])
                sync_arm = dict(self.axis_state["sync_arm"])
                spin = dict(self.axis_state["spin"])

            try:
                base_interval = self.base_repeat_s
                arm_interval = self.arm_repeat_s
                servo_interval = self.servo_repeat_s
                if sim:
                    scale = float(self.sim_time_scale) if self.sim_time_scale > 0 else 1.0
                    steps_per_rev_base = float(getattr(ag, "STEPS_PER_REV_BASE", 3200))
                    steps_per_rev_arm = float(getattr(ag, "STEPS_PER_REV_ARM", 85760))
                    base_steps = abs(ag._motor_deg_to_steps(1, 1, abs(self.base_deg)))
                    arm_steps = abs(ag._motor_deg_to_steps(3, 1, abs(self.arm_deg)))
                    base_move_s = base_steps / max(1.0, float(self.base_rpm))
                    arm_move_s = arm_steps / max(1.0, float(self.arm_rpm))
                    base_interval = max(self.base_repeat_s, base_move_s * scale)
                    arm_interval = max(self.arm_repeat_s, arm_move_s * scale)
                    servo_interval = self.servo_repeat_s * scale

                if sync_arm["dir"] != 0:
                    if now - sync_arm["last"] >= arm_interval:
                        if sim:
                            sim.step_joint("j2", math.radians(self.arm_deg * sync_arm["dir"]))
                            sim.step_joint("j3", -math.radians(self.arm_deg * sync_arm["dir"]))
                        else:
                            self._move_sync_arms(ctrl, sync_arm["dir"])
                        with self.state_lock:
                            self.axis_state["sync_arm"]["last"] = now
                else:
                    if base["dir"] != 0 and now - base["last"] >= base_interval:
                        if sim:
                            sim.step_joint("j1", math.radians(self.base_deg * base["dir"]))
                        else:
                            self._move_motor_deg(ctrl, 1, self.base_deg * base["dir"], self.base_rpm)
                        with self.state_lock:
                            self.axis_state["base"]["last"] = now

                    if big_arm["dir"] != 0 and now - big_arm["last"] >= arm_interval:
                        if sim:
                            sim.step_joint("j2", math.radians(self.arm_deg * big_arm["dir"]))
                        else:
                            self._move_motor_deg(ctrl, 3, self.arm_deg * big_arm["dir"], self.arm_rpm)
                        with self.state_lock:
                            self.axis_state["big_arm"]["last"] = now

                    if small_arm["dir"] != 0 and now - small_arm["last"] >= arm_interval:
                        if sim:
                            sim.step_joint("j3", -math.radians(self.arm_deg * small_arm["dir"]))
                        else:
                            self._move_motor_deg(ctrl, 2, self.arm_deg * small_arm["dir"], self.arm_rpm)
                        with self.state_lock:
                            self.axis_state["small_arm"]["last"] = now

                if wrist["dir"] != 0 and now - wrist["last"] >= servo_interval:
                    if sim:
                        sim.step_joint("j5", math.radians(self.servo_deg * wrist["dir"]))
                    else:
                        ctrl.servo_angle_delta_nowait(4, self.servo_deg * wrist["dir"])
                    with self.state_lock:
                        self.axis_state["wrist"]["last"] = now

                target_spin = spin["dir"]
                if target_spin != spin["last_sent"]:
                    if sim:
                        sim.set_spin(target_spin, self.spin_speed)
                    else:
                        ctrl.j4_spin_nowait(target_spin * self.spin_speed if target_spin else 0)
                    with self.state_lock:
                        self.axis_state["spin"]["last_sent"] = target_spin
            except Exception as exc:
                ag.Logger.write(f"[GUI] 控制异常: {exc}")
                self._clear_states()
                try:
                    if sim:
                        sim.set_spin(0, 0)
                    else:
                        ctrl.j4_spin_nowait(0)
                except Exception:
                    pass

            if sim:
                try:
                    sim.tick()
                except Exception as exc:
                    ag.Logger.write(f"[GUI] 仿真发布异常: {exc}")

            time.sleep(self.loop_sleep_s)

    def _soft_stop(self):
        if self.mode == "sim":
            sim = self.sim_publisher
            if not sim:
                return
            self._clear_states()
            sim.soft_stop()
            ag.Logger.write("[GUI] 已软停止(仿真)")
            return

        ctrl = self._get_controller()
        if not ctrl:
            return
        self._clear_states()

        def _job():
            try:
                for mid in range(1, 5):
                    ctrl.send_raw(f"STOP {mid}")
                ctrl.j4_spin_nowait(0)
                ag.Logger.write("[GUI] 已软停止")
            except Exception as exc:
                ag.Logger.write(f"[GUI] 软停止失败: {exc}")

        threading.Thread(target=_job, daemon=True).start()

    def _stop_spin(self):
        if self.mode == "sim":
            sim = self.sim_publisher
            if not sim:
                return
            with self.state_lock:
                self.axis_state["spin"]["dir"] = 0
            sim.set_spin(0, 0)
            ag.Logger.write("[GUI] 已停止关节4自旋(仿真)")
            return

        ctrl = self._get_controller()
        if not ctrl:
            return
        with self.state_lock:
            self.axis_state["spin"]["dir"] = 0

        def _job():
            try:
                ctrl.j4_spin_nowait(0)
                ag.Logger.write("[GUI] 已停止关节4自旋")
            except Exception as exc:
                ag.Logger.write(f"[GUI] 停止自旋失败: {exc}")

        threading.Thread(target=_job, daemon=True).start()

    def _center_wrist(self):
        if self.mode == "sim":
            sim = self.sim_publisher
            if not sim:
                return
            with self.state_lock:
                self.axis_state["wrist"]["dir"] = 0
            sim.set_joint("j5", 0.0)
            ag.Logger.write("[GUI] 手腕已回中(仿真)")
            return

        ctrl = self._get_controller()
        if not ctrl:
            return
        with self.state_lock:
            self.axis_state["wrist"]["dir"] = 0

        def _job():
            try:
                ctrl.send_raw("SA 4 50")
                ctrl.servo_state[4] = 50
                ag.Logger.write("[GUI] 手腕已回中到 50°")
            except Exception as exc:
                ag.Logger.write(f"[GUI] 手腕回中失败: {exc}")

        threading.Thread(target=_job, daemon=True).start()

    def _emergency_stop(self):
        if self.mode == "sim":
            sim = self.sim_publisher
            if not sim:
                return
            self._clear_states()
            sim.soft_stop()
            ag.Logger.write("[GUI] 急停(仿真)")
            return

        ctrl = self._get_controller()
        if not ctrl:
            return
        self._clear_states()
        threading.Thread(target=ctrl._emergency_stop, daemon=True).start()

    def _on_close(self):
        self.worker_running = False
        self._clear_states()
        if self.mode == "sim":
            try:
                self._disconnect_sim()
            except Exception:
                pass
        else:
            self._disconnect_worker(update_ui=False)
        self.logger.close()
        self.root.destroy()


class SimJointPublisher:
    def __init__(self, urdf_path: str, publish_rate: float = 30.0, spin_max_rad_s: float = 6.0, time_scale: float = DEFAULT_SIM_TIME_SCALE):
        import rclpy
        from rclpy.node import Node
        from sensor_msgs.msg import JointState
        import xml.etree.ElementTree as ET

        self._rclpy = rclpy
        self._JointState = JointState
        self._ET = ET

        if not rclpy.ok():
            rclpy.init()

        self._node = Node("arm_remote_sim_joint_states")
        self._pub = self._node.create_publisher(JointState, "joint_states", 10)

        self._limits = self._parse_limits(urdf_path)
        self._positions = {}
        for name, lim in self._limits.items():
            lower = float(lim["lower"])
            upper = float(lim["upper"])
            if lower <= 0.0 <= upper:
                self._positions[name] = 0.0
            else:
                self._positions[name] = lower

        self._publish_rate = float(publish_rate) if publish_rate > 0 else 30.0
        self._last_publish = 0.0
        self._last_tick = time.time()
        self._time_scale = float(time_scale) if time_scale and float(time_scale) > 0 else 1.0

        self._spin_dir = 0
        self._spin_percent = 0
        self._spin_max_rad_s = float(spin_max_rad_s)

    def _parse_limits(self, urdf_path: str):
        with open(urdf_path, "r", encoding="utf-8") as f:
            xml = f.read()
        root = self._ET.fromstring(xml)
        limits = {}
        for joint in root.findall("joint"):
            joint_type = joint.get("type", "")
            name = joint.get("name")
            if joint_type not in ("revolute", "continuous", "prismatic"):
                continue
            if not name:
                continue
            limit = joint.find("limit")
            if limit is None:
                lower = -math.pi
                upper = math.pi
            else:
                lower = float(limit.get("lower", "0"))
                upper = float(limit.get("upper", "0"))
            limits[name] = {"lower": lower, "upper": upper, "type": joint_type}
        return limits

    def set_joint(self, name: str, pos_rad: float):
        if name not in self._positions:
            return
        lower = float(self._limits[name]["lower"])
        upper = float(self._limits[name]["upper"])
        pos = float(pos_rad)
        if lower != 0.0 or upper != 0.0:
            if pos < lower:
                pos = lower
            if pos > upper:
                pos = upper
        self._positions[name] = pos

    def step_joint(self, name: str, delta_rad: float):
        if name not in self._positions:
            return
        self.set_joint(name, self._positions[name] + float(delta_rad))

    def set_spin(self, direction: int, percent: int):
        self._spin_dir = int(direction)
        self._spin_percent = int(percent)

    def soft_stop(self):
        self._spin_dir = 0
        self._spin_percent = 0

    def set_time_scale(self, time_scale: float):
        self._time_scale = float(time_scale) if time_scale and float(time_scale) > 0 else 1.0

    def tick(self):
        now = time.time()
        dt = (now - self._last_tick) / self._time_scale
        self._last_tick = now

        if self._spin_dir != 0 and "j4" in self._positions:
            vel = (self._spin_percent / 100.0) * self._spin_max_rad_s
            self._positions["j4"] = self._positions["j4"] + vel * dt * self._spin_dir

        if now - self._last_publish >= 1.0 / self._publish_rate:
            self._publish()
            self._last_publish = now

    def _publish(self):
        msg = self._JointState()
        msg.header.stamp = self._node.get_clock().now().to_msg()
        names = ["j1", "j2", "j3", "j4", "j5"]
        msg.name = [n for n in names if n in self._positions]
        msg.position = [float(self._positions[n]) for n in msg.name]
        self._pub.publish(msg)

    def close(self):
        try:
            self._node.destroy_node()
        except Exception:
            pass
        try:
            if self._rclpy.ok():
                self._rclpy.shutdown()
        except Exception:
            pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["serial", "sim"], default="serial")
    parser.add_argument("--sim", action="store_true")
    try:
        from ament_index_python.packages import get_package_share_directory
        default_urdf = os.path.join(
            get_package_share_directory("jixiebi"),
            "urdf",
            "装配体1.SLDASM.urdf",
        )
    except Exception:
        default_urdf = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..",
            "urdf",
            "装配体1.SLDASM.urdf",
        )
    parser.add_argument(
        "--urdf-path",
        default=default_urdf,
    )
    args = parser.parse_args()

    mode = "sim" if args.sim else args.mode

    root = tk.Tk()
    ArmRemoteGUI(root, mode=mode, urdf_path=args.urdf_path)
    root.mainloop()


if __name__ == "__main__":
    main()
