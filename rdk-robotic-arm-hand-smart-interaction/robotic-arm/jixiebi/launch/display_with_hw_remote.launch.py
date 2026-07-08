import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import ExecuteProcess, IncludeLaunchDescription
from launch.launch_description_sources import PythonLaunchDescriptionSource


def generate_launch_description():
    pkg_share = get_package_share_directory('jixiebi')
    display_launch = os.path.join(pkg_share, 'launch', 'display.launch.py')
    remote_gui = os.path.join(pkg_share, 'scripts', 'arm_remote_gui.py')
    urdf_file = os.path.join(pkg_share, 'urdf', '装配体1.SLDASM.urdf')

    return LaunchDescription([
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(display_launch),
            launch_arguments={
                'rviz': 'true',
                'gui': 'false',
                'sine': 'false',
                'remote': 'false',
            }.items(),
        ),
        ExecuteProcess(
            cmd=['python3', remote_gui, '--urdf-path', urdf_file],
            additional_env={'ROS_LOG_DIR': '/tmp/ros_log'},
            output='screen',
        ),
    ])

