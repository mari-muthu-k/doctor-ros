# ROS 1 Noetic fixtures

These packages are deterministic catkin-style inputs for analysis and migration tests.

- `ros1_noetic/python_fleet_bot` is an `ament_python` migration input with `rospy`, rosparam, actionlib `move_base`, `tf`, launch XML, interfaces, maps, missions, and fleet configuration.
- `ros1_noetic/cpp_fleet_bot` is a catkin C++ migration input with `roscpp`, custom message/service definitions, a `tf` listener, queue sizes, launch XML, and fleet configuration.

Both packages describe robot `robot_1` in the `/robot_1` namespace and use the `map`, `odom`, and `base_link` frames. The fixture files are intentionally static: validation tests assert their declarations, parseable metadata, deterministic path order, and stable SHA-256 content identities.
