FROM ros:jazzy

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3-colcon-common-extensions python3-rosdep \
    && rosdep update \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /ws
