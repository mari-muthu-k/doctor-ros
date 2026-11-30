# Requirements Document

## Introduction

This document defines the local dashboard: a web page served from the user's own computer by the new command `doctor-ros start`. It lists the fleets found locally, shows whether each fleet is ROS 1 or ROS 2 and whether its containers are running, and shows the migration report, the patient chart and the Kiro credits spent on each fleet. For a ROS 2 fleet, a later phase adds the Open-RMF web dashboard, goals for robots and robot editing.

The feature is delivered in two phases.

- **Phase 1 (built now):** Requirements 1 to 10. The command, the server, the Dashboard page, the fleet page shell, the report, the patient chart and the credits.
- **Phase 2 (specified, not built now):** Requirements 11 to 14. The Open-RMF fleet view with a start button, sending goals, and editing robots. Phase 2 starts with getting a generated ROS 2 fleet to come up, because the generated fleet demo has not been run yet.

Constraints for both phases: the server uses the Python standard library and static HTML and JavaScript files shipped as package data, adds no runtime dependency, adds no MCP tool and does not change the package version.

## Glossary

- **Dashboard_Server**: The local HTTP server started by `doctor-ros start`.
- **Start_Command**: The CLI command `doctor-ros start`.
- **Dashboard_Page**: The page at `/` that lists the discovered fleets.
- **Fleet_Page**: The page for one discovered fleet, at `/fleet/<fleet_id>`.
- **Start_Folder**: The folder from which the Start_Command is run, or the folder given with `-r` or `--repository`.
- **Example_Fleets_Location**: The folder holding the example fleets used by the automated tests. It is the value of the environment variable `DOCTOR_ROS_EXAMPLE_FLEETS`, or the `examples/` folder (a Git submodule of the example-fleets repository) of this repository when the variable is unset.
- **Fleet**: A folder that has a compose file and at least one ROS package, or a folder for which Doctor ROS has recorded migration state.
- **Discovered_Fleet**: A Fleet found by the Fleet_Scanner. Only a Discovered_Fleet can be shown or acted on.
- **Fleet_Scanner**: The part of the Dashboard_Server that finds Fleets under the Start_Folder.
- **Compose_File**: A file named `docker-compose.yaml`, `docker-compose.yml`, `compose.yaml` or `compose.yml` in the fleet folder.
- **ROS_Package**: A folder containing a `package.xml` file.
- **Migration_State**: The state record that Doctor ROS keeps under the Git directory for a fleet folder, holding the source branch, the migration branch and the baseline commit.
- **Migration_Branch**: The Git branch named in the Migration_State.
- **Migrated_Fleet**: A Fleet whose Migration_State names a Migration_Branch that exists locally and whose Migration_Branch history has a stage commit with the subject `migrate: success`.
- **ROS_Label**: The text `ROS 2` for a Migrated_Fleet and `ROS 1` for every other Discovered_Fleet.
- **Live_Status**: One of `running`, `stopped`, `partly running` or `unknown`, derived from the service states reported by Docker Compose.
- **Running_Count**: The number of robot services of a Discovered_Fleet that Docker Compose reports as running.
- **Robot_Service**: A Compose service of the Fleet that starts a robot.
- **Report_File**: The file `migration/report.html` on the Migration_Branch, under the fleet folder.
- **Chart_File**: The file `migration/patient-chart.html` on the Migration_Branch, under the fleet folder.
- **Credits_File**: The per-fleet usage file in which the user records Kiro credits.
- **Credit_Entry**: One record in the Credits_File with a date, a stage or task name, a credits amount and a note.
- **Packaged_Logo**: The Doctor ROS logo shipped as package data in `doctor_ros/data/doctor-ros-mark.svg`.
- **Palette**: The colours doom green `#123524`, mint `#4CC38A`, bone `#EDF2EF` and ink `#0B0F0D`.
- **Web_Assets**: The static HTML, CSS and JavaScript files shipped as package data in `doctor_ros`.
- **RMF_Web**: The Open-RMF web dashboard (`rmf-web`) consisting of an api-server container and a dashboard container.
- **Migration_Worktree**: A Git worktree of the Migration_Branch used to run a Migrated_Fleet while the source branch stays checked out.
- **Fleet_Profile**: The file `migration/fleet/fleet-profile.yaml` of a fleet.
- **Goal**: An Open-RMF task that sends a robot to a place or runs a mission.

