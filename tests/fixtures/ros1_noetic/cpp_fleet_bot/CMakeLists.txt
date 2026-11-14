cmake_minimum_required(VERSION 3.0.2)
project(cpp_fleet_bot)

find_package(catkin REQUIRED COMPONENTS
  geometry_msgs
  message_generation
  roscpp
  std_msgs
  tf
)

add_message_files(FILES RobotStatus.msg)
add_service_files(FILES Dispatch.srv)
generate_messages(DEPENDENCIES geometry_msgs std_msgs)

catkin_package(
  CATKIN_DEPENDS geometry_msgs message_runtime roscpp std_msgs tf
)

include_directories(include ${catkin_INCLUDE_DIRS})
add_executable(fleet_listener src/fleet_listener.cpp)
add_dependencies(fleet_listener ${${PROJECT_NAME}_EXPORTED_TARGETS} ${catkin_EXPORTED_TARGETS})
target_link_libraries(fleet_listener ${catkin_LIBRARIES})

install(TARGETS fleet_listener RUNTIME DESTINATION ${CATKIN_PACKAGE_BIN_DESTINATION})
install(DIRECTORY launch config maps missions DESTINATION ${CATKIN_PACKAGE_SHARE_DESTINATION})
