FROM ros:jazzy

ENV DEBIAN_FRONTEND=noninteractive

# Verification image: ROS 2 Jazzy with headless Gazebo Harmonic (ros_gz),
# Nav2 and rosbag2 with MCAP storage. The apt package lists are kept so the
# build-time `rosdep install` can resolve dependencies to apt packages.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        python3-colcon-common-extensions \
        python3-rosdep \
        ros-jazzy-ros-gz \
        ros-jazzy-navigation2 \
        ros-jazzy-nav2-bringup \
        ros-jazzy-rosbag2-storage-mcap \
        ros-jazzy-xacro \
        ros-jazzy-robot-state-publisher \
    && rosdep update

WORKDIR /ws

CMD ["bash"]
