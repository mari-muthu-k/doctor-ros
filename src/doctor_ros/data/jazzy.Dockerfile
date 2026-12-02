FROM ros:jazzy

ENV DEBIAN_FRONTEND=noninteractive

# The apt package lists are deliberately kept: the build-time
# `rosdep install` resolves dependencies to apt packages and needs them.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git python3-colcon-common-extensions python3-rosdep \
    && rosdep update

WORKDIR /ws

CMD ["bash"]
