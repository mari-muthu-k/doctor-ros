# Requirements Document

## Introduction

examples/hospital_fleets must leave doctor-ros fully converted to ROS 2 Jazzy, Gazebo Harmonic and Open-RMF, and the build stage must compile the whole fleet including the hospital world. On 1.1.3 colcon passes but nothing would run: four of five launch files are ROS 1, move_base_hospital.launch starts ROS 1 move_base and amcl, scripts call rospy APIs after `import rospy` was removed, URDF and world use Gazebo Classic plugins, and aws_robomaker_hospital_world has no jazzy release. Analyze plus migrate on a temporary copy reports 5 unresolved names and 57 TODOs.

## Glossary

- **Doctor_Ros**: The tool with analyze, migrate and build stages.
- **Analyzer**: The analyze stage of Doctor_Ros.
- **Migrator**: The migrate stage of Doctor_Ros.
- **Builder**: The build stage of Doctor_Ros, which runs in the Jazzy container.
- **Fleet**: The project under conversion, here examples/hospital_fleets.
- **In_Scope_Node**: A module-level node or `self` inside a Node class in a Python file.
- **Blocking_Node**: An In_Scope_Node that calls sleep, Rate, wait_for_message, a service call or waits for an action result.
- **Launch_Converter**: The part of the Migrator that converts ROS 1 launch files to ROS 2 XML launch files.
- **Gazebo_Converter**: The part of the Migrator that converts URDF, xacro and world files to Gazebo Harmonic.
- **Nav2_Params_File**: A Nav2 parameter YAML generated from move_base configuration.
- **Source_Table**: A data table in the Doctor_Ros package mapping a package name to a git URL, a pinned commit and port overlay files.
- **Vendored_Package**: A package listed in the Source_Table and built from source in the Fleet workspace.
- **Overlay**: Files shipped in Doctor_Ros that are applied on top of a Vendored_Package checkout.
- **Repos_File**: A vcs `.repos` file written into the Fleet.
- **TODO**: A marker in migrated output that needs manual action.
- **Unresolved_Name**: A topic or name the Analyzer cannot resolve.

## Requirements

### Requirement 1: Python rospy conversion

**User Story:** As a fleet maintainer, I want rospy calls converted to rclpy, so that migrated scripts run without manual edits.

#### Acceptance Criteria

1. WHEN an In_Scope_Node uses any of rospy.Time.now, Time construction, Duration construction, to_sec, is_zero, rospy.sleep, Rate, is_shutdown, on_shutdown, signal_shutdown, get_namespace, get_published_topics or wait_for_message, THE Migrator SHALL emit the corresponding rclpy equivalent for each use and SHALL emit zero TODO comments for those uses
2. WHEN an In_Scope_Node uses ServiceProxy, wait_for_service or a service call, THE Migrator SHALL emit an rclpy service client, a wait for service availability and an asynchronous or synchronous call for each use, and SHALL emit zero TODO comments for those uses
3. WHEN an In_Scope_Node catches ROSInterruptException or ServiceException, THE Migrator SHALL emit an except clause for the matching rclpy exception type for each catch and SHALL emit zero TODO comments for those catches
4. WHEN an In_Scope_Node calls init_node with anonymous=True, THE Migrator SHALL emit a node name made of the original name followed by a suffix that differs between two separate runs of the migrated script, and SHALL emit zero TODO comments for that call
5. WHEN an In_Scope_Node calls rospy.sleep or Rate.sleep, THE Migrator SHALL emit a sleep driven by the node clock, so that the sleep duration follows simulated time when use_sim_time is true
6. WHEN a file contains a Blocking_Node, THE Migrator SHALL emit code that spins the node in an executor running on a background thread, so that subscriber, timer and service callbacks continue to run while the main thread is blocked
7. WHEN a publisher or subscriber has no queue_size, THE Migrator SHALL emit queue depth 10 and a note comment stating that the default depth was applied, and SHALL emit zero TODO comments for that publisher or subscriber
8. WHEN a file uses the move_base SimpleActionClient with send_goal, wait_for_server, wait_for_result with timeout, get_state compared with GoalStatus.SUCCEEDED, get_goal_status_text or cancel_goal, THE Migrator SHALL emit a NavigateToPose ActionClient that provides each of those operations with the same timeout value and the same success and failure outcomes as the original
9. THE Migrator SHALL emit no reference to any name whose import the Migrator removed, so that the migrated file raises zero NameError and zero unresolved-name errors at import time
10. IF an In_Scope_Node uses a rospy construct not listed in criteria 1 to 8, THEN THE Migrator SHALL leave the construct in place, emit a TODO comment on the line above it and report the construct in the migration output, and SHALL continue migrating the remainder of the file