## Requirements

### Requirement 1: Start the dashboard from the command line (Phase 1)

**User Story:** As a fleet operator, I want to run `doctor-ros start` in a fleet folder, so that I get a local dashboard in my browser.

#### Acceptance Criteria

1. WHEN the user runs the Start_Command without the option `--port`, THE Dashboard_Server SHALL listen on 127.0.0.1 at port 8765.
2. WHERE the option `--port <number>` is given with an integer from 1 to 65535, THE Dashboard_Server SHALL listen on that port instead of port 8765.
3. WHEN the Dashboard_Server is listening, THE Start_Command SHALL print the address `http://127.0.0.1:<port>/` to standard output within 5 seconds of the command start.
4. WHEN the Dashboard_Server is listening, THE Start_Command SHALL open that address in the default web browser.
5. WHEN the user presses Ctrl+C, THE Start_Command SHALL stop the Dashboard_Server, release the port within 5 seconds and exit with status 0.
6. IF the port is already in use, THEN THE Start_Command SHALL print an error message that names the port and states that it is in use, exit with a non-zero status and start no Dashboard_Server.
7. IF the value of `--port` is not an integer from 1 to 65535, THEN THE Start_Command SHALL print an error message that names the invalid value and states the allowed range, exit with a non-zero status and start no Dashboard_Server.
8. IF the default web browser cannot be opened, THEN THE Start_Command SHALL keep the Dashboard_Server running, print the address `http://127.0.0.1:<port>/` and print a message stating that the browser could not be opened.
9. WHEN the Start_Command is registered, THE doctor-ros CLI SHALL list `start` as a command, leave the `doctor-ros-mcp` tool list unchanged and leave the package version unchanged.
10. THE Dashboard_Server SHALL use only the Python standard library for HTTP serving, and THE doctor-ros package SHALL declare no new runtime dependency.

### Requirement 2: Local-only access and restricted actions (Phase 1 and Phase 2)

**User Story:** As a fleet operator, I want the dashboard reachable only from my computer and limited to known fleets, so that no other machine or web page can run commands through it.

#### Acceptance Criteria

1. THE Dashboard_Server SHALL bind only to the address 127.0.0.1.
2. IF a request carries a `Host` header whose host is not `127.0.0.1` or `localhost`, or carries no `Host` header, THEN THE Dashboard_Server SHALL reject the request with status 403 and perform no action. The port in the `Host` header SHALL be ignored for this check.
3. IF a request that changes state (HTTP method POST, PUT, PATCH or DELETE) carries an `Origin` header that differs from `http://127.0.0.1:<port>` and from `http://localhost:<port>`, where `<port>` is the port the Dashboard_Server listens on, THEN THE Dashboard_Server SHALL reject the request with status 403 and perform no action.
4. WHEN a request names a `fleet_id` of a Discovered_Fleet, THE Dashboard_Server SHALL accept an action for that Fleet only.
5. IF a request names a `fleet_id` that is not a Discovered_Fleet, THEN THE Dashboard_Server SHALL respond with status 404, perform no action and run no external command.
6. THE Dashboard_Server SHALL build each external command from a fixed list of command templates, and SHALL NOT build any part of a command (program name, argument or working folder) from text that the browser sends, other than the `fleet_id` used to select a Discovered_Fleet.
7. IF a request uses an HTTP method that a route does not support, THEN THE Dashboard_Server SHALL respond with status 405 and perform no action.
8. WHILE Phase 1 is the built scope, THE Dashboard_Server SHALL perform no action other than creating a missing Credits_File, and SHALL respond with status 405 to every request that changes state.

### Requirement 3: Fleet discovery (Phase 1)

**User Story:** As a fleet operator, I want the dashboard to find my fleets by itself, so that I do not register them by hand.

#### Acceptance Criteria

