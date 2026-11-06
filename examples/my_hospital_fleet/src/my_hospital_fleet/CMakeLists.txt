cmake_minimum_required(VERSION 3.0.2)
project(my_hospital_fleet)

find_package(catkin REQUIRED)

catkin_package()

catkin_install_python(PROGRAMS
  scripts/mission_runner.py
  scripts/build_map.py
  scripts/fleet_monitor.py
  DESTINATION ${CATKIN_PACKAGE_BIN_DESTINATION}
)

install(DIRECTORY config maps urdf
  DESTINATION ${CATKIN_PACKAGE_SHARE_DESTINATION}
)
install(FILES
  hospital_sim.launch
  robot.launch
  move_base_hospital.launch
  build_map.launch
  DESTINATION ${CATKIN_PACKAGE_SHARE_DESTINATION}
)
