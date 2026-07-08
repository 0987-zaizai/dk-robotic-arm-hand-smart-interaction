"""
动作组执行器 -- PC 端 Python 脚本
===================================
通过串口(COM16, 115200-8N1)控制 STM32F407 机械臂下位机。
支持顺序/并行执行，支持 360° 舵机定时运转。

下位机命令协议:
  M  <id> <steps> <rpm>     步进电机
  MM <id1> <steps1> <rpm1> <id2> <steps2> <rpm2> ...  多电机并行
  SA <id> <deg>             位置舵机 (0-180)
  SU <id> <us>              舵机脉冲 (500-2500)
  STOP <id>                 停止电机
  B  <cmd1;cmd2;...>        顺序批量

用法:
  python action_group.py         # 运行默认动作组
  python action_group.py COMxx   # 指定串口号
"""
 # python action_group.py pick
import serial
import time
import sys
import threading
import re
import os
import math
import select
import tty
import termios
from datetime import datetime
import glob

# ============================================================
# 自动检测串口
# ============================================================
def find_serial_port():
    """自动查找串口，优先寻找 product 为 'Horco CMSIS-DAP' 的设备"""
    # Linux: 检查 /dev/ttyACM* 和 /dev/ttyUSB*
    if sys.platform.startswith('linux'):
        ports = glob.glob('/dev/ttyACM*') + glob.glob('/dev/ttyUSB*')
        for port in ports:
            try:
                # 使用 udevadm 获取设备信息
                import subprocess
                result = subprocess.run(
                    ['udevadm', 'info', '-a', '-n', port],
                    capture_output=True, text=True
                )
                if 'Horco CMSIS-DAP' in result.stdout or 'Horco CDC' in result.stdout:
                    return port
            except:
                pass
        # 如果没找到，返回第一个可用的
        if ports:
            return ports[0]
    # Windows: 检查 COM 口
    elif sys.platform.startswith('win'):
        import serial.tools.list_ports
        ports = serial.tools.list_ports.comports()
        for port in ports:
            if 'Horco' in port.description or 'CMSIS-DAP' in port.description:
                return port.device
        # 返回第一个可用的
        if ports:
            return ports[0].device
    # 默认返回
    return None

