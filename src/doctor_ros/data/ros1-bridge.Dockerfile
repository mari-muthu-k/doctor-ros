# ros1_bridge for ROS 2 Jazzy, built from source.
# Ubuntu 24.04 has no ROS 1 release and no released ros1_bridge (see the
# ros2/ros1_bridge README), so the ROS 1 side uses the Ubuntu universe
# ROS 1 packages and the bridge is built against them with colcon.
FROM ros:jazzy

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      build-essential git pkg-config \
      ros-core-dev ros-std-msgs-dev ros-geometry-msgs-dev ros-nav-msgs-dev ros-sensor-msgs-dev \
      ros-tf2-msgs-dev python3-rospy python3-rosparam \
 && rm -rf /var/lib/apt/lists/*

RUN mkdir -p /opt/ros1 \
 && printf 'export ROS_MASTER_URI="${ROS_MASTER_URI:-http://localhost:11311}"\n' > /opt/ros1/setup.bash

WORKDIR /opt/ros1_bridge
RUN git clone --depth 1 https://github.com/ros2/ros1_bridge.git src/ros1_bridge \
 && bash -lc "source /opt/ros/jazzy/setup.bash \
      && colcon build --packages-select ros1_bridge --cmake-force-configure"

CMD ["bash"]