### Requirement 2: Topic name templates

**User Story:** As a fleet maintainer, I want dynamic topic names resolved, so that analysis reports no false unresolved names.

#### Acceptance Criteria

1. WHEN the Analyzer parses a topic name built with `%` formatting, `str.format`, or an f-string from a loop variable or a parameter, THE Analyzer SHALL record the topic name as a template in which each substituted variable is replaced by a placeholder named after that variable, such as `/{cart}/amcl_pose`
2. WHEN a topic name is recorded as a template, THE Analyzer SHALL exclude it from the Unresolved_Name count
3. IF a topic name is built from an expression that is not a loop variable, a parameter, or a literal (such as the return value of a function call), THEN THE Analyzer SHALL count the topic name as one Unresolved_Name and SHALL NOT record it as a template
4. IF a topic name contains more than one substituted variable, THEN THE Analyzer SHALL record one template containing one placeholder per variable, in the order the variables appear in the topic name
5. WHEN the same template is recorded more than once in a single analysis run, THE Analyzer SHALL report the template once

### Requirement 3: Launch file conversion

**User Story:** As a fleet maintainer, I want every launch file converted, so that the fleet starts with ros2 launch.

#### Acceptance Criteria

1. WHEN the Fleet contains a ROS 1 launch file, THE Launch_Converter SHALL write exactly one ROS 2 XML launch file for it, with the same base name as the source file, in the same package.
2. WHEN a launch file uses an include of a file in the Fleet package, THE Launch_Converter SHALL emit a ROS 2 include that references the converted ROS 2 launch file and passes every argument given in the original include.
3. WHEN a launch file includes the gazebo_ros empty_world launch file, THE Launch_Converter SHALL emit an include of the ros_gz_sim gz_sim.launch.py file with a gz_args argument that carries the original world and GUI settings.
4. WHEN a launch file uses an inline rosparam list or dict, or a rosparam load of a YAML file, THE Launch_Converter SHALL emit ROS 2 parameters with the same names and values as the source.
5. IF a rosparam load references a YAML file that does not exist or cannot be parsed, THEN THE Launch_Converter SHALL skip that rosparam element, report the file name and the reason, add the element to the TODO list, and continue converting the rest of the launch file.
6. WHEN a launch file declares a parameter outside a node, THE Launch_Converter SHALL map use_sim_time to a set_parameter element, and SHALL map robot_description to a parameter of a robot_state_publisher node whose value is produced by the same `$(command)` substitution as the source.
7. WHEN a launch file uses group ns, required, `$(eval)`, `$(arg)` or `$(find)`, THE Launch_Converter SHALL emit the ROS 2 equivalent of each, with `required="true"` becoming an on_exit shutdown action on that node.
8. WHEN a launch file starts gazebo_ros spawn_model, THE Launch_Converter SHALL emit a ros_gz_sim create node that keeps the original model name, model source and initial pose.
9. WHEN a launch file starts map_server, THE Launch_Converter SHALL emit a nav2_map_server node and a nav2 lifecycle manager node that lists nav2_map_server as a managed node.
10. WHEN a launch file starts amcl, THE Launch_Converter SHALL emit a nav2_amcl node whose parameters use the Nav2 names for every amcl parameter that has a Nav2 equivalent.
11. WHEN a launch file starts move_base, THE Launch_Converter SHALL emit a nav2_bringup navigation include that sets the original namespace and the path of the Nav2_Params_File.
12. WHEN a launch file starts move_base, THE Launch_Converter SHALL generate the Nav2_Params_File from the move_base costmap and planner YAML files, mapping DWA to DWB and carrying over the footprint, frames, inflation and observation sources with their original values.
13. IF a move_base key has no Nav2 mapping, THEN THE Launch_Converter SHALL report the key name and the source file, add the key to the TODO list, and omit it from the Nav2_Params_File without stopping the conversion.
14. WHEN the Migrator renames a file, THE Migrator SHALL update every reference to the old name in every file of the Fleet, so that zero references to the old name remain after the rename.
15. IF the Launch_Converter cannot convert a launch file, THEN THE Launch_Converter SHALL report the file name and the reason, leave the source file unchanged, add the file to the TODO list, and continue with the remaining launch files.

### Requirement 4: Gazebo Harmonic conversion

**User Story:** As a fleet maintainer, I want URDF and worlds converted to Harmonic, so that simulation runs on Jazzy.

