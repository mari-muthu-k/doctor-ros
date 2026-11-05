cmake_minimum_required(VERSION 3.0.2)
project(my_hospital_fleet)

find_package(catkin REQUIRED)

catkin_package()

install(DIRECTORY config maps urdf
  DESTINATION ${CATKIN_PACKAGE_SHARE_DESTINATION}
)
install(FILES spawn_hospital_fleet.launch move_base_hospital.launch
  DESTINATION ${CATKIN_PACKAGE_SHARE_DESTINATION}
)
