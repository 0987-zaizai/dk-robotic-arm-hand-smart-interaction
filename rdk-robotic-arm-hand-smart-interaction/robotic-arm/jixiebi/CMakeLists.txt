cmake_minimum_required(VERSION 3.5)
project(jixiebi)

find_package(ament_cmake REQUIRED)

install(FILES
  scripts/sw_state_publisher.py
  scripts/arm_sim_remote.py
  scripts/joint_states_idle.py
  scripts/joint_states_mux.py
  scripts/action_group.py
  scripts/arm_remote_gui.py
  DESTINATION share/${PROJECT_NAME}/scripts
)

install(DIRECTORY meshes urdf launch rviz
  DESTINATION share/${PROJECT_NAME}
  USE_SOURCE_PERMISSIONS
)

ament_package()
