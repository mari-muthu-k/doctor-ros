FROM ros:noetic

ENV DEBIAN_FRONTEND=noninteractive

# Baseline recording image: ROS 1 Noetic with Gazebo Classic, the navigation
# stack and the tools needed to build and record the original ROS 1 code.
# The apt package lists are kept so the build-time `rosdep install` can
# resolve dependencies to apt packages.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        git \
        python3-pip \
        python3-rosdep \
        python3-catkin-tools \
        ros-noetic-gazebo-ros-pkgs \
        ros-noetic-navigation \
        ros-noetic-map-server \
        ros-noetic-xacro \
        ros-noetic-robot-state-publisher \
        ros-noetic-rosbag \
    && rosdep update

WORKDIR /ws

CMD ["bash"]