1. WHEN the Start_Command starts, THE Fleet_Scanner SHALL examine the Start_Folder (depth 0) and each of its subfolders down to a depth of 2, and SHALL NOT examine folders at depth 3 or deeper.
2. WHEN a folder has a Compose_File and at least one ROS_Package in the folder or in any of its subfolders, at any depth, THE Fleet_Scanner SHALL record the folder as a Discovered_Fleet.
3. WHEN Doctor ROS has recorded Migration_State for a folder, THE Fleet_Scanner SHALL record the folder as a Discovered_Fleet even when the folder has no Compose_File.
4. THE Fleet_Scanner SHALL skip folders whose names start with a dot and folders named `node_modules`, `build`, `install` or `log`, and SHALL NOT descend into them.
5. THE Fleet_Scanner SHALL give each Discovered_Fleet a `fleet_id` that is unique among the Discovered_Fleets and stable across restarts of the Dashboard_Server for the same folder path.
6. WHEN the Dashboard_Page is requested, THE Fleet_Scanner SHALL rescan the Start_Folder before the response is sent, so that a fleet folder added or removed since the last request is reflected in that response.
7. WHEN the Start_Folder is the Example_Fleets_Location, THE Fleet_Scanner SHALL record `my_hospital_fleet` as a Discovered_Fleet, and SHALL record `hospital_fleets` as a Discovered_Fleet when the folder `hospital_fleets` exists in the Example_Fleets_Location.
8. IF a folder cannot be read, THEN THE Fleet_Scanner SHALL skip that folder, record no Discovered_Fleet for it, and continue with the remaining folders without stopping the Dashboard_Server.
9. IF the Start_Folder does not exist or cannot be read, THEN THE Start_Command SHALL print an error message that names the Start_Folder and exit with a non-zero status without starting the Dashboard_Server.
10. WHEN a folder is recorded as a Discovered_Fleet, THE Fleet_Scanner SHALL NOT also record its subfolders as separate Discovered_Fleets unless each subfolder itself meets criterion 2 or 3.

### Requirement 4: Dashboard page and fleet rows (Phase 1)

**User Story:** As a fleet operator, I want one page that lists my fleets with their migration status and live status, so that I see the state of everything at a glance.

#### Acceptance Criteria

1. WHEN the Dashboard_Page is requested, THE Dashboard_Server SHALL show one row for each Discovered_Fleet, ordered by fleet name in ascending case-insensitive alphabetical order, and SHALL order fleets with equal names by fleet folder path.
2. THE Dashboard_Page SHALL show in each row the fleet name, the fleet folder path, the ROS_Label, the Live_Status and the Running_Count as a whole number from 0 to the number of Robot_Services of that fleet.
3. THE Dashboard_Page SHALL show each ROS_Label and each Live_Status as text, in addition to any colour.
4. THE Dashboard_Page SHALL link each row to the Fleet_Page of that fleet.
5. THE Dashboard_Server SHALL derive the ROS_Label from the Migration_State and the Migration_Branch history, and SHALL leave the working tree, the index and the checked-out branch of the repository unchanged.
6. IF the Migration_State of a fleet cannot be read, THEN THE Dashboard_Page SHALL show the ROS_Label `ROS 1` for that fleet together with the text `state unreadable`, and SHALL still show the other rows.
7. IF the Migration_Branch history of a fleet cannot be read by Git, THEN THE Dashboard_Page SHALL show the ROS_Label `ROS 1` for that fleet together with the text `history unreadable`, and SHALL still show the other rows.
8. WHEN no Discovered_Fleet exists, THE Dashboard_Page SHALL show the text `No fleets found in <Start_Folder>` with the Start_Folder path and no fleet rows.
9. WHEN the Dashboard_Page is requested, THE Dashboard_Server SHALL respond with the complete page, including the Live_Status of every row, within 15 seconds.

### Requirement 5: Live status from Docker Compose (Phase 1)

**User Story:** As a fleet operator, I want to see whether a fleet is running and how many robots are up, so that I know what is live.

#### Acceptance Criteria

