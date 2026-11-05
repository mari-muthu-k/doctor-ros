# Hospital fleet

Two differential-drive medical robots navigating the
[AWS RoboMaker hospital world](https://github.com/aws-robotics/aws-robomaker-hospital-world)
in Gazebo (ROS Noetic). Each robot runs its own navigation stack in its own container.

| Service | Container | Role |
|---|---|---|
| `ros-master` | `hospital_ros_master` | roscore |
| `gazebo-hospital-sim` | `gazebo_hospital_sim` | Gazebo world, robot spawning, `map_server` |
| `robot-1-nav` | `robot_1_hospital_nav` | `robot_1`: delivery / patient navigation (spawns at -1, 2) |
| `robot-2-nav` | `robot_2_hospital_nav` | `robot_2`: disinfection / linen logistics (spawns at 1, 2) |

## Run

```bash
docker compose up --build        # GUI on by default
GUI=false docker compose up      # headless (PowerShell: $env:GUI="false"; docker compose up)
```

`.env` is set up for Docker Desktop on Windows (WSLg). On a Linux host, edit it as its comments say.

## Send a goal

```bash
docker exec robot_1_hospital_nav bash -c "source /opt/ros/noetic/setup.bash && \
  rostopic pub -1 /robot_1/move_base_simple/goal geometry_msgs/PoseStamped \
  '{header: {frame_id: map}, pose: {position: {x: -1.0, y: 3.0}, orientation: {w: 1.0}}}'"
```

## Follow a robot with the Gazebo camera

In the Gazebo window, right-click the robot in **World → Models** and choose **Follow**. Or run:

```bash
docker exec gazebo_hospital_sim bash -c "source /usr/share/gazebo/setup.sh && gz camera -c gzclient_camera -f robot_1"
```

## Known limitations

- **The map is a placeholder.** `src/my_hospital_fleet/maps/hospital.pgm` is an empty
  80 m × 80 m area; the hospital world ships without a map. Obstacles are still avoided
  using the live lidar.
- **Localization defaults to Gazebo ground truth** (`localization:=fake`). Once you have a real
  map, append `localization:=amcl` to the robot commands in `docker-compose.yaml`.
