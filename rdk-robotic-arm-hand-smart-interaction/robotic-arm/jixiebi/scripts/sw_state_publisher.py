#!/usr/bin/env python3
import argparse
import math
import xml.etree.ElementTree as ET

import rclpy
from rclpy.node import Node
from sensor_msgs.msg import JointState


class SWStatePublisher(Node):
    def __init__(self, urdf_xml: str, publish_rate: float, speed: float, amplitude_scale: float, topic: str):
        super().__init__('sw_state_publisher')

        self._joints = self._parse_joints(urdf_xml)
        self._joint_names = [j['name'] for j in self._joints]

        self._pub = self.create_publisher(JointState, str(topic), 10)
        self._tick_count = 0

        if publish_rate <= 0.0:
            publish_rate = 30.0

        self._speed = float(speed)
        self._amplitude_scale = float(amplitude_scale)
        self._t0 = self.get_clock().now()

        self.create_timer(1.0 / publish_rate, self._tick)

    def _parse_joints(self, urdf_xml: str):
        root = ET.fromstring(urdf_xml)
        joints = []

        for joint in root.findall('joint'):
            joint_type = joint.get('type', '')
            if joint_type not in ('revolute', 'continuous', 'prismatic'):
                continue

            name = joint.get('name')
            if not name:
                continue

            lower = 0.0
            upper = 0.0

            limit = joint.find('limit')
            if limit is not None:
                lower = float(limit.get('lower', '0.0'))
                upper = float(limit.get('upper', '0.0'))
            elif joint_type == 'continuous':
                lower = -math.pi
                upper = math.pi

            joints.append({'name': name, 'lower': lower, 'upper': upper, 'type': joint_type})

        return joints

    def _tick(self):
        now = self.get_clock().now()
        t = (now - self._t0).nanoseconds / 1e9

        msg = JointState()
        msg.header.stamp = now.to_msg()
        msg.name = self._joint_names

        positions = []
        for j in self._joints:
            lower = float(j['lower'])
            upper = float(j['upper'])

            if j['type'] == 'continuous' and lower == 0.0 and upper == 0.0:
                lower = -math.pi
                upper = math.pi

            span = upper - lower
            if span == 0.0:
                mid = 0.0
                amp = 0.5
            else:
                mid = (lower + upper) / 2.0
                amp = abs(span) / 2.0 * self._amplitude_scale

            positions.append(mid + amp * math.sin(t * self._speed))

        msg.position = positions
        self._pub.publish(msg)
        self._tick_count += 1
        if self._tick_count % 30 == 0:
            if len(positions) > 0:
                self.get_logger().info(f'publishing joint_states, sample={positions[0]:.4f}')
            else:
                self.get_logger().info('publishing joint_states, no joints found')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--urdf-path', required=True)
    parser.add_argument('--topic', default='cmd_joint_states')
    parser.add_argument('--publish-rate', type=float, default=30.0)
    parser.add_argument('--speed', type=float, default=0.8)
    parser.add_argument('--amplitude-scale', type=float, default=0.9)
    args = parser.parse_args()

    with open(args.urdf_path, 'r', encoding='utf-8') as f:
        urdf_xml = f.read()

    rclpy.init()
    node = SWStatePublisher(
        urdf_xml=urdf_xml,
        publish_rate=args.publish_rate,
        speed=args.speed,
        amplitude_scale=args.amplitude_scale,
        topic=args.topic,
    )
    try:
        rclpy.spin(node)
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