1. WHEN the Dashboard_Page is requested, THE Dashboard_Server SHALL query Docker Compose once for each Discovered_Fleet that has a Compose_File, and SHALL read the state of every Robot_Service of that fleet.
2. WHEN a fleet has at least 1 Robot_Service and every Robot_Service of the fleet is reported by Docker Compose as running, THE Dashboard_Server SHALL set the Live_Status to `running`.
3. WHEN a fleet has at least 1 Robot_Service and no Robot_Service of the fleet is reported by Docker Compose as running, THE Dashboard_Server SHALL set the Live_Status to `stopped`.
4. WHEN at least 1 and fewer than all Robot_Services of a fleet are reported by Docker Compose as running, THE Dashboard_Server SHALL set the Live_Status to `partly running`.
5. THE Dashboard_Server SHALL set the Running_Count to the number of Robot_Services that Docker Compose reports as running, from 0 up to the number of Robot_Services of the fleet.
6. IF Docker Compose is not installed, does not answer within 10 seconds or returns an error, THEN THE Dashboard_Server SHALL set the Live_Status of that fleet to `unknown` and the Running_Count to 0, and SHALL still show the rows of the other fleets.
7. IF a fleet has a Compose_File and Docker Compose reports no Robot_Service for it, THEN THE Dashboard_Server SHALL set the Live_Status of that fleet to `unknown` and the Running_Count to 0.
8. WHEN a fleet has no Compose_File, THE Dashboard_Server SHALL set its Live_Status to `unknown` and its Running_Count to 0 without running a Docker Compose command.
9. WHEN the Dashboard_Page is requested for more than 1 fleet, THE Dashboard_Server SHALL run the Docker Compose queries of the fleets in parallel, so that the Dashboard_Page response is complete no later than 12 seconds after the request, regardless of how many fleets are slow.

### Requirement 6: Look, logo and offline pages (Phase 1)

**User Story:** As a fleet operator, I want the dashboard to look like the patient chart, so that Doctor ROS feels like one product.

#### Acceptance Criteria

1. THE Dashboard_Server SHALL render every page with the Palette: doom green `#123524` or ink `#0B0F0D` as the page background colour, mint `#4CC38A` for accents (links, borders and status markers) and bone `#EDF2EF` for body text.
2. THE Dashboard_Server SHALL show the Packaged_Logo in the header of every page, including the 404 page, read from the `doctor_ros` package data and not from the working directory or from `assets/`.
3. IF the Packaged_Logo is missing or unreadable, THEN THE Dashboard_Server SHALL show the text `Doctor ROS` in the header in place of the logo, SHALL still serve the page with status 200 and SHALL leave the rest of the page unchanged.
4. THE Dashboard_Server SHALL read every Web_Asset from package data and SHALL NOT read any Web_Asset from the working directory or from the Start_Folder.
5. THE Dashboard_Server SHALL serve pages in which no `href`, `src`, `action` or CSS `url()` value starts with `http:`, `https:` or `//`, and which load no web font and no content delivery network resource, so that every page renders completely with no internet connection.
6. THE Dashboard_Server SHALL use a text colour with a WCAG 2.1 contrast ratio of at least 4.5:1 against its background colour for every piece of text on every page.
7. THE wheel distribution and the source distribution of doctor-ros SHALL each contain every Web_Asset and the Packaged_Logo.
8. WHEN the Dashboard_Server is asked for a Web_Asset that is missing from package data, THE Dashboard_Server SHALL respond with status 404 and SHALL keep serving other requests.

### Requirement 7: Fleet page shell (Phase 1)

**User Story:** As a fleet operator, I want a page per fleet, so that I can open the details of one fleet.

#### Acceptance Criteria