# ============================================================
# 日志记录器
# ============================================================
class Logger:
    """同时输出到控制台和文件"""
    _instance = None

    def __init__(self):
        os.makedirs("logs", exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self._path = os.path.join("logs", f"arm_{timestamp}.log")
        self._file = open(self._path, "w", encoding="utf-8", buffering=1)
        print(f"=== 动作组日志 {timestamp} ===", flush=True)

    def log(self, msg: str):
        print(msg, flush=True)
        self._file.write(msg + "\n")
        self._file.flush()

    def close(self):
        self._file.close()

    @staticmethod
    def init():
        Logger._instance = Logger()

    @staticmethod
    def write(msg: str):
        if Logger._instance:
            Logger._instance.log(msg)

# ============================================================
# 串口配置
# ============================================================
PORT = find_serial_port() or "/dev/ttyACM0"
BAUD = 115200
TIMEOUT = 1.0

# 等待 DONE 的超时时间 (秒), 根据最长步进时间调大
DONE_TIMEOUT_S = 60.0

# 360° 舵机 - 脉冲范围映射 (通用默认值)
#  1500us = 停止
#  <1500  = 正转 (值越小越快)
#  >1500  = 反转 (值越大越快)
#  安全范围: 700 ~ 2300
SERVO_360_STOP = 1500
SERVO_360_MIN  = 700
SERVO_360_MAX  = 2300

# ---- 小臂自旋 360°舵机 (关节4, ID=2) 专用范围 ----
# 正转最快=1000us, 停止=1500us, 反转最快=2000us
J4_360_FWD_MAX = 1000   # 正转最快
J4_360_STOP    = 1500   # 停止
J4_360_REV_MAX = 2000   # 反转最快

# ---- 步进电机转换常量 ----
# 关节1(底座电机1): 3200步/圈
STEPS_PER_REV_BASE = 3200
# 关节2(大臂电机3)、关节3(小臂电机2): 85760步/圈
STEPS_PER_REV_ARM  = 85760
DEG_PER_STEP_ARM   = 360.0 / 85760.0   # ≈0.0042°/步
STEP_PER_DEG_ARM   = 85760.0 / 360.0   # ≈238.22步/°

def clamp(v, lo, hi):
    return max(lo, min(hi, v))


MOTOR_TO_JOINT = {1: "j1", 2: "j3", 3: "j2"}
JOINT_DIR_SIGN = {"j1": 1.0, "j2": 1.0, "j3": -1.0}

J5_CENTER_DEG = 50.0
J5_LIMIT_RAD = 0.5236
J4_SPIN_MAX_RAD_S = 6.0
JOINT_MIRROR_RATE_HZ = 30.0


class _RosJointMirror:
    def __init__(self, topic: str = "hw_joint_states", rate_hz: float = JOINT_MIRROR_RATE_HZ):
        self._enabled = False
        try:
            import rclpy
            from rclpy.node import Node
            from sensor_msgs.msg import JointState
        except Exception:
            return

        self._rclpy = rclpy
        self._Node = Node
        self._JointState = JointState

        if not rclpy.ok():
            rclpy.init()

        self._node = Node("arm_hw_joint_mirror")
        self._pub = self._node.create_publisher(JointState, topic, 10)
        self._rate_hz = float(rate_hz) if rate_hz and rate_hz > 0 else 30.0

        self._lock = threading.Lock()
        self._pos = {"j1": 0.0, "j2": 0.0, "j3": 0.0, "j4": 0.0, "j5": 0.0}
        self._spin_pct = 0
        self._running = True
        self._last_tick = time.time()

        self._enabled = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def set_home(self, j1_rad=0.0, j2_rad=0.0, j3_rad=0.0, j4_rad=0.0, servo4_deg=J5_CENTER_DEG):
        with self._lock:
            self._pos["j1"] = float(j1_rad)
            self._pos["j2"] = float(j2_rad)
            self._pos["j3"] = float(j3_rad)
            self._pos["j4"] = float(j4_rad)
        self.set_servo4_deg(servo4_deg)
        self._publish_once()

    def update_stepper_steps(self, motor_id: int, steps: int):
        joint = MOTOR_TO_JOINT.get(int(motor_id))
        if not joint:
            return

        st = int(steps)
        if motor_id == 1:
            deg = st * 360.0 / float(STEPS_PER_REV_BASE)
        else:
            deg = st / float(STEP_PER_DEG_ARM)

        delta = math.radians(deg) * float(JOINT_DIR_SIGN.get(joint, 1.0))
        with self._lock:
            self._pos[joint] = float(self._pos.get(joint, 0.0)) + float(delta)

    def set_servo4_deg(self, deg: float):
        rad = math.radians(float(deg) - float(J5_CENTER_DEG))
        rad = clamp(rad, -float(J5_LIMIT_RAD), float(J5_LIMIT_RAD))
        with self._lock:
            self._pos["j5"] = float(rad)

    def set_j4_spin(self, speed_percent: int):
        with self._lock:
            self._spin_pct = int(clamp(int(speed_percent), -100, 100))

    def _integrate(self):
        now = time.time()
        dt = now - self._last_tick
        self._last_tick = now
        with self._lock:
            pct = int(self._spin_pct)
            if pct != 0:
                rad_s = (abs(pct) / 100.0) * float(J4_SPIN_MAX_RAD_S)
                direction = 1.0 if pct > 0 else -1.0
                self._pos["j4"] = float(self._pos["j4"]) + float(direction * rad_s * dt)

    def _publish_once(self):
        if not self._enabled:
            return
        msg = self._JointState()
        msg.header.stamp = self._node.get_clock().now().to_msg()
        with self._lock:
            msg.name = ["j1", "j2", "j3", "j4", "j5"]
            msg.position = [float(self._pos[n]) for n in msg.name]
        self._pub.publish(msg)

    def _loop(self):
        while self._running:
            try:
                self._integrate()
                self._publish_once()
                self._rclpy.spin_once(self._node, timeout_sec=0.0)
            except Exception:
                pass
            time.sleep(1.0 / self._rate_hz)

    def close(self):
        if not self._enabled:
            return
        self._running = False
        try:
            self._thread.join(timeout=0.5)
        except Exception:
            pass
        try:
            self._node.destroy_node()
        except Exception:
            pass


class ArmController:
    """机械臂控制器 -- 封装串口通信, 支持等待 DONE 信号, F1 跳过"""

    def __init__(self, port=PORT, baud=BAUD, enable_hotkeys: bool = True, enable_ros: bool = False):
        try:
            self.ser = serial.Serial(port, baud, timeout=0.1, write_timeout=1.0)
        except Exception as e:
            raise serial.SerialException(
                f"无法打开 {port}: {e}\n"
                f"→ 请关闭所有串口助手/其他Python脚本后重试"
            )
        self._rx_lock = threading.Lock()
        self._rx_buffer = b""
        self._f1_pressed = False
        self._running = True
        # 串口读线程
        self._reader_thread = threading.Thread(target=self._reader_loop, daemon=True)
        self._reader_thread.start()
        self._key_thread = None
        if enable_hotkeys:
            self._key_thread = threading.Thread(target=self._key_listener, daemon=True)
            self._key_thread.start()
        time.sleep(0.5)
        self._drain()
        # 关闭 IMU 自动流 + 复位电机 (不等 ACK, 快速完成)
        self.send_raw("IMUOFF")
        time.sleep(0.2)
        for mid in range(1, 5):
            self.send_raw(f"STOP {mid}")
        time.sleep(0.1)
        self._drain()
        # 位置舵机角度追踪 (用于脚本相对移动)
        self.servo_state = {1: 90, 2: 90, 3: 90, 4: 50}
        self._ros_mirror = _RosJointMirror() if enable_ros else None
        if self._ros_mirror:
            self._ros_mirror.set_home(servo4_deg=self.servo_state.get(4, J5_CENTER_DEG))
        if sys.platform.startswith('win'):
            Logger.write("[提示] 按 F1 可跳过当前步骤, F2 急停\n")
        else:
            Logger.write("[提示] 按 F1 或 '1' 跳过当前步骤, F2 或 '2' 急停\n")

    def _drain(self):
        """清空缓冲"""
        with self._rx_lock:
            self._rx_buffer = b""
        try:
            self.ser.reset_input_buffer()
        except:
            pass

    def _key_listener(self):
        """后台线程: 监听 F1/F2 按键 (跨平台)"""
        if sys.platform.startswith('win'):
            # Windows 版本 (保留以兼容)
            import msvcrt
            while self._running:
                try:
                    if msvcrt.kbhit():
                        ch = msvcrt.getch()
                        if ch in (b"\x00", b"\xe0"):
                            ch2 = msvcrt.getch()
                            if ch2 == b";":
                                self._f1_pressed = True
                            elif ch2 == b"<":
                                self._emergency_stop()
                except:
                    pass
                time.sleep(0.05)
        else:
            # Linux/Unix 版本
            old_settings = None
            try:
                old_settings = termios.tcgetattr(sys.stdin)
                tty.setcbreak(sys.stdin.fileno())
                while self._running:
                    try:
                        # 使用 select 检查是否有输入
                        rlist, _, _ = select.select([sys.stdin], [], [], 0.05)
                        if rlist:
                            ch = sys.stdin.read(1)
                            if ch == '\x1b':  # ESC 序列开始
                                # 读取序列
                                seq = ch
                                while select.select([sys.stdin], [], [], 0.01)[0]:
                                    seq += sys.stdin.read(1)
                                # 检测 F1/F2 (常见序列)
                                if seq in ('\x1b[11~', '\x1bOP'):
                                    self._f1_pressed = True
                                elif seq in ('\x1b[12~', '\x1bOQ'):
                                    self._emergency_stop()
                            elif ch == '1':  # 也支持按数字 1 作为 F1
                                self._f1_pressed = True
                            elif ch == '2':  # 按数字 2 作为 F2/急停
                                self._emergency_stop()
                    except:
                        pass
            except:
                pass
            finally:
                if old_settings:
                    termios.tcsetattr(sys.stdin, termios.TCSADRAIN, old_settings)

    def _emergency_stop(self):
        """急停: 停止所有电机 + 所有舵机归零"""
        Logger.write("\n!!! [F2 急停] !!!")
        for mid in range(1, 5):
            try:
                self.send_raw(f"STOP {mid}")
            except:
                pass
        for sid in range(1, 5):
            try:
                self.send(f"SU {sid} {SERVO_360_STOP}")
            except:
                pass
        for sid in range(1, 5):
            try:
                self.send_raw(f"SA {sid} 90")
            except:
                pass
        self._f1_pressed = False  # 清除F1残留
        self._drain()
        Logger.write("!!! 所有电机/舵机已停止 !!!\n")

    def _f1_check_and_clear(self) -> bool:
        """检查 F1 是否按下, 若按下则返回 True 并清零标志"""
        if self._f1_pressed:
            self._f1_pressed = False
            return True
        return False

    def _interruptible_sleep(self, seconds: float) -> bool:
        """可被 F1 中断的 sleep, 返回 True 表示被跳过"""
        t0 = time.time()
        while time.time() - t0 < seconds:
            if self._f1_check_and_clear():
                Logger.write("  [F1] 跳过")
                return True
            time.sleep(0.05)
        return False

    def _reader_loop(self):
        """后台线程持续从串口读数据, 存入行缓冲"""
        while self._running:
            try:
                if self.ser.in_waiting:
                    data = self.ser.read(self.ser.in_waiting)
                    with self._rx_lock:
                        self._rx_buffer += data
                else:
                    time.sleep(0.005)
            except:
                time.sleep(0.01)

    def _read_lines(self, timeout_s: float = 0.3) -> list:
        """等待并收集完整的行"""
        lines = []
        t0 = time.time()
        while time.time() - t0 < timeout_s:
            with self._rx_lock:
                while b"\n" in self._rx_buffer:
                    line, self._rx_buffer = self._rx_buffer.split(b"\n", 1)
                    decoded = line.strip().decode(errors="replace").strip()
                    if decoded:
                        lines.append(decoded)
                while b"\r" in self._rx_buffer:
                    line, self._rx_buffer = self._rx_buffer.split(b"\r", 1)
                    decoded = line.strip().decode(errors="replace").strip()
                    if decoded:
                        lines.append(decoded)
            if lines:
                break
            time.sleep(0.01)
        return lines

    def _wait_for_done(self, motor_ids: set, timeout_s: float = DONE_TIMEOUT_S):
        """
        阻塞等待至少一个 DONE 信号。F1 可跳过。
        下位机 MM 并行时只发最后一个完成的 DONE，所以收到任意一个即返回。
        返回: 收到的 DONE id 集合 (通常只有1个)。
        """
        target = set(motor_ids)
        done_set = set()
        t0 = time.time()
        while not done_set and (time.time() - t0 < timeout_s):
            # F1 跳过
            if self._f1_check_and_clear():
                Logger.write("  [F1] 跳过 DONE 等待")
                return set()
            with self._rx_lock:
                while b"\n" in self._rx_buffer:
                    line, self._rx_buffer = self._rx_buffer.split(b"\n", 1)
                    decoded = line.strip().decode(errors="replace").strip()
                    if not decoded:
                        continue
                    m = re.match(r"^DONE\s+(\d+)", decoded, re.IGNORECASE)
                    if m:
                        done_id = int(m.group(1))
                        if done_id in target:
                            done_set.add(done_id)
                            Logger.write(f"  [电机{done_id} 完成]")
            time.sleep(0.01)
        return done_set

    def _drain_stale(self):
        """排空缓冲区中的残留行"""
        with self._rx_lock:
            while b"\n" in self._rx_buffer:
                self._rx_buffer = self._rx_buffer.split(b"\n", 1)[1]
            self._rx_buffer = self._rx_buffer.lstrip(b"\r")

    def send_raw(self, cmd: str):
        """发送命令, 不等待响应"""
        line = cmd.strip() + "\r\n"
        self.ser.write(line.encode())
        self.ser.flush()

    def send(self, cmd: str, timeout_s: float = 0.3) -> str:
        """发送并等待 ACK (OK/ERR)"""
        self.send_raw(cmd)
        return "OK" if self._check_ack(timeout_s) else "ERR"

    def _check_ack(self, timeout_s: float = 0.5) -> bool:
        """
        等待并校验下位机 ACK。过滤掉 DONE/IMU 等无关行。
        返回 True 表示收到 OK, False 表示 ERR 或超时。
        """
        t0 = time.time()
        while time.time() - t0 < timeout_s:
            with self._rx_lock:
                while b"\n" in self._rx_buffer:
                    line, self._rx_buffer = self._rx_buffer.split(b"\n", 1)
                    decoded = line.strip().decode(errors="replace").strip()
                    if not decoded:
                        continue
                    if decoded.startswith("OK"):
                        return True
                    if decoded.startswith("ERR"):
                        Logger.write(f"  [NAK] {decoded}")
                        return False
                    # 丢弃无关行 (DONE/IMU 等)
            time.sleep(0.01)
        return False

    # ---------- 步进电机 ----------
    def motor(self, motor_id: int, steps: int, rpm: int = 200):
        """单电机运动, 阻塞等待 DONE 信号"""
        Logger.write(f"  → 电机{motor_id}: {steps}步 @{rpm}rpm")
        self.send_raw(f"M {motor_id} {steps} {rpm}")
        if self._ros_mirror:
            self._ros_mirror.update_stepper_steps(motor_id, steps)
        done = self._wait_for_done({motor_id})
        if done:
            Logger.write(f"  ✓ 电机{motor_id} 完成")
        else:
            Logger.write(f"  ✗ 电机{motor_id} 超时!")
        return done

    def motor_nowait(self, motor_id: int, steps: int, rpm: int = 200):
        Logger.write(f"  → 电机{motor_id}: {steps}步 @{rpm}rpm  [nowait]")
        self.send_raw(f"M {motor_id} {steps} {rpm}")
        if self._ros_mirror:
            self._ros_mirror.update_stepper_steps(motor_id, steps)

    def motors_parallel(self, *triplets):
        """
        多电机并行运动, 阻塞等待 DONE 信号。
        下位机只发最后一个完成的 DONE, 收到即继续。
        motors_parallel((1, 800, 200), (2, -400, 300))
        """
        ids = set()
        parts = []
        for mid, steps, rpm in triplets:
            ids.add(mid)
            parts.append(f"{mid} {steps} {rpm}")
            Logger.write(f"  → 电机{mid}: {steps}步 @{rpm}rpm  [并行]")
        self.send_raw(f"MM {' '.join(parts)}")
        if self._ros_mirror:
            for mid, steps, _rpm in triplets:
                self._ros_mirror.update_stepper_steps(mid, steps)
        if len(ids) == 1:
            done = self._wait_for_done(ids)
        else:
            done = self._wait_for_done(ids)
        if done:
            Logger.write(f"  ✓ 电机{min(done)} 完成 → 全组结束")
        else:
            Logger.write(f"  ✗ 超时!")
        return done

    def motors_parallel_nowait(self, *triplets):
        parts = []
        for mid, steps, rpm in triplets:
            parts.append(f"{mid} {steps} {rpm}")
            Logger.write(f"  → 电机{mid}: {steps}步 @{rpm}rpm  [并行 nowait]")
        self.send_raw(f"MM {' '.join(parts)}")
        if self._ros_mirror:
            for mid, steps, _rpm in triplets:
                self._ros_mirror.update_stepper_steps(mid, steps)

    def motor_stop(self, motor_id: int):
        return self.send(f"STOP {motor_id}")

    # ---------- 位置舵机 ----------
    def servo_angle(self, servo_id: int, deg: int):
        """位置舵机: 0-180° -> 延时1s (F1可跳过)"""
        Logger.write(f"  → 舵机{servo_id}: {deg}°")
        resp = self.send(f"SA {servo_id} {deg}")
        self.servo_state[servo_id] = deg
        if self._ros_mirror and int(servo_id) == 4:
            self._ros_mirror.set_servo4_deg(deg)
        self._interruptible_sleep(1.0)
        return resp

    def servo_angle_delta(self, servo_id: int, delta: int):
        """位置舵机相对移动: 当前角度 + delta -> 延时1s (F1可跳过)"""
        cur = self.servo_state.get(servo_id, 90)
        new_deg = clamp(cur + delta, 0, 180)
        Logger.write(f"  → 舵机{servo_id}: {cur}° → {new_deg}° (Δ{delta:+d})")
        resp = self.send(f"SA {servo_id} {new_deg}")
        self.servo_state[servo_id] = new_deg
        if self._ros_mirror and int(servo_id) == 4:
            self._ros_mirror.set_servo4_deg(new_deg)
        self._interruptible_sleep(1.0)
        return resp

    def servo_angle_delta_nowait(self, servo_id: int, delta: int):
        cur = self.servo_state.get(servo_id, 90)
        new_deg = clamp(cur + int(delta), 0, 180)
        Logger.write(f"  → 舵机{servo_id}: {cur}° → {new_deg}° (Δ{int(delta):+d})  [nowait]")
        self.send_raw(f"SA {servo_id} {new_deg}")
        self.servo_state[int(servo_id)] = int(new_deg)
        if self._ros_mirror and int(servo_id) == 4:
            self._ros_mirror.set_servo4_deg(new_deg)

    # ---------- 360° 舵机 ----------
    def servo_360_raw(self, servo_id: int, speed_percent: int):
        """360°舵机纯发命令, 不延时 (供并行块内部使用)"""
        pct = clamp(speed_percent, -100, 100)
        if pct >= 0:
            pulse = SERVO_360_STOP + int((SERVO_360_MAX - SERVO_360_STOP) * pct / 100)
        else:
            pulse = SERVO_360_STOP + int((SERVO_360_STOP - SERVO_360_MIN) * pct / 100)
        self.send(f"SU {servo_id} {pulse}")

    def servo_360(self, servo_id: int, speed_percent: int):
        """
        360° 连续旋转舵机调速, 设置后延时1s (F1可跳过)
        speed_percent: -100 ~ +100
        """
        pct = clamp(speed_percent, -100, 100)
        if pct >= 0:
            pulse = SERVO_360_STOP + int((SERVO_360_MAX - SERVO_360_STOP) * pct / 100)
        else:
            pulse = SERVO_360_STOP + int((SERVO_360_STOP - SERVO_360_MIN) * pct / 100)
        direction = "正转" if pct > 0 else ("反转" if pct < 0 else "停止")
        Logger.write(f"  → 360°舵机{servo_id}: {direction} {abs(pct)}% ({pulse}us)")
        resp = self.send(f"SU {servo_id} {pulse}")
        self._interruptible_sleep(1.0)
        return resp

    def servo_360_timed(self, servo_id: int, speed_percent: int, duration_s: float):
        """
        360° 舵机运行指定秒数后自动停止 (F1可跳过计时，仍会发停止)。
        """
        self.servo_360(servo_id, speed_percent)
        skipped = self._interruptible_sleep(duration_s)
        # 无论是自然结束还是 F1 跳过, 都必须发停止
        self.servo_360(servo_id, 0)
        if not skipped:
            self._interruptible_sleep(1.0)

    # ---------- 关节4 小臂自旋 360°舵机 (专用脉冲范围 1000-2000us) ----------
    def _j4_pulse(self, speed_percent: int) -> int:
        """speed_percent: +100=正转最快(1000us), 0=停(1500us), -100=反转最快(2000us)"""
        pct = clamp(speed_percent, -100, 100)
        if pct >= 0:
            return J4_360_STOP - int((J4_360_STOP - J4_360_FWD_MAX) * pct / 100)
        else:
            return J4_360_STOP + int((J4_360_REV_MAX - J4_360_STOP) * (-pct) / 100)

    def j4_spin(self, speed_percent: int):
        """关节4小臂自旋, 设置后延时1s (F1可跳过)"""
        pulse = self._j4_pulse(speed_percent)
        direction = "正转" if speed_percent > 0 else ("反转" if speed_percent < 0 else "停止")
        Logger.write(f"  → 关节4自旋: {direction} {abs(speed_percent)}% ({pulse}us)")
        self.send(f"SU 2 {pulse}")
        if self._ros_mirror:
            self._ros_mirror.set_j4_spin(speed_percent)
        self._interruptible_sleep(1.0)

    def j4_spin_nowait(self, speed_percent: int):
        pulse = self._j4_pulse(speed_percent)
        direction = "正转" if speed_percent > 0 else ("反转" if speed_percent < 0 else "停止")
        Logger.write(f"  → 关节4自旋: {direction} {abs(speed_percent)}% ({pulse}us)  [nowait]")
        self.send_raw(f"SU 2 {pulse}")
        if self._ros_mirror:
            self._ros_mirror.set_j4_spin(speed_percent)

    def j4_spin_timed(self, speed_percent: int, duration_s: float):
        """关节4小臂自旋指定秒数后自动停止 (F1可跳过计时，仍会发停止)"""
        self.j4_spin(speed_percent)
        skipped = self._interruptible_sleep(duration_s)
        self.j4_spin(0)
        if not skipped:
            self._interruptible_sleep(1.0)

    # ---------- 等待 ----------
    def wait(self, seconds: float):
        """可被 F1 中断的延时"""
        self._interruptible_sleep(seconds)

    def close(self):
        # 恢复 IMU 流
        self.send("IMUON")
        time.sleep(0.1)
        self._running = False
        self._reader_thread.join(timeout=0.5)
        if self._key_thread:
            self._key_thread.join(timeout=0.5)
        self.ser.close()
        if self._ros_mirror:
            try:
                self._ros_mirror.close()
            except Exception:
                pass


# ============================================================
# 脚本解析器 -- 支持 BM(并行) / B(串行) / 单行命令
# ============================================================
# 格式:
#   BM <cmd1>;<cmd2>;...   并行执行分号分隔的各子命令
#   B  <cmd1>;<cmd2>;...   串行执行
#   单行命令 直接执行
#
# 子命令语法:
#   <motor_id> <dir> <deg> [rpm]   步进电机: dir=1正/-1反, deg=角度, rpm可选
#   S <servo_id> <speed> <t>       360°舵机: speed=-100~+100, t=秒
#   <servo_id> <delta>             位置舵机相对移动: delta=角度变化量
#   delay(<sec>)                   等待秒数
#   # 注释                          忽略

# 各电机默认转速 (脚本中未指定转速时使用, 单位rpm)
MOTOR_DEFAULT_RPM = {1: 100, 2: 400, 3: 400, 4: 400}

def _motor_deg_to_steps(motor_id: int, direction: int, deg: float) -> int:
    """电机角度转步数, direction=±1"""
    if motor_id == 1:
        return int(round(deg * STEPS_PER_REV_BASE / 360.0 * direction))
    else:
        return int(round(deg * STEP_PER_DEG_ARM * direction))


def _exec_cmd(ctrl: ArmController, cmd: str):
    """执行单条子命令 (用于 BM/B 的 ; 分隔项)"""
    cmd = cmd.strip()
    if not cmd or cmd.startswith('#'):
        return

    parts = cmd.split()
    if not parts:
        return

    # delay(sec)
    m_delay = re.match(r'delay\(([\d.]+)\)', cmd, re.IGNORECASE)
    if m_delay:
        sec = float(m_delay.group(1))
        Logger.write(f"  → 等待 {sec}s")
        ctrl.wait(sec)
        return

    # S <id> <speed> <duration>  → 360°舵机定时
    if parts[0].upper() == 'S' and len(parts) == 4:
        sid = int(parts[1])
        speed = int(parts[2])
        duration = float(parts[3])
        ctrl.servo_360_timed(sid, speed, duration)
        return

    # <motor_id> <dir> <deg> [rpm]  → 步进电机
    if len(parts) == 3 or len(parts) == 4:
        try:
            mid = int(parts[0])
            direction = int(parts[1])
            deg = float(parts[2])
            rpm = int(parts[3]) if len(parts) >= 4 else MOTOR_DEFAULT_RPM.get(mid, 400)
            if direction in (1, -1) and 1 <= mid <= 4:
                steps = _motor_deg_to_steps(mid, direction, deg)
                ctrl.motor(mid, steps, rpm)
                return
        except ValueError:
            pass

    # <servo_id> <delta>  → 位置舵机相对移动
    if len(parts) == 2:
        try:
            sid = int(parts[0])
            delta = int(parts[1])
            if 1 <= sid <= 4:
                ctrl.servo_angle_delta(sid, delta)
                return
        except ValueError:
            pass

    Logger.write(f"  [未知命令] {cmd}")


def _exec_serial(ctrl: ArmController, body: str):
    """串行: B cmd1;cmd2;..."""
    for c in body.split(';'):
        c = c.strip()
        if c and not c.startswith('#'):
            _exec_cmd(ctrl, c)


def _exec_parallel(ctrl: ArmController, body: str):
    """
    并行: BM cmd1;cmd2;...
    多电机自动合并为一条 MM 命令, 避免多线程串口冲突。
    """
    raw_cmds = [c.strip() for c in body.split(';') if c.strip() and not c.strip().startswith('#')]

    # ---------- 预解析, 按类型分组 ----------
    motors = []          # [(mid, steps, rpm), ...]
    servo360 = []        # [(sid, speed, duration), ...]
    servo_pos = []       # [(sid, delta), ...]
    delays = []          # [sec, ...]
    others = []          # 未识别的原始命令

    for cmd in raw_cmds:
        parts = cmd.split()
        if not parts:
            continue

        # delay(sec)
        m_delay = re.match(r'delay\(([\d.]+)\)', cmd, re.IGNORECASE)
        if m_delay:
            delays.append(float(m_delay.group(1)))
            continue

        # S <id> <speed> <duration>
        if parts[0].upper() == 'S' and len(parts) == 4:
            servo360.append((int(parts[1]), int(parts[2]), float(parts[3])))
            continue

        # <motor_id> <dir> <deg> [rpm]
        if len(parts) == 3 or len(parts) == 4:
            try:
                mid = int(parts[0])
                direction = int(parts[1])
                deg = float(parts[2])
                rpm = int(parts[3]) if len(parts) >= 4 else MOTOR_DEFAULT_RPM.get(mid, 400)
                if direction in (1, -1) and 1 <= mid <= 4:
                    steps = _motor_deg_to_steps(mid, direction, deg)
                    motors.append((mid, steps, rpm))
                    continue
            except ValueError:
                pass

        # <servo_id> <delta>
        if len(parts) == 2:
            try:
                sid = int(parts[0])
                delta = int(parts[1])
                if 1 <= sid <= 4:
                    servo_pos.append((sid, delta))
                    continue
            except ValueError:
                pass

        others.append(cmd)

    # ---------- 执行: 每组一个线程 ----------
    threads = []
    errors = []
    lock = threading.Lock()

    def _wrapped(fn):
        try:
            fn()
        except Exception as e:
            with lock:
                errors.append(str(e))

    # 1) 多电机 → MM 单命令
    if motors:
        def _do_motors():
            if len(motors) == 1:
                mid, steps, rpm = motors[0]
                ctrl.motor(mid, steps, rpm)
            else:
                ctrl.motors_parallel(*motors)
        t = threading.Thread(target=_wrapped, args=(_do_motors,), daemon=True)
        threads.append(t)

    # 2) 360°舵机 (各启动, 统一计时, 统一停止)
    if servo360:
        def _do_servo360():
            max_t = max(d for _, _, d in servo360)
            for sid, speed, _ in servo360:
                ctrl.servo_360_raw(sid, speed)
            time.sleep(max_t)
            for sid, _, _ in servo360:
                ctrl.servo_360_raw(sid, 0)
        t = threading.Thread(target=_wrapped, args=(_do_servo360,), daemon=True)
        threads.append(t)

    # 3) 位置舵机 (每个发命令, 有1s内置延时)
    if servo_pos:
        def _do_servo_pos():
            for sid, delta in servo_pos:
                ctrl.servo_angle_delta(sid, delta)
        t = threading.Thread(target=_wrapped, args=(_do_servo_pos,), daemon=True)
        threads.append(t)

    # 4) 延时 (取最大值)
    if delays:
        max_delay = max(delays)
        def _do_delay():
            if max_delay > 0:
                time.sleep(max_delay)
        t = threading.Thread(target=_wrapped, args=(_do_delay,), daemon=True)
        threads.append(t)

    # 5) 未识别命令
    for cmd in others:
        def _do_other(c=cmd):
            _exec_cmd(ctrl, c)
        t = threading.Thread(target=_wrapped, args=(_do_other,), daemon=True)
        threads.append(t)

    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        Logger.write(f"  [PARALLEL ERR] {', '.join(errors)}")


def run_script(ctrl: ArmController, script: str):
    """
    执行脚本。每行:
      空行/注释 → 忽略
      BM ...      → 并行
      B ...       → 串行
      其他         → 单行命令
    """
    for raw_line in script.strip().split('\n'):
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue

        if line.upper().startswith('BM '):
            Logger.write(f"\n[并行] {line}")
            _exec_parallel(ctrl, line[3:].strip())
        elif line.upper().startswith('B '):
            Logger.write(f"\n[串行] {line}")
            _exec_serial(ctrl, line[2:].strip())
        else:
            _exec_cmd(ctrl, line)


# ============================================================
# Pick-and-Place 抓瓶动作组 (脚本格式)
# ============================================================
PNP_SCRIPT = r"""
# Pick-and-Place 抓瓶放瓶 (开环)
# 关节: 电机1=底座(默认100rpm)  电机2=小臂(默认400rpm)  电机3=大臂(默认400rpm)
#       舵机2=小臂自旋(360°)  舵机4=手腕
# 电机转速语法: <id> <dir> <deg> [rpm]  (rpm可选, 不写用默认值)
# 初始: 手腕=90°, 底座=0°, 大臂=0°, 小臂=15°, 自旋=停

# [0] 手腕归中: 90°→100°
4 1

# [1] 底座转90°(100rpm), 大臂抬(400rpm), 小臂从15°→60°(+45°) -- 并行
BM 3 -1 45 500;2 -1 45 500;
BM 1 1 90 200;3 -1 90 1000;2 -1 75 1000;

# [2] 等待稳定
delay(1.0)

# [3] 大臂再下探15°, 小臂下探25° -- 并行
BM 3 -1 1;2 -1 1;

# [4] 抓瓶
delay(25.0)

# [5] 抬起: 大臂回抬, 小臂回位 -- 并行
BM 3 1 55;2 1 55;
delay(20.0)

# [6] 底座回转90°到放置位 (100rpm)
1 -1 90

# [7] 大臂下调, 小臂下调; 手腕到110° -- 并行
BM 3 -1 55;2 -1 55;
4 1
delay(20.0)

# [8] 放瓶: 360°舵机2正转1s + 反转1s
#S 2 10 0.5
#S 2 -10 0.5
delay(10.0)
# [9] 抬起 (电机2/3各用默认400rpm)
BM 3 1 135;2 1 120;
delay(20)

# [10] 归零: 手腕回90°
4 -20
"""


def run_pick_and_place(ctrl: ArmController):
    """抓瓶动作组入口"""
    Logger.write("=" * 55)
    Logger.write("  Pick-and-Place 抓瓶动作组")
    Logger.write("=" * 55)
    # 先确保手腕在初始角度
    Logger.write("\n初始化手腕归中...")
    ctrl.servo_angle(4, 90)
    ctrl.servo_state[4] = 90
    run_script(ctrl, PNP_SCRIPT)
    Logger.write("\n" + "=" * 55)
    Logger.write("  Pick-and-Place 完成")
    Logger.write("=" * 55)


# ============================================================
# Greeting / Wave 打招呼动作组
# ============================================================
WAVE_SCRIPT = r"""
# 打招呼动作组
# 目标: 先抬手到一个安全姿态, 然后用手腕小幅往复摆动, 最后回到初始位

# [1] 抬手到打招呼姿态
BM 3 -12 300;2 1 12 300;
delay(1.0)

# [2] 底座轻微偏转, 更像朝人转向
1 1 15 120
delay(0.5)

# [3] 手腕摆动 3 次
4 18
delay(0.3)
4 -36
delay(0.3)
4 36
delay(0.3)
4 -36
delay(0.3)
4 36
delay(0.3)
4 -18
delay(0.5)

# [4] 底座摆回中间
1 -1 15 120
delay(0.5)

# [5] 收回到初始姿态
BM 3 12 300;2 -12 300;
delay(1.0)
"""


def run_wave_greeting(ctrl: ArmController):
    """打招呼动作组入口"""
    Logger.write("=" * 55)
    Logger.write("  Greeting 打招呼动作组")
    Logger.write("=" * 55)
    Logger.write("\n初始化手腕到打招呼中位...")
    ctrl.servo_angle(4, 50)
    ctrl.servo_state[4] = 50
    run_script(ctrl, WAVE_SCRIPT)
    Logger.write("\n" + "=" * 55)
    Logger.write("  Greeting 完成")
    Logger.write("=" * 55)


# ============================================================
def run_action_group(ctrl: ArmController):
    """
    ========================================
      动作组定义区 -- 像 G 代码一样编排
    ========================================
    每条命令:
      - ctrl.motor(id, steps, rpm)          步进电机
      - ctrl.motors_parallel((id,steps,rpm), ...)  多电机并行
      - ctrl.servo_angle(id, deg)           位置舵机 0-180
      - ctrl.servo_360(id, speed_pct)       360°舵机调速 (-100~+100)
      - ctrl.servo_360_timed(id, pct, sec)  360°舵机定时运转 (阻塞)
      - ctrl.wait(seconds)                  等待
      - _parallel(ctrl, task1, task2, ...)  并行执行多个任务
    ========================================
    """

    Logger.write("=" * 50)
    Logger.write("  动作组开始执行")
    Logger.write("=" * 50)

    # ---- 示例演示 (你按实际机械臂修改) ----

    # 1) 舵机归零位 (所有位置舵机)
    Logger.write("\n[1] 舵机归零位...")
    ctrl.servo_angle(2, 90)
    ctrl.servo_angle(4, 50)
    ctrl.wait(0.5)

    # 2) 电机1 正转 800 步 @200rpm, 电机2 反转 400 步 @300rpm -- 并行!
    Logger.write("\n[2] 双电机并行运动...")
    ctrl.motors_parallel((2, 35000, 1000), (3, 20000, 500))
    ctrl.wait(0.2)

    # 3) 360度舵机3 正转 70% 速度, 持续 2 秒后自动停止
    Logger.write("\n[3] 360°舵机#3 运转 2 秒...")
    ctrl.servo_360_timed(2, 20, 1.0)

    # 4) 顺序执行: 电机1 动 → 等待 → 电机2 动
    Logger.write("\n[4] 顺序运动...")
    ctrl.motor(2, 1000, 500)
    ctrl.wait(2.0)
    ctrl.motor(3, 1000, 500)

    # 5) 并行块: 
    #    - 线1: 电机1 转 600 步
    #    - 线2: 360°舵机4 转 1.5 秒  (使用线程并行)
    Logger.write("\n[5] 并行: 电机+舵机同时动...")
    def task_motor1(_ctrl):
        resp = _ctrl.motor(2, -1000, 250)
        Logger.write(f"  [电机1] {resp}")

    def task_servo4(_ctrl):
        resp = _ctrl.servo_360_timed(2, -20, 1.0)
        Logger.write(f"  [舵机4] {resp}")

    _parallel(ctrl, task_motor1, task_servo4)

    # 6) 全部归位
    Logger.write("\n[6] 全部归位...")
    ctrl.servo_angle(1, 50)
    ctrl.servo_angle(2, 90)
    ctrl.motor(2, -20000, 400)
    ctrl.motor(3, -21000, 400)
    ctrl.motor(2, -15000, 400)
    Logger.write("\n" + "=" * 50)
    Logger.write("  动作组执行完毕")
    Logger.write("=" * 50)


# ============================================================
# 并行辅助函数
# ============================================================
def _parallel(ctrl: ArmController, *tasks):
    """
    多个任务同时并行执行。
    每个 task 是一个接受 ArmController 参数的函数。
    """
    threads = []
    errors = []
    lock = threading.Lock()

    def wrapper(fn):
        try:
            fn(ctrl)
        except Exception as e:
            with lock:
                errors.append(str(e))

    for t in tasks:
        th = threading.Thread(target=wrapper, args=(t,), daemon=True)
        threads.append(th)
        th.start()

    for th in threads:
        th.join()

    if errors:
        Logger.write(f"  [PARALLEL 错误] {', '.join(errors)}")


# ============================================================
# 主入口
# ============================================================
def main():
    Logger.init()
    port = PORT
    mode = "demo"

    for arg in sys.argv[1:]:
        if arg.lower() in ("pick", "pnp", "grab"):
            mode = "pick"
        elif arg.lower() in ("wave", "hello", "hi", "greet"):
            mode = "wave"
        elif arg.lower() in ("demo", "test"):
            mode = "demo"
        else:
            port = arg

    Logger.write(f"连接 {port} @ {BAUD} ...")
    try:
        ctrl = ArmController(port, BAUD)
        Logger.write("OK")
    except serial.SerialException as e:
        Logger.write(f"失败: {e}")
        Logger.write("→ 请检查: 1)串口是否被其他程序占用  2)设备是否上电  3)端口号是否正确")
        return
    except Exception as e:
        Logger.write(f"失败: {e}")
        return

    try:
        if mode == "pick":
            run_pick_and_place(ctrl)
        elif mode == "wave":
            run_wave_greeting(ctrl)
        else:
            run_action_group(ctrl)
    except KeyboardInterrupt:
        Logger.write("\n中断")
    finally:
        Logger.write("\n安全停止...")
        for sid in range(1, 5):
            try:
                ctrl.send(f"SU {sid} {SERVO_360_STOP}")
            except:
                pass
        ctrl.close()
        Logger.write("串口已关闭")
        path = Logger._instance._path
        Logger._instance.close()
        print(f"日志保存至: {path}", flush=True)


if __name__ == "__main__":
    main()
