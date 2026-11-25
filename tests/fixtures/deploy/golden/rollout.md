# Rollout plan

Outcome: **incomplete**. Target: `site`.

Each step switches exactly one robot from ROS 1 to ROS 2 while every other robot keeps its stack.

## Gates

| Robot | Stack | Verdict | Eligible | Reason |
| --- | --- | --- | --- | --- |
| alpha | `ros1_move_base` | PARTIAL | yes |  |
| bravo | `ros1_move_base` | PASS | yes |  |
| charlie | `ros1_move_base` | FAIL | no | verify_fail: scenario |
| delta | `ros2_nav2` | PASS | yes |  |

## Steps

### Step 1: switch bravo (PASS)

Preconditions:

- fleet_config succeeded for the current migration/fleet/fleet-profile.yaml
- bravo has the verdict PASS in migration/verification.json (sha256 abababababababababababababababababababababababababababababababab)
- bravo's bridge is running from migration/deploy/bridge/bravo.yaml
- every other robot reports state to Open-RMF

Switch:

1. stop bravo's bridge and its ROS 1 stack
2. start bravo's migrated ROS 2 stack from branch ros2-jazzy with migration/deploy/dds/fleet.env and the parameters in migration/deploy/qos/bravo.yaml

Health checks:

- bravo appears in the Open-RMF fleet state within 5 s
- no other robot's Open-RMF state pauses for more than 5 s
- one go-to-place task for bravo finishes within 300 s
- the checks above hold for the whole 600 s health window

Rollback trigger: any failed health check during the step.

Rollback:

1. stop bravo's ROS 2 stack
2. restore bravo's ROS 1 stack from branch main at baseline commit baseline0
3. restart bravo's bridge from migration/deploy/bridge/bravo.yaml
4. set navigation_stack: ros1_move_base for bravo in migration/fleet/fleet-profile.yaml and run fleet_config

Fleet during this step:

| Robot | Stack |
| --- | --- |
| alpha | `ros1_move_base` |
| bravo | `ros2_nav2` (switching) |
| charlie | `ros1_move_base` |
| delta | `ros2_nav2` |

After success:

- set navigation_stack: ros2_nav2 for bravo in migration/fleet/fleet-profile.yaml
- run fleet_config, then deploy; the rerun drops bravo's bridge and the next robot becomes step 1

### Step 2: switch alpha (PARTIAL)

Preconditions:

- step 1 (bravo) finished its 600 s health window without a rollback
- alpha has the verdict PARTIAL in migration/verification.json (sha256 abababababababababababababababababababababababababababababababab)
- alpha's bridge is running from migration/deploy/bridge/alpha.yaml
- every other robot reports state to Open-RMF

Switch:

1. stop alpha's bridge and its ROS 1 stack
2. start alpha's migrated ROS 2 stack from branch ros2-jazzy with migration/deploy/dds/fleet.env and the parameters in migration/deploy/qos/alpha.yaml

Health checks:

- alpha appears in the Open-RMF fleet state within 5 s
- no other robot's Open-RMF state pauses for more than 5 s
- one go-to-place task for alpha finishes within 300 s
- the checks above hold for the whole 600 s health window
- watch: replay: latency_ms

Rollback trigger: any failed health check during the step.

Rollback:

1. stop alpha's ROS 2 stack
2. restore alpha's ROS 1 stack from branch main at baseline commit baseline0
3. restart alpha's bridge from migration/deploy/bridge/alpha.yaml
4. set navigation_stack: ros1_move_base for alpha in migration/fleet/fleet-profile.yaml and run fleet_config

Fleet during this step:

| Robot | Stack |
| --- | --- |
| alpha | `ros2_nav2` (switching) |
| bravo | `ros2_nav2` |
| charlie | `ros1_move_base` |
| delta | `ros2_nav2` |

After success:

- set navigation_stack: ros2_nav2 for alpha in migration/fleet/fleet-profile.yaml
- run fleet_config, then deploy; the rerun drops alpha's bridge and the next robot becomes step 1

## Switched robots

- delta (PASS)

## Blocked robots

- charlie (FAIL): verify_fail: scenario. It stays on its current stack behind its bridge.

## Bridges

- alpha: `migration/deploy/bridge/alpha.yaml` with 5 topics
- bravo: `migration/deploy/bridge/bravo.yaml` with 5 topics
- charlie: `migration/deploy/bridge/charlie.yaml` with 5 topics

Renamed at the switch (bridged under the ROS 1 name):

