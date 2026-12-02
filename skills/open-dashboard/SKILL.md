---
name: "open-dashboard"
description: "Open the Doctor ROS dashboard in the browser, with the user's fleets, live status, the report, the patient chart and Kiro credits per fleet. Use when the user asks to open or show the dashboard, see their fleets and live status, view the report or patient chart in a browser, or see Kiro credits per fleet."
license: "Apache-2.0"
compatibility: "Requires uv (uvx) on the PATH and a doctor-ros-mcp release that includes the dashboard."
metadata:
  author: "Doctor ROS contributors"
  version: "1.2.4"
---

# Open the dashboard

## Overview

The dashboard is a local web page. It lists the fleets in a folder with their live status, shows each fleet's `migration/report.html` and `migration/patient-chart.html`, and shows Kiro credits per fleet. It is read-only, listens only on `127.0.0.1` and changes nothing in the repository.

## Step-by-Step Guide

### 1. Pick the folder

Use the workspace root. Fleets are found up to two levels down. If the user names another folder, add `-r <folder>`.

### 2. Start it as a background process

Run this with the background process tool, never as a blocking command. The server runs until it is stopped. It prints the link and opens the browser itself.

```text
uvx --from doctor-ros-mcp==1.2.4 doctor-ros start
```

Use the same version pin as `mcp.json`. If the workspace MCP settings run Doctor ROS from a local checkout (`uvx --from <path> doctor-ros-mcp`), use the same `--from <path>` so the dashboard matches the server being tested.

### 3. Handle errors

- **Port in use:** request `http://127.0.0.1:8765/`. If the `Server` header is `DoctorROS`, a dashboard is already running, so give that link. Otherwise start again with `--port 8766`.
- **`start` is an invalid choice:** the installed `doctor-ros-mcp` is older than the dashboard. Tell the user to update the power.
- **`uvx` is missing:** tell the user to install `uv`.

### 4. Reply

Give the link and one line on how to stop it: ask Kiro to stop the dashboard, which stops the background process.

## Talking to the user

Follow "Talking to the user" in `dev.kiro/steering/doctor-ros-rules.md`: short, no recap. Example reply:

```text
Dashboard: http://127.0.0.1:8765/
To stop it, ask me to stop the dashboard.
```
