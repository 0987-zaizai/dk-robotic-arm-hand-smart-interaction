#!/usr/bin/env python3
import argparse
import math
import time
import xml.etree.ElementTree as ET

import rclpy
from rclpy.node import Node
from sensor_msgs.msg import JointState


def _parse_idle_positions(urdf_xml: str):
    root = ET.fromstring(urdf_xml)
    pos = {}
    for joint in root.findall("joint"):
        joint_type = joint.get("type", "")
        if joint_type not in ("revolute", "continuous", "prismatic"):
            continue
        name = joint.get("name")
        if not name:
            continue
        lower = 0.0
        upper = 0.0
        limit = joint.find("limit")
        if limit is not None:
            lower = float(limit.get("lower", "0.0"))
            upper = float(limit.get("upper", "0.0"))
        elif joint_type == "continuous":
            lower = -math.pi
            upper = math.pi
        pos[name] = 0.0 if lower <= 0.0 <= upper else lower
    return pos


class JointStatesMux(Node):
    def __init__(self, urdf_xml: str, hz: float, timeout_s: float):
        super().__init__("joint_states_mux")
        self._pub = self.create_publisher(JointState, "joint_states", 10)

        self._state = _parse_idle_positions(urdf_xml)
        self._names = list(self._state.keys())

        self._last_hw = 0.0
        self._last_cmd = 0.0
        self._timeout_s = float(timeout_s) if timeout_s and timeout_s > 0 else 0.4

        self.create_subscription(JointState, "hw_joint_states", self._on_hw, 10)
        self.create_subscription(JointState, "cmd_joint_states", self._on_cmd, 10)

        self.create_timer(1.0 / (hz if hz and hz > 0 else 30.0), self._tick)

    def _apply(self, msg: JointState):
        if not msg.name or not msg.position:
            return
        n = min(len(msg.name), len(msg.position))
        for i in range(n):
            name = msg.name[i]
            if name in self._state:
                self._state[name] = float(msg.position[i])

    def _on_hw(self, msg: JointState):
        self._apply(msg)
        self._last_hw = time.time()

    def _on_cmd(self, msg: JointState):
        self._apply(msg)
        self._last_cmd = time.time()

    def _tick(self):
        now = time.time()
        hw_ok = (now - self._last_hw) <= self._timeout_s
        cmd_ok = (now - self._last_cmd) <= self._timeout_s
        if not hw_ok and not cmd_ok and self._last_hw == 0.0 and self._last_cmd == 0.0:
            pass

        msg = JointState()
        msg.header.stamp = self.get_clock().now().to_msg()
        msg.name = list(self._names)
        msg.position = [float(self._state[n]) for n in self._names]
        self._pub.publish(msg)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--urdf-path", required=True)
    parser.add_argument("--hz", type=float, default=30.0)
    parser.add_argument("--timeout", type=float, default=0.4)
    args = parser.parse_args()

    with open(args.urdf_path, "r", encoding="utf-8") as f:
        urdf_xml = f.read()

    rclpy.init()
    node = JointStatesMux(urdf_xml=urdf_xml, hz=float(args.hz), timeout_s=float(args.timeout))
    try:
        rclpy.spin(node)
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    main()