#### Acceptance Criteria

1. WHEN a URDF or xacro file contains a Gazebo Classic diff drive plugin, a Gazebo Classic laser plugin, or a `Gazebo/<Color>` material reference, THE Gazebo_Converter SHALL replace each such element with its Gazebo Harmonic equivalent system, sensor or material and SHALL leave no Gazebo Classic plugin or `Gazebo/<Color>` reference in the output file
2. WHEN a URDF or xacro file for a robot is converted, THE Gazebo_Converter SHALL generate one ros_gz_bridge YAML configuration for that robot containing exactly one entry each for the cmd_vel, odom, tf, scan and clock topics
3. WHEN a world sdf file is converted, THE Gazebo_Converter SHALL replace Gazebo Classic system plugins with Harmonic system plugins and SHALL retain the sun and ground_plane models in the output world
4. WHEN a world sdf file references a model by a Gazebo Classic model URI and no Fleet workspace package or Vendored_Package provides that model, THE Gazebo_Converter SHALL rewrite that URI to a Fuel model URI
5. IF a Fleet workspace package or Vendored_Package provides a model referenced by a Gazebo Classic model URI in a world sdf file, including every aws_robomaker_* model and every Fuel model that the vendored aws_robomaker_hospital_world installs, THEN THE Gazebo_Converter SHALL keep the model:// URI unchanged so that the model resolves through GZ_SIM_RESOURCE_PATH
6. WHEN Python code uses gazebo_msgs model_states or set_model_state and a ros_gz mapping exists for it, THE Migrator SHALL replace the usage with the mapped ros_gz equivalent
7. IF no ros_gz mapping exists for a gazebo_msgs topic or service, THEN THE Migrator SHALL leave the original code unchanged and SHALL insert a TODO comment on the line above it naming the gazebo_msgs topic or service and the ros_gz_bridge topic or service to configure
8. IF the Gazebo_Converter cannot parse an input URDF, xacro or sdf file, THEN THE Gazebo_Converter SHALL leave the input file unchanged, write no output file, and report an error identifying the file and the parse failure

### Requirement 5: Vendored dependencies

**User Story:** As a fleet maintainer, I want dependencies without a Jazzy release built from pinned sources, so that the Fleet builds.

#### Acceptance Criteria

1. THE Source_Table SHALL list, for each Vendored_Package, exactly one git URL, exactly one pinned commit identified by a full 40-character hexadecimal SHA, and zero or more Overlay files
2. THE Source_Table SHALL include aws_robomaker_hospital_world from https://github.com/aws-robotics/aws-robomaker-hospital-world, branch ros2, commit 7161eb8448f5cba6a469da7a79ae5d660b0b7f58
3. THE Overlay for aws_robomaker_hospital_world SHALL remove the gazebo_ros configure-time requirement and the pip configure-time requirement from the package's CMakeLists
4. WHEN the Builder builds aws_robomaker_hospital_world, THE Overlay SHALL download the Fuel models listed in the package's CMakeLists from fuel.gazebosim.org using only the Python standard library
5. IF a Fuel model download fails for any reason (network error, non-success response, or incomplete file), THEN THE Overlay SHALL terminate the build with a non-zero exit status and an error message that names the model that failed
6. WHEN aws_robomaker_hospital_world is installed, THE Overlay SHALL install its models, worlds and downloaded Fuel models into the package's install share directory, and SHALL install an environment hook that appends the installed model and Fuel model directories to GZ_SIM_RESOURCE_PATH without removing existing entries
7. WHEN the Fleet depends on a Vendored_Package, THE Migrator SHALL write a Repos_File in the Fleet that contains the git URL and pinned commit of each such Vendored_Package from the Source_Table
8. WHEN the Fleet depends on a Vendored_Package, THE Analyzer SHALL mark the dependency as "vendored" and SHALL NOT mark it as "not on Jazzy", in both the analysis output and the changes output
9. WHEN the Builder runs, THE Builder SHALL clone each Vendored_Package at its pinned commit into the container workspace, apply its Overlay files, and build it together with the Fleet using colcon
10. IF cloning a Vendored_Package at its pinned commit fails, or an Overlay file does not apply cleanly, THEN THE Builder SHALL stop before the colcon build, exit with a non-zero status, and report an error naming the Vendored_Package and the failed step

### Requirement 6: Docker conversion

**User Story:** As a fleet maintainer, I want the Dockerfile and compose file converted, so that the fleet container runs on Jazzy.