1. WHEN the Fleet_Page of a Discovered_Fleet is requested, THE Dashboard_Server SHALL respond with status 200 and a page that shows the fleet name, the fleet folder path, the ROS_Label, the Live_Status, the Running_Count and a link back to the Dashboard_Page.
2. WHEN the Fleet_Page of a Discovered_Fleet is requested, THE Dashboard_Server SHALL include in the page a section for the report and the patient chart (Requirement 8), a section for the credits (Requirement 9) and a section reserved for the Open-RMF view (Requirement 12), each as a tab (Report, Patient chart, Kiro credits, Open-RMF) with a visible label; the Report tab is selected by default and the tabs work without script.
3. WHILE the Open-RMF view is not built, THE Fleet_Page SHALL show in the reserved section the text `Live Open-RMF map, goals and robot edits are coming next.`.
4. WHILE the Open-RMF view is not built, IF the fleet is not a Migrated_Fleet, THEN THE Fleet_Page SHALL show in the reserved section the text `Migrate this fleet to ROS 2 Jazzy first.` in addition to the text required by criterion 3.
5. IF the `fleet_id` in the address is not a Discovered_Fleet, THEN THE Dashboard_Server SHALL respond with status 404 and a page that links to the Dashboard_Page, and SHALL perform no action.
6. WHEN the Fleet_Page is requested, THE Dashboard_Server SHALL show the same ROS_Label, Live_Status and Running_Count that the Dashboard_Page shows for that fleet, derived by the rules of Requirements 4 and 5.
7. IF the Live_Status query of Requirement 5 fails or exceeds its 10 second limit, THEN THE Fleet_Page SHALL show the Live_Status `unknown` and the Running_Count 0, and SHALL still show the other sections.
8. WHEN the user follows the link back to the Dashboard_Page, THE Dashboard_Server SHALL respond with the Dashboard_Page at `/`.

### Requirement 8: Report and patient chart from the migration branch (Phase 1)

**User Story:** As a fleet operator, I want to read the generated report and patient chart in the dashboard, so that I see the migration result without checking out the migration branch.

#### Acceptance Criteria

1. WHEN the Fleet_Page of a Discovered_Fleet whose Migration_State names a Migration_Branch is requested, THE Dashboard_Server SHALL read the Report_File and the Chart_File from the tip commit of the Migration_Branch with Git object access.
2. THE Dashboard_Server SHALL leave the checked-out branch, the index and the working tree of the repository unchanged while reading the Report_File and the Chart_File.
3. THE Fleet_Page SHALL show the Report_File and the Chart_File each in its own frame with the sandbox attribute set to the empty value, so that the generated HTML cannot run scripts or reach the dashboard.
4. THE Fleet_Page SHALL show the name of the Migration_Branch and the 7-character short commit hash of the commit from which each file was read.
5. IF the Report_File or the Chart_File does not exist on the Migration_Branch, THEN THE Fleet_Page SHALL show the text `Not generated yet` for that file and still show the other file.
6. IF the fleet has no Migration_State, THEN THE Fleet_Page SHALL show the text `No migration yet` with the guidance `Ask Kiro to migrate this fleet with the Doctor ROS power. The report and patient chart show up here after the first stage commit.` in place of both files and SHALL NOT run any Git read of a Migration_Branch.
7. IF the Migration_State names a Migration_Branch that does not exist locally or Git cannot read the Migration_Branch, THEN THE Fleet_Page SHALL show the Git error text in place of both files, still show the credits, and respond with status 200.
8. THE Dashboard_Server SHALL serve each file with the response header `Content-Security-Policy: sandbox` and the content type `text/html; charset=utf-8`.
9. IF a Report_File or Chart_File is larger than 5 MiB, THEN THE Fleet_Page SHALL show the text `File too large to show` for that file, SHALL NOT load its content, and still show the other file.
10. IF the Git read of a file does not finish within 10 seconds, THEN THE Fleet_Page SHALL show the text `Git read timed out` for that file and still show the other file and the credits.

### Requirement 9: Kiro credits per fleet (Phase 1)

**User Story:** As a fleet operator, I want to see the Kiro credits spent on a fleet, so that I know what the migration costs.

#### Acceptance Criteria

