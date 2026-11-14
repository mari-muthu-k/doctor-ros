cmake_minimum_required(VERSION 3.0.2)
project(python_fleet_bot)

find_package(catkin REQUIRED COMPONENTS
  actionlib
  actionlib_msgs
  geometry_msgs
  message_generation
  move_base_msgs
  rospy
  std_msgs
  tf
)

add_message_files(FILES DeliveryStatus.msg)
add_service_files(FILES Dispatch.srv)
add_action_files(FILES Deliver.action)
generate_messages(DEPENDENCIES actionlib_msgs geometry_msgs std_msgs)

catkin_package(CATKIN_DEPENDS actionlib_msgs geometry_msgs message_runtime move_base_msgs rospy std_msgs tf)
catkin_install_python(PROGRAMS scripts/fleet_navigation.py DESTINATION ${CATKIN_PACKAGE_BIN_DESTINATION})
install(DIRECTORY launch config maps missions DESTINATION ${CATKIN_PACKAGE_SHARE_DESTINATION})
