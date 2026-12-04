# Open-RMF Jazzy for the Doctor ROS simulated fleet demo.
# The released Jazzy packages provide the traffic schedule, the task dispatcher,
# the building map server (rmf_demos common.launch.xml), the easy full control
# Python bindings used by demo_fleet_adapter.py and the dispatch_go_to_place task script.
# nav2_msgs is for the generated fleet_manager.py (RMF mode); rmw_zenoh_cpp lets the RMF
# services join a fleet that runs on Zenoh.
FROM ros:jazzy

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      python3-yaml \
      ros-jazzy-nav2-msgs \
      ros-jazzy-rmw-zenoh-cpp \
      ros-jazzy-rmf-building-map-tools \
      ros-jazzy-rmf-demos \
      ros-jazzy-rmf-demos-tasks \
      ros-jazzy-rmf-fleet-adapter \
      ros-jazzy-rmf-fleet-adapter-python \
      ros-jazzy-rmf-task-ros2 \
      ros-jazzy-rmf-traffic-ros2 \
      ros-jazzy-rmf-visualization \
 && rm -rf /var/lib/apt/lists/*

CMD ["bash"]