1. THE Credits_File SHALL hold a list of at most 1,000 Credit_Entry records, each with a date in the form `YYYY-MM-DD` that is a real calendar date, a stage or task name of 1 to 100 characters, a credits amount that is a number from 0 to 999,999.99 with at most 2 decimal places, and a note of 0 to 500 characters.
2. THE Dashboard_Server SHALL keep the Credits_File in a location that does not add an untracked or modified file to the Git working tree of the fleet.
3. WHEN the Fleet_Page is requested, THE Dashboard_Server SHALL show the total of the credits amounts of the valid Credit_Entry records and the list of Credit_Entry records ordered by date, newest first, with entries of equal date shown in the order they appear in the Credits_File.
4. THE Fleet_Page SHALL show the total as a number with 2 decimal places followed by a space and the word `credits`.
5. WHEN the Fleet_Page is requested and the Credits_File does not exist, THE Dashboard_Server SHALL create the Credits_File as an empty template that explains the entry fields, and SHALL show a total of `0.00 credits` and the path of the file.
6. IF a Credit_Entry is not valid, THEN THE Fleet_Page SHALL show that entry as `Invalid entry` with its 1-based position in the file, leave it out of the total and still show the valid entries.
7. IF the Credits_File cannot be parsed, THEN THE Fleet_Page SHALL show a parse error that names the file path, show a total of `0.00 credits`, leave the Credits_File unchanged and still show the other sections of the Fleet_Page.
8. IF the Credits_File cannot be created because the location is not writable, THEN THE Fleet_Page SHALL show an error that names the file path, show a total of `0.00 credits` and still show the other sections of the Fleet_Page.
9. THE Credits_File template, the Fleet_Page and every dashboard response SHALL contain credits amounts only, and SHALL contain no token count and no model name.
10. IF a Credit_Entry contains a field other than date, stage or task name, credits and note, THEN THE Dashboard_Server SHALL ignore that field, SHALL NOT show its content, and SHALL still count the entry when its four defined fields are valid.
11. FOR ALL valid sets of Credit_Entry records, writing the Credits_File template with those entries and then reading the Credits_File SHALL produce the same entries in the same order (round-trip property).

### Requirement 10: Verification on the example fleets (Phase 1)

**User Story:** As a maintainer, I want automated checks against the example fleets, so that I know discovery and the pages work on real fleet folders.

#### Acceptance Criteria

1. WHEN the Fleet_Scanner runs on the Example_Fleets_Location, THE automated tests SHALL confirm that the set of Discovered_Fleets contains `my_hospital_fleet`, and contains `hospital_fleets` when the folder `hospital_fleets` exists in the Example_Fleets_Location, each with a distinct `fleet_id`.
2. WHEN the Dashboard_Server runs on the Example_Fleets_Location, THE automated tests SHALL confirm that a request for the Dashboard_Page returns status 200 and that the page contains one row for `my_hospital_fleet`, and one row for `hospital_fleets` when the folder `hospital_fleets` exists in the Example_Fleets_Location.
3. WHEN the Dashboard_Server runs on the Example_Fleets_Location, THE automated tests SHALL confirm that a request for the Fleet_Page of each Discovered_Fleet named in criterion 1 returns status 200 and that a request for the Fleet_Page of an unknown `fleet_id` returns status 404.
4. WHEN the Dashboard_Server is started by the automated tests, THE automated tests SHALL confirm that the Dashboard_Server accepts a connection on 127.0.0.1 and that every listening socket of the Dashboard_Server process is bound to 127.0.0.1.
5. THE automated tests SHALL run without Docker, without internet access and without a browser, by replacing the Docker Compose query and the browser opening with test doubles.
6. IF the Example_Fleets_Location does not exist or is empty, THEN THE automated tests SHALL report the tests that need it as skipped with a reason that names the location and the variable `DOCTOR_ROS_EXAMPLE_FLEETS`, and SHALL NOT report them as passed.
7. WHEN the Report_File and the Chart_File of a fleet are read from its Migration_Branch, THE automated tests SHALL confirm that the name of the checked-out branch, the output of `git status --porcelain` and the index contents are identical before and after the read.
8. IF the environment variable `DOCTOR_ROS_EXAMPLE_FLEETS` is unset, THEN THE automated tests SHALL use the `examples/` folder of this repository as the Example_Fleets_Location.

### Requirement 11: Bring a generated ROS 2 fleet up (Phase 2)

**User Story:** As a fleet operator, I want the migrated fleet to come up reliably, so that the dashboard has something to show.

#### Acceptance Criteria

