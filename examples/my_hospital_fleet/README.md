# Hospital fleet

Three autonomous service robots working in the
[AWS RoboMaker hospital world](https://github.com/aws-robotics/aws-robomaker-hospital-world)
(Gazebo, ROS Noetic). Each robot has its own body, its own container and its own looping
mission, and all three share one map and one ROS master.

| Robot | Container | Body | Mission |
|---|---|---|---|
| `linen_bot` | `hospital_linen_bot` | Blue 0.70 × 0.50 m flat-deck cart (2 bin slots) | **Linen and Laundry Logistics**: clean linen bins from the central laundry to the west/east ward clean-rooms, soiled linen bins (biohazard) from the ward hampers to the decontamination zone |
| `meal_bot` | `hospital_meal_bot` | Orange 0.60 × 0.48 m two-shelf tray rack (4 slots) | **Meal Tray Delivery and Return**: hot tray stacks from the kitchen to four wards, a hold at the nurses' station during the meal, then the used trays collected back to the kitchen |
| `waste_bot` | `hospital_waste_bot` | Red 0.55 × 0.44 m cart with a yellow-railed deck (3 slots) | **Hazardous Bio-Waste Disposal**: regulated waste bin from the soiled utility room, sharps container from the surgical suite, chemo waste bin from the oncology bay, all to the incineration dock |

### Physical cargo

The robots carry real objects (Gazebo models defined in `config/items.yaml`):

| Item | Look | Lifecycle |
|---|---|---|
| clean linen bin | white, sky-blue lid | waits at the laundry → delivered to a clean-room → used up after 90 s |
| soiled linen bin | blue, yellow lid | appears in the ward hamper → taken to decontamination → processed after 45 s |
| hot meal tray stack | white, orange cover | waits at the kitchen → left on a ward → becomes a used tray stack after 45 s (the meal) |
| used tray stack | grey | collected from the ward → dish-washed at the kitchen after 30 s |
| regulated waste bin / sharps container / chemo waste bin | red / yellow with red lid / purple | wait at the utility room / surgical suite / oncology bay → incinerated at the dock after 30 s |

At each stop the robot lifts items from the floor beside it onto its cargo slots (or sets
them down), with a short animation. While carried, items are pinned to the robot. Sources
restock after a pickup (`restock_after`). Items have no collision, so they never block
navigation.

Supporting containers: `hospital_ros_master` (roscore) and `gazebo_hospital_sim`
(Gazebo world plus `map_server`).

## Run

```bash
docker compose up -d --build     # Gazebo GUI on by default
GUI=false docker compose up -d   # headless (PowerShell: $env:GUI="false"; docker compose up -d)
docker compose down
```

`.env` is set up for Docker Desktop on Windows (WSLg). On a Linux host, edit it as its comments say.

## Watch the fleet

```bash
docker exec -it hospital_linen_bot bash -c "source /root/catkin_ws/devel/setup.bash && rosrun my_hospital_fleet fleet_monitor.py"
```
```
=== hospital fleet @ sim t=319s ===
linen_bot  ( -8.63,  -3.42)  [6/6] -> Decontamination zone       | cargo: soiled linen - BIOHAZARD (2 bins)
meal_bot   (  4.46, -11.87)  [6/11] -> Nurses' station (meal ...  | cargo: hot meals (8 trays)
waste_bot  (  5.11, -18.08)  cycle 1 complete                     | cargo: regulated medical waste + sharps + chemo waste
```

Each robot also publishes `/<robot>/mission/status` and `/<robot>/mission/cargo` (`std_msgs/String`).
To make the Gazebo camera follow a robot, right-click it under **World → Models** and
choose **Follow**, or run:

```bash
docker exec gazebo_hospital_sim bash -c "source /usr/share/gazebo/setup.sh && gz camera -c gzclient_camera -f waste_bot"
```

## How it is put together

```
src/my_hospital_fleet/
├── hospital_sim.launch          # world + shared /map (gazebo container)
├── robot.launch                 # one robot: spawn + navigation + mission (robot containers)
├── move_base_hospital.launch    # amcl + move_base for one robot (included by robot.launch)
├── build_map.launch             # one-off: regenerate maps/hospital.* from the world
├── urdf/medical_bot.urdf.xacro  # configurable cart: size, color, cargo module, front lidar
├── config/missions/<robot>.yaml # stations, cargo slots + route of each robot  <- edit missions here
├── config/items.yaml            # catalogue of physical items (size, colours)
├── config/*.yaml                # costmap / planner settings shared by all robots
├── maps/hospital.{pgm,yaml}     # occupancy map generated from the Gazebo world
└── scripts/
    ├── mission_runner.py        # executes a mission file in a loop
    ├── hospital_logistics.py    # items: spawn, pick up, carry, drop off, station lifecycle
    ├── fleet_monitor.py         # status table of all robots
    └── build_map.py             # ground-truth map builder
```

- **A robot is defined only in `docker-compose.yaml`** through the `ROBOT_*` variables of
  its service: name, home pose, size, color, cargo module. Its mission file is
  `config/missions/<ROBOT_NAME>.yaml`.
- **Missions** have:
  - `slots`: cargo positions on the robot
  - `stations`: map x/y in metres and heading in degrees, plus optional
    `supplies` / `consumes` / `transforms` item rules
  - `route`: a list of steps, each with a `task`, a `dwell` time and optional
    `pickup` / `dropoff` of items (e.g. `pickup: {clean_linen: 2}`)

  A leg that fails is retried after backing off 0.3 m and clearing the costmaps, and
  skipped if it still fails.
- **Lidar** is mounted on the front bumper at 0.2 m, low enough to see the other carts, with
  a 180° view. That's why the robots never drive backwards on their own.
- **Localization** is `amcl` against the generated map. Set `LOCALIZATION=fake` to use
  Gazebo ground truth instead.

## Adding a robot

1. Copy one of the robot services in `docker-compose.yaml` and give it a new service name,
   `container_name`, `ROS_HOSTNAME`, `ROBOT_NAME` and home pose.
2. Create `config/missions/<ROBOT_NAME>.yaml` (copy an existing one). Put stations on open
   floor: white areas of `maps/hospital.pgm`, at least about 0.5 m from walls.
3. `docker compose up -d`. No launch-file changes are needed.

## Rebuilding the map

The map comes from the Gazebo world: a static lidar probe is teleported over a 1 m grid and
every beam is ray-traced. Rebuild it only if you change the world. It takes about 7 minutes:

```bash
docker compose stop gazebo-hospital-sim linen-bot meal-bot waste-bot
docker compose run --rm --use-aliases --no-deps gazebo-hospital-sim \
  bash -c "source /root/catkin_ws/devel/setup.bash && roslaunch my_hospital_fleet build_map.launch"
```

The run ends with `REQUIRED process [build_map-3] has died!`. That's expected: the launch
stops once the map has been written.

## Notes

- The hospital world has a single floor, so the south kitchen stands in for the basement
  kitchen and the wards for the inpatient floors.
- With the GUI on, Gazebo renders in software through WSLg, so the simulation may run
  slower than real time. Everything uses sim time, so missions just take longer.