#### Acceptance Criteria

1. WHEN the Fleet contains a Dockerfile, THE Migrator SHALL change every base image reference (each FROM instruction) to the Jazzy base image
2. WHEN the Fleet contains a Dockerfile, THE Migrator SHALL rename every ros-noetic-* apt package to its ros-jazzy-* equivalent through the rename table
3. WHEN the Fleet contains a Dockerfile, THE Migrator SHALL replace every catkin build command with a colcon build command and add the Vendored_Package sources to the image build context so that they are built by colcon
4. WHEN the Fleet contains a docker-compose.yaml, THE Migrator SHALL remove every roscore service and every ROS_MASTER_URI environment entry, and SHALL replace every roslaunch command with the equivalent ros2 launch command
5. IF a ros-noetic-* apt package in the Dockerfile has no entry in the rename table, THEN THE Migrator SHALL leave that package line unchanged, flag it in the migration report as unmapped, and continue converting the remaining Dockerfile content
6. IF the Dockerfile or docker-compose.yaml cannot be parsed, THEN THE Migrator SHALL leave that file unmodified, record a parse error in the migration report identifying the file, and continue converting the remaining Fleet files

### Requirement 7: Build verification

**User Story:** As a fleet maintainer, I want build success to mean the fleet is converted, so that a green build is trustworthy.

#### Acceptance Criteria

1. WHEN colcon finishes with exit code 0, THE Builder SHALL run py_compile, in the same container as the colcon build, on every Fleet Python file (every file with the .py extension in a Fleet package, excluding Vendored_Packages)
2. IF py_compile reports a syntax error in any Fleet Python file, THEN THE Builder SHALL fail the build with a non-zero exit code and SHALL list each failing file path and its error in the build output
3. WHEN colcon finishes with exit code 0, THE Builder SHALL scan every Fleet Python file, and every Fleet package.xml, CMakeLists.txt and launch file, for references to rospy, actionlib or tf (as an import, a dependency declaration or a package name, excluding tf2 and tf2_ros)
4. IF the scan finds one or more references to rospy, actionlib or tf, THEN THE Builder SHALL fail the build with a non-zero exit code and SHALL list each offending file path and line number in the build output
5. WHEN colcon finishes with exit code 0, THE Builder SHALL load every Fleet launch file with the ROS 2 launch parser
6. IF the ROS 2 launch parser fails to load any Fleet launch file, THEN THE Builder SHALL fail the build with a non-zero exit code and SHALL list each failing file path and its parser error in the build output
7. IF colcon finishes with a non-zero exit code, THEN THE Builder SHALL fail the build with a non-zero exit code and SHALL NOT report success
8. THE Builder SHALL report success only IF colcon exits with code 0, the checks in criteria 1, 3 and 5 report zero failures, and rosdep resolves every build and exec key of every Fleet package, counting each of the Vendored_Packages as a workspace package, so that its keys are not resolved through rosdep
9. IF rosdep cannot resolve one or more build or exec keys, THEN THE Builder SHALL fail the build with a non-zero exit code and SHALL list each unresolved key and the package that declares it in the build output

### Requirement 8: Stage results and TODO tracking

**User Story:** As a fleet maintainer, I want accurate stage results, so that I know what remains.

#### Acceptance Criteria

1. WHEN the Analyzer finishes a run, THE Analyzer SHALL report success IF the Unresolved_Name count is 0
2. IF the Unresolved_Name count is greater than 0 WHEN the Analyzer finishes a run, THEN THE Analyzer SHALL report the incomplete outcome, SHALL state the Unresolved_Name count, and SHALL list each Unresolved_Name
3. WHEN the Migrator finishes a run, THE Migrator SHALL report success IF the TODO count is 0
4. IF the TODO count is greater than 0 WHEN the Migrator finishes a run, THEN THE Migrator SHALL report the incomplete outcome, SHALL report the TODO count and SHALL list each open TODO with its file and line number
5. WHEN a TODO is resolved in the Fleet after migration and the next stage starts, THE Doctor_Ros SHALL exclude that TODO from the open TODOs reported by that stage, and SHALL include every TODO that remains unresolved
6. WHEN analyze, migrate and build run in order on a fresh copy of examples/hospital_fleets in the Jazzy container, THE Doctor_Ros SHALL report analyze success and build success with hospital_fleets and aws_robomaker_hospital_world compiled, and SHALL leave only TODOs that need fleet-specific judgement
7. WHEN the full test suite runs, THE Doctor_Ros SHALL pass every test, including at least one test for each new conversion rule
