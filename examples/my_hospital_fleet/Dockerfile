# Shared image for the Gazebo simulator and every robot container.
# desktop-full ships Gazebo but NOT the navigation stack or the AWS hospital world,
# so both are added here and the workspace is pre-built into the image.
FROM osrf/ros:noetic-desktop-full

SHELL ["/bin/bash", "-c"]

RUN apt-get update && apt-get install -y --no-install-recommends \
        git \
        python3-pip \
        ros-noetic-navigation \
        ros-noetic-dwa-local-planner \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /root/catkin_ws/src

# AWS RoboMaker hospital world (ROS 1 branch) + its Gazebo Fuel furniture models
RUN git clone --depth 1 -b ros1 https://github.com/aws-robotics/aws-robomaker-hospital-world.git \
    && cd aws-robomaker-hospital-world \
    && bash setup.sh

# Our package. It is also bind-mounted at runtime (docker-compose.yaml), so launch,
# config, URDF and map edits apply without rebuilding the image.
COPY src/my_hospital_fleet /root/catkin_ws/src/my_hospital_fleet

WORKDIR /root/catkin_ws
RUN source /opt/ros/noetic/setup.bash && catkin_make

RUN echo "source /root/catkin_ws/devel/setup.bash" >> /root/.bashrc