- alpha: `/alpha/low_battery` becomes `/alpha/battery_low`
- bravo: `/bravo/low_battery` becomes `/bravo/battery_low`
- charlie: `/charlie/low_battery` becomes `/charlie/battery_low`

ROS 2 Jazzy runs on Ubuntu 24.04, which has no ROS 1 and no released ros1_bridge, so the bridge host needs a source-built bridge such as the bundled `ros1-bridge.Dockerfile`.

## Unsupported

These entries are listed as `unsupported`. Doctor ROS did not bridge or approximate them.

| Robot | Name | Kind | Reason | Detail |
| --- | --- | --- | --- | --- |
| alpha | `/alpha/cmd` | topic | `unsupported`: `type_mapping_missing` (no ROS 2 message type is known; record ros2_type in topics.yaml) | fleet_msgs/Command |
| alpha | `/alpha/move_base` | action | `unsupported`: `ros1_bridge_actions_unsupported` (ros1_bridge bridges topics and services, not actions) | move_base_msgs/MoveBaseAction -> nav2_msgs/action/NavigateToPose |
| alpha | `/fleet/manual_mode` | topic | `unsupported`: `type_mapping_missing` (no ROS 2 message type is known; record ros2_type in topics.yaml) | fleet profile access.manual_mode_topic: unknown type |
| bravo | `/bravo/cmd` | topic | `unsupported`: `type_mapping_missing` (no ROS 2 message type is known; record ros2_type in topics.yaml) | fleet_msgs/Command |
| bravo | `/bravo/move_base` | action | `unsupported`: `ros1_bridge_actions_unsupported` (ros1_bridge bridges topics and services, not actions) | move_base_msgs/MoveBaseAction -> nav2_msgs/action/NavigateToPose |
| bravo | `/fleet/manual_mode` | topic | `unsupported`: `type_mapping_missing` (no ROS 2 message type is known; record ros2_type in topics.yaml) | fleet profile access.manual_mode_topic: unknown type |
| charlie | `/charlie/cmd` | topic | `unsupported`: `type_mapping_missing` (no ROS 2 message type is known; record ros2_type in topics.yaml) | fleet_msgs/Command |
| charlie | `/charlie/move_base` | action | `unsupported`: `ros1_bridge_actions_unsupported` (ros1_bridge bridges topics and services, not actions) | move_base_msgs/MoveBaseAction -> nav2_msgs/action/NavigateToPose |
| charlie | `/fleet/manual_mode` | topic | `unsupported`: `type_mapping_missing` (no ROS 2 message type is known; record ros2_type in topics.yaml) | fleet profile access.manual_mode_topic: unknown type |

## Default settings

| Field | Value | Basis |
| --- | --- | --- |
| `discovery_range` | `SUBNET` | the default automatic discovery range of ROS 2 Jazzy (`jazzy_default_discovery`) |
| `health_window_s` | `600` | observe each switched robot for 10 minutes before the next step (`health_window`) |
| `rmw_implementation` | `rmw_fastrtps_cpp` | the default RMW implementation of ROS 2 Jazzy (`jazzy_default_rmw`) |
| `robots.alpha.ros_master_uri` | `http://localhost:11311` | the bridge runs on the robot, next to its roscore (`bridge_on_robot`) |
| `robots.bravo.ros_master_uri` | `http://localhost:11311` | the bridge runs on the robot, next to its roscore (`bridge_on_robot`) |
| `robots.charlie.ros_master_uri` | `http://localhost:11311` | the bridge runs on the robot, next to its roscore (`bridge_on_robot`) |
| `robots.delta.ros_master_uri` | `http://localhost:11311` | the bridge runs on the robot, next to its roscore (`bridge_on_robot`) |
| `rollout_order` | `[]` | the computed order: PASS robots before PARTIAL robots, each sorted by robot ID (`computed_order`) |
| `ros_domain_id` | `0` | the ROS 2 default domain ID (`ros2_default_domain`) |
| `state_timeout_s` | `5.0` | a robot's Open-RMF state may pause for at most 5 seconds (`state_timeout`) |
| `static_peers` | `[]` | no static discovery peers (`no_static_peers`) |
| `task_timeout_s` | `300` | the switched robot finishes one go-to-place task within 5 minutes (`task_timeout`) |

## Full-fleet rollback

Undo the completed steps in reverse order, each with its own rollback:

1. step 2 (alpha)
2. step 1 (bravo)

## Notes

- `qos/<robot_id>.yaml` sets `qos_overrides`; they apply only to nodes that enable QoS overriding.
- Robot control stays on the robots; deploy only wrote files.

## Blocking problems

None.
