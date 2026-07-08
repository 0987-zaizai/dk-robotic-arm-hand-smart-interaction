import os
import re

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, ExecuteProcess, OpaqueFunction
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration, PythonExpression
from launch_ros.actions import Node


def _create_nodes(context):
    pkg_share = get_package_share_directory('jixiebi')

    urdf_file = os.path.join(pkg_share, 'urdf', '装配体1.SLDASM.urdf')
    rviz_config = LaunchConfiguration('rviz_config').perform(context)
    gui = LaunchConfiguration('gui').perform(context).strip().lower()
    sine = LaunchConfiguration('sine').perform(context).strip().lower()
    remote = LaunchConfiguration('remote').perform(context).strip().lower()

    with open(urdf_file, 'r', encoding='utf-8') as f:
        urdf_xml = f.read()

    # 将 SW 导出的包名替换为本包名，使 RViz 能从 jixiebi/meshes 加载 STL
    urdf_xml = re.sub(r'package://[^/]+/meshes/', 'package://jixiebi/meshes/', urdf_xml)

    robot_state_publisher = Node(
        package='robot_state_publisher',
        executable='robot_state_publisher',
        name='robot_state_publisher',
        output='screen',
        parameters=[{'robot_description': urdf_xml, 'use_sim_time': False}],
    )

    state_publisher_script = os.path.join(pkg_share, 'scripts', 'sw_state_publisher.py')

    sw_state_publisher = ExecuteProcess(
        condition=IfCondition(PythonExpression(["'", LaunchConfiguration('sine'), "' == 'true'"])),
        cmd=['python3', state_publisher_script, '--urdf-path', urdf_file, '--topic', 'cmd_joint_states'],
        additional_env={'ROS_LOG_DIR': '/tmp/ros_log'},
        output='screen',
    )

    joint_state_publisher_gui = Node(
        condition=IfCondition(LaunchConfiguration('gui')),
        package='joint_state_publisher_gui',
        executable='joint_state_publisher_gui',
        name='joint_state_publisher_gui',
        output='screen',
        parameters=[{'robot_description': urdf_xml}],
        remappings=[('joint_states', 'cmd_joint_states')],
    )

    rviz2 = Node(
        condition=IfCondition(LaunchConfiguration('rviz')),
        package='rviz2',
        executable='rviz2',
        name='rviz2',
        output='screen',
        arguments=['-d', rviz_config],
    )

    remote_script = os.path.join(pkg_share, 'scripts', 'arm_sim_remote.py')
    sim_remote = ExecuteProcess(
        condition=IfCondition(PythonExpression(["'", LaunchConfiguration('remote'), "' == 'true'"])),
        cmd=['python3', remote_script, '--urdf-path', urdf_file, '--topic', 'cmd_joint_states'],
        output='screen',
    )

    mux_script = os.path.join(pkg_share, 'scripts', 'joint_states_mux.py')
    joint_states_mux = ExecuteProcess(
        cmd=['python3', mux_script, '--urdf-path', urdf_file],
        additional_env={'ROS_LOG_DIR': '/tmp/ros_log'},
        output='screen',
    )

    return [robot_state_publisher, joint_states_mux, sw_state_publisher, joint_state_publisher_gui, rviz2, sim_remote]


def generate_launch_description():
    pkg_share = get_package_share_directory('jixiebi')
    default_rviz = os.path.join(pkg_share, 'rviz', 'assembly1.rviz')

    return LaunchDescription([
        DeclareLaunchArgument('rviz', default_value='true'),
        DeclareLaunchArgument('rviz_config', default_value=default_rviz),
        DeclareLaunchArgument('gui', default_value='false'),
        DeclareLaunchArgument('sine', default_value='false',
            description='启用正弦关节运动（自动演示）'),
        DeclareLaunchArgument('remote', default_value='false',
            description='启用仿真遥控器 GUI'),
        DeclareLaunchArgument('jsp', default_value='true'),
        OpaqueFunction(function=_create_nodes),
    ])
