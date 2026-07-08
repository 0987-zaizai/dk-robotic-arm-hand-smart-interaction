#!/usr/bin/env python3
import argparse
import math
import xml.etree.ElementTree as ET

import rclpy
from rclpy.node import Node
from sensor_msgs.msg import JointState


def _parse_joints(urdf_xml: str):
    root = ET.fromstring(urdf_xml)
    joints = []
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
        pos = 0.0 if lower <= 0.0 <= upper else lower
        joints.append((name, pos))
    return joints


class IdlePublisher(Node):
    def __init__(self, urdf_xml: str, rate_hz: float):
        super().__init__("joint_states_idle")
        self._pub = self.create_publisher(JointState, "joint_states", 10)
        self._joints = _parse_joints(urdf_xml)
        self._names = [n for n, _ in self._joints]
        self._pos = [p for _, p in self._joints]
        self.create_timer(1.0 / rate_hz, self._tick)

    def _tick(self):
        msg = JointState()
        msg.header.stamp = self.get_clock().now().to_msg()
        msg.name = list(self._names)
        msg.position = list(self._pos)
        self._pub.publish(msg)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--urdf-path", required=True)
    parser.add_argument("--rate", type=float, default=30.0)
    args = parser.parse_args()

    with open(args.urdf_path, "r", encoding="utf-8") as f:
        urdf_xml = f.read()

    rclpy.init()
    node = IdlePublisher(urdf_xml=urdf_xml, rate_hz=float(args.rate) if args.rate > 0 else 30.0)
    try:
        rclpy.spin(node)
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    main()