1. WHEN the first phase 2 task starts, THE team SHALL run the generated fleet demo of a Migrated_Fleet with Docker Compose until every Robot_Service is reported as running by Docker Compose for at least 30 consecutive seconds, and SHALL record in the design document each fix that was needed, with the failing service and the cause of the failure.
2. WHEN the user starts a Migrated_Fleet whose Migration_Branch is not checked out in the main working tree, THE Dashboard_Server SHALL create a Migration_Worktree of the Migration_Branch outside the fleet folder, run the fleet from that worktree and leave the source branch checked out.
3. WHEN the user starts a Migrated_Fleet and a Migration_Worktree for its Migration_Branch already exists, THE Dashboard_Server SHALL reuse that Migration_Worktree and SHALL NOT create a second one.
4. WHEN the user stops a Migrated_Fleet, THE Dashboard_Server SHALL run the fixed compose down command for that fleet, keep the Migration_Worktree for reuse and update the Live_Status of the fleet to `stopped` once Docker Compose reports no running Robot_Service.
5. IF the Migration_Branch is already checked out in the main working tree, THEN THE Dashboard_Server SHALL run the fleet from that working tree and SHALL NOT create a Migration_Worktree.
6. IF the compose command or the Migration_Worktree creation fails, THEN THE Fleet_Page SHALL show the last 50 lines of the command output, or all lines when fewer than 50 exist, SHALL show the Live_Status reported by Docker Compose, and SHALL leave the source branch, the index and the working tree of the main repository unchanged.
7. IF the compose command does not finish within 120 seconds, THEN THE Dashboard_Server SHALL stop waiting, and THE Fleet_Page SHALL show the text `start timed out` with the last 50 lines of the command output.

### Requirement 12: Open-RMF view and start button (Phase 2)

**User Story:** As a fleet operator, I want to see my ROS 2 fleet in the Open-RMF web dashboard inside the Fleet_Page, so that I can watch robots without leaving Doctor ROS.

#### Acceptance Criteria

1. WHEN the Fleet_Page of a Migrated_Fleet is requested and both the RMF_Web api-server container and the RMF_Web dashboard container are running, THE Fleet_Page SHALL embed the RMF_Web dashboard in a frame and SHALL show the button `Stop ROS 2 fleet`.
2. WHEN the Fleet_Page of a Migrated_Fleet is requested and at least one of the RMF_Web containers is not running, THE Fleet_Page SHALL show a button `Start ROS 2 fleet` and SHALL NOT embed the RMF_Web dashboard.
3. WHEN the user presses `Start ROS 2 fleet`, THE Dashboard_Server SHALL start the RMF_Web api-server container, the RMF_Web dashboard container and the Robot_Services of the fleet, SHALL disable the button until the start succeeds or fails, and SHALL show on the Fleet_Page the name of each container or service being started and its state (`starting`, `running` or `failed`), refreshed at least once every 2 seconds.
4. WHEN both RMF_Web containers answer HTTP requests within 120 seconds after the start, THE Fleet_Page SHALL embed the RMF_Web dashboard in a frame and SHALL show the button `Stop ROS 2 fleet`.
5. THE Dashboard_Server SHALL publish the RMF_Web ports on 127.0.0.1 only.
6. IF the RMF_Web containers do not answer within 120 seconds after the start, THEN THE Fleet_Page SHALL show the text `Open-RMF did not start` with the last 50 lines of the container output, SHALL show the button `Start ROS 2 fleet` again and SHALL leave the started containers running.
7. IF Docker Compose cannot start a container or a Robot_Service, THEN THE Fleet_Page SHALL show the text `Open-RMF did not start` with the last 50 lines of the compose output and the name of the failed container or service, and SHALL show the button `Start ROS 2 fleet` again.
8. IF the user presses `Start ROS 2 fleet` while a start of the same fleet is in progress, THEN THE Dashboard_Server SHALL ignore the second request, SHALL start no second set of containers and SHALL keep showing the progress of the first start.
9. WHEN the user presses `Stop ROS 2 fleet`, THE Dashboard_Server SHALL stop the RMF_Web containers and the Robot_Services of that fleet, and WHEN they have stopped, THE Fleet_Page SHALL remove the embedded frame and show the button `Start ROS 2 fleet`.
10. IF the stop does not finish within 60 seconds or the compose command returns an error, THEN THE Fleet_Page SHALL show the last 50 lines of the compose output and SHALL keep showing the button `Stop ROS 2 fleet`.

### Requirement 13: Send a goal to a robot (Phase 2)

**User Story:** As a fleet operator, I want to send a goal to a robot, so that I can move it from the dashboard.

#### Acceptance Criteria

1. WHILE the RMF_Web api-server is running, THE Fleet_Page SHALL show a form with a robot selector that lists each robot of the fleet by name and a place selector that lists each waypoint name of the Fleet_Profile, and with a submit button.
2. WHEN the user submits the form with one robot and one place selected, THE Dashboard_Server SHALL send exactly one Goal as an Open-RMF task to the RMF_Web api-server and show the task identifier and task state returned by the api-server within 10 seconds of the submission.
3. IF the submitted robot or place is not in the Fleet_Profile, THEN THE Dashboard_Server SHALL reject the Goal with status 400, send nothing to the api-server and show an error message that names the unknown robot or place.
4. IF the api-server rejects the Goal, THEN THE Fleet_Page SHALL show the api-server error text and SHALL NOT show a task identifier for that Goal.
5. IF the api-server does not answer within 10 seconds or cannot be reached, THEN THE Fleet_Page SHALL show an error message stating that the api-server did not answer, and SHALL NOT retry the Goal.
6. IF the form is submitted without a robot or without a place selected, THEN THE Dashboard_Server SHALL reject the submission with status 400, send nothing to the api-server and show an error message that names the missing selection.
7. WHILE the RMF_Web api-server is not running, THE Fleet_Page SHALL disable the goal form and show the text `Start the ROS 2 fleet to send goals`.
8. WHILE the Fleet_Profile lists no robot or no waypoint, THE Fleet_Page SHALL disable the goal form and show the text `No robots or places in the fleet profile`.

### Requirement 14: Edit robot details (Phase 2)

**User Story:** As a fleet operator, I want to edit a robot's name, colour, plan and other details, so that I can change the fleet without editing files by hand.

#### Acceptance Criteria

1. WHEN the Fleet_Page of a Migrated_Fleet is requested, THE Fleet_Page SHALL show for each robot of the Fleet_Profile an edit form with the robot name, colour, plan (route and missions) and every other robot detail defined in the Fleet_Profile.
2. WHEN the user saves a robot edit, THE Dashboard_Server SHALL validate the submitted values against the Fleet_Profile schema, write the changes to the Fleet_Profile, mark each changed value with the provenance `user`, and show a saved confirmation on the Fleet_Page.
3. WHEN the Fleet_Profile has been saved, THE Dashboard_Server SHALL run the fleet-config generation for the fleet, and WHEN the generation succeeds and the Robot_Services were running before the save, THE Dashboard_Server SHALL restart the Robot_Services of the fleet.
4. IF a submitted value fails validation, THEN THE Dashboard_Server SHALL respond with status 400, leave the Fleet_Profile unchanged, and THE Fleet_Page SHALL show a validation message next to each invalid value and keep the other values the user typed in the form.
5. IF the fleet-config generation fails, THEN THE Dashboard_Server SHALL restore the previous Fleet_Profile, SHALL NOT restart the Robot_Services, and THE Fleet_Page SHALL show the generation error text, limited to the last 50 lines.
6. IF a robot colour does not match the form `#RRGGBB`, where each `R`, `G` and `B` is a hexadecimal digit (0-9, a-f, A-F), THEN THE Dashboard_Server SHALL reject the value as a validation failure.
7. IF a robot name is empty, is longer than 64 characters, or is the same as the name of another robot in the Fleet_Profile, THEN THE Dashboard_Server SHALL reject the value as a validation failure.
8. IF the save request names a robot that is not in the Fleet_Profile, THEN THE Dashboard_Server SHALL respond with status 400 and leave the Fleet_Profile unchanged.
9. IF the Fleet_Profile cannot be read or cannot be written, THEN THE Dashboard_Server SHALL leave the Fleet_Profile unchanged and THE Fleet_Page SHALL show an error naming the Fleet_Profile path.
10. FOR ALL valid robot details, saving the Fleet_Profile and then reading the Fleet_Profile SHALL produce the same robot details (round-trip property).
