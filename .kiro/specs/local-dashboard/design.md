# Design Document

## Overview

`doctor-ros start` runs a local, read-mostly web dashboard over the fleets Doctor ROS
already knows how to work with. It is a thin, additional adapter next to `cli.py` and
`mcp_server.py`: same domain and ports, a new `doctor_ros.dashboard` package that
contains an `http.server`-based server, a `fleet` scanner, and a small set of
read-only renderers that reuse the chart's palette (`doctor_ros.chart.style`) and the
packaged logo (`doctor_ros.resources.read_logo_svg`).

Phase 1 (this design, built now) is strictly read-only except for one allowed
side effect: creating a missing Credits_File. It covers Requirements 1-10.
Phase 2 (Open-RMF view, goals, robot editing, Requirements 11-14) is specified at
the end of this document and explicitly not built in this phase.

Everything here uses only the Python standard library for the HTTP layer
(`http.server.ThreadingHTTPServer`, `BaseHTTPRequestHandler`, `urllib.parse`,
`webbrowser`, `concurrent.futures` for parallel Compose queries) plus the Git and
process ports Doctor ROS already has (`GitRepositoryAdapter`, `ProcessRunner`).
No new runtime dependency is added, the package version in `__about__.py` is not
bumped, and no new MCP tool is registered — `doctor-ros-mcp`'s tool list is
untouched.

## Architecture

```mermaid
flowchart TD
    CLI["cli.py: start command\n(separate path, no dispatch())"] --> Server
    Server["DashboardServer\n(ThreadingHTTPServer, 127.0.0.1)"] --> Scanner[FleetScanner]
    Server --> Router[DashboardRouter]
    Router --> Pages[Page renderers\n(dashboard, fleet, 404)]
    Router --> Live[LiveStatusGateway\ndocker compose ps template]
    Router --> GitRead[GitReadOnlyReader\ngit show <branch>:<path>]
    Router --> Credits[CreditsStore\nYAML under git common dir]
    Pages --> Style[doctor_ros.chart.style PALETTE]
    Pages --> Logo[doctor_ros.resources.read_logo_svg]
    Pages --> Assets["doctor_ros/web/* package data\n(html/css/js via importlib.resources)"]
    Scanner --> GitLayout[doctor_ros.ports.git_layout]
    Scanner --> StateStore[doctor_ros.ports.state_store]
```

### Why `start` bypasses `dispatch()`

`dispatch()` in `cli.py` is built around the six request/response services
(`analyze`, `migrate`, `build`, `verify`, `fleet-config`, `deploy`): it loads one
`StageContext` for one fleet, calls one service, and returns one `CLIResult`. The
dashboard instead runs for as long as the user wants, serves many fleets at once
discovered by its own scanner, and never produces a single `ServiceResult`.
Forcing it through `dispatch()` would mean inventing a seventh pseudo-command
whose "service" is "start an HTTP server and block" — that breaks the
one-call-one-result shape every `dispatch()` caller (tests, `main()`,
`_write_result`) relies on. `start` is therefore parsed by the same
`argparse` parser (so `doctor-ros --help` lists it) but handled as its own
branch in `main()`, before `dispatch()` is ever called:

```python
if arguments.command == "start":
    return run_dashboard(arguments)  # does not call dispatch()
return _write_result(dispatch(arguments, ...), ...)
```

`COMMANDS` (the six-command tuple asserted by
`test_parser_exposes_exactly_six_commands_and_stable_options`) is left unchanged;
`start` is added to the parser as a sibling subcommand, not to `COMMANDS`, and a
new constant `DASHBOARD_COMMAND = "start"` documents the split for tests.

### Module layout

```
src/doctor_ros/
  dashboard/
    __init__.py
    cli_entry.py        # run_dashboard(arguments) -> int; owns the blocking serve_forever
    server.py           # DashboardServer(ThreadingHTTPServer), RequestHandler(BaseHTTPRequestHandler)
    router.py            # path/method -> handler table, Host/Origin/405 enforcement
    scanner.py           # FleetScanner, Discovered_Fleet, fleet_id derivation
    ros_label.py          # Migrated_Fleet / ROS_Label derivation (state + branch history)
    live_status.py        # LiveStatusGateway: docker compose ps template + injectable runner
    git_read.py           # read-only git show <branch>:<path>, size + timeout guarded
    credits.py             # CreditsStore: YAML read/write/validate, round trip
    pages/
      __init__.py
      dashboard_page.py
      fleet_page.py
      not_found.py
  web/                    # package data: static html/css/js, no build step
    app.css
    dashboard.html         # Jinja-free string templates; see "Templating" below
    fleet.html
    icons.js                # tiny, no external fetch
```

`doctor_ros/web/*` is read exclusively through
`doctor_ros.resources.bundled_resource`-style access (a sibling
`doctor_ros.dashboard.web_assets.read_web_asset(name)` using
`importlib.resources.files("doctor_ros").joinpath("web", name)`), matching the
existing pattern for `doctor_ros/data/*`. Nothing under `doctor_ros/web` is read
from `__file__`-relative paths, so it works the same whether the package is
installed from a wheel, an sdist, or an editable checkout (Requirement 6.4).

### Templating

The existing `chart/render.py` and `report/render.py` build HTML with small
Python string-builder functions and `html.escape` (`_e`), not a template engine.
The dashboard follows the same style for consistency and because it keeps the
"no `url()`/no external resource" invariant auditable in Python rather than in a
templating DSL: `doctor_ros/web/app.css` and the two `*.html` files are mostly
static shells (header, nav, `<style>` block built from
`doctor_ros.chart.style.PALETTE`-derived constants) with named `{{slot}}`
placeholders replaced by `str.replace`, and every dynamic value is escaped with
`html.escape` before insertion — the same discipline `chart/render.py` already
uses for the patient chart.

### Request lifecycle

1. `RequestHandler.do_GET` / `do_POST` call into `DashboardRouter.handle(method, path, headers)`.
2. The router rejects on `Host` (Requirement 2.2) and, for state-changing methods,
   on `Origin` (2.3) before touching any fleet data.
3. The router rescans fleets (`FleetScanner.scan()`) once per `/`-or-`/fleet/<id>`
   request (3.6), looks up `fleet_id` against the fresh scan for `/fleet/<id>`
   routes, and returns 404 before running any further action if it is absent (2.5, 7.5).
4. For known routes/methods, the handler builds a page; for an unknown method on a
   known route, 405 (2.7); in Phase 1 every POST/PUT/PATCH/DELETE route returns 405
   except the implicit, GET-triggered creation of a missing Credits_File (2.8),
   which is a side effect of a GET, not a mutating route.

## Components and Interfaces

### `cli_entry.run_dashboard(arguments) -> int`

```python
def run_dashboard(arguments: argparse.Namespace) -> int:
    """Start Dashboard_Server, print/open its address, block until Ctrl+C."""
```

- Resolves the Start_Folder the same way `_repository_root` does for other
  commands, but **without** requiring a Git repository at that exact folder —
  the Start_Folder itself need not be a fleet; only discovered sub-fleets need
  Git layouts, resolved lazily per fleet by `GitRepositoryAdapter`/`resolve_git_layout`.
- Validates `--port` (1-65535 integer); on failure, prints the error and returns
  non-zero without starting a socket (1.7).
- Binds `("127.0.0.1", port)`; `OSError` (`EADDRINUSE`) is caught and reported (1.6).
- Starts the server in the current thread via `serve_forever()` after printing
  the address and best-effort launching `webbrowser.open(url)` in a way whose
  failure (`webbrowser.Error` or any exception from a misconfigured browser
  launcher) is caught and only logged (1.8); the browser call is behind an
  injectable `browser_opener: Callable[[str], bool]` parameter for tests.
- Installs a `SIGINT`/`KeyboardInterrupt` handler that calls
  `server.shutdown()` + `server.server_close()`, releasing the port, then
  returns 0 (1.5).

### `server.DashboardServer` / `RequestHandler`

- `DashboardServer(ThreadingHTTPServer)`: `allow_reuse_address = False` (so a
  genuinely in-use port fails fast as `EADDRINUSE` rather than silently
  rebinding), constructed only with `("127.0.0.1", port)` — never `""` or
  `"0.0.0.0"` (2.1). A unit test asserts every bound socket's local address is
  `127.0.0.1` by introspecting `server.socket.getsockname()`.
- `RequestHandler(BaseHTTPRequestHandler)` delegates every verb to
  `DashboardRouter`, catches handler exceptions into a generic 500 with no
  internal detail leaked to the response body (logged to stderr only), and sets
  `Server` header to a fixed `doctor-ros-dashboard` value (no version/platform
  fingerprinting).

### `router.DashboardRouter`

```python
@dataclass(frozen=True)
class Route:
    pattern: re.Pattern[str]
    methods: frozenset[str]
    handler: Callable[[RequestContext], Response]

class DashboardRouter:
    def __init__(self, scanner: FleetScanner, pages: Pages, port: int): ...
    def handle(self, method: str, path: str, headers: Mapping[str, str]) -> Response: ...
```

Fixed route table (Phase 1, all read paths are `GET`):

| Pattern | Methods | Handler |
|---|---|---|
| `/` | GET | dashboard page |
| `/fleet/{fleet_id}` | GET | fleet page |
| `/web/{asset}` | GET | static asset from package data |
| (any other path) | * | 404 page |

Every path not matching a known pattern, and every method other than `GET` on a
known pattern, falls through to the 405/404 rules of 2.5/2.7. No `fleet_id` or
other browser-supplied text is ever substituted into a filesystem path or
process argv — `fleet_id` only **selects** a `Discovered_Fleet` record already
built by `FleetScanner` from the local filesystem; every external command
(`git`, `docker compose`) is built from the small set of fixed argv templates
in `live_status.py` and `git_read.py`, with only the already-resolved fleet
folder `Path` and already-validated branch name (via
`doctor_ros.domain.branches.validate_branch_name`, reused as-is) substituted in
(2.6).

### `scanner.FleetScanner`

```python
@dataclass(frozen=True)
class DiscoveredFleet:
    fleet_id: str
    name: str
    path: Path

class FleetScanner:
    def __init__(self, start_folder: Path): ...
    def scan(self) -> tuple[DiscoveredFleet, ...]: ...
```

- Walks `start_folder` (depth 0) and its subfolders to depth 2 using `os.scandir`,
  pruning `.{name}`, `node_modules`, `build`, `install`, `log` before descending
  (3.1, 3.4), and never recursing past depth 2 to look for *new fleet roots* —
  but once a folder is accepted as a Discovered_Fleet, Requirement 3.2 explicitly
  requires looking for a Compose_File or ROS_Package "in the folder or any of its
  subfolders, at any depth" to decide *whether that folder counts*, so the
  depth-2 bound governs where scanning looks for fleet *roots*, while the
  existence check inside a candidate root is unbounded.
- A folder is a `DiscoveredFleet` if (a) it contains a Compose_File and at least
  one ROS_Package anywhere beneath it, or (b) `state_store_for(...).exists()` is
  true for it (Migration_State recorded), reusing
  `doctor_ros.ports.git_layout.resolve_git_layout` +
  `doctor_ros.ports.state_store.state_store_for` exactly as the CLI does, with
  `RepositoryNotFound` treated as "no Migration_State" rather than an error (3.2, 3.3).
- Once a folder qualifies, its subfolders are not independently re-examined for
  fleet-root status (3.10): the scanner marks the accepted folder's subtree as
  consumed and only re-enters it if the design's generator deliberately nests an
  independently-qualifying fleet inside another (still correctly reported as two
  fleets per 3.10's final clause).
- `fleet_id = sha256(str(path.resolve())).hexdigest()[:12]` — a pure function of
  the normalized absolute path, so it is stable across restarts (3.5) and
  collision-free for any realistic fleet count; this mirrors the existing
  `GitLayout.fleet_key` pattern (slug + short digest) already used for
  `state_path` subfolder keys.
- A folder that raises `OSError` on `os.scandir` is skipped and scanning
  continues (3.8); a missing/unreadable `start_folder` itself raises
  `FleetScanError`, caught by `run_dashboard` to print an error and exit non-zero
  before any socket is opened (3.9).

### `ros_label.derive_ros_label`

```python
def derive_ros_label(fleet: DiscoveredFleet, git: GitRepository) -> RosLabelResult:
    """ROS_Label plus any 'state unreadable'/'history unreadable' note."""
```

- No Migration_State → `ROS 1`.
- Migration_State present: read `migration_branch` from the state (via
  `SetupState.from_yaml`, reused as-is); if the state file cannot be read/parsed,
  `ROS 1` + `state unreadable` (4.6).
  Otherwise check the branch exists locally (`git.local_branches()`) and its
  history contains a commit whose subject is exactly `migrate: success` — found
  with `git log <branch> --format=%s` through the existing `ProcessRunner`/`GitRepositoryAdapter._run`
  helper (new read-only method `commit_subjects(branch)` added to
  `GitRepositoryAdapter`, mirroring `active_branch`/`head_commit`); if Git cannot
  read the branch, `ROS 1` + `history unreadable` (4.7).
- `ROS 2` only when the branch exists and that exact subject is present in its
  history (Migrated_Fleet, per the Glossary); otherwise `ROS 1`.
- This function only calls read-only Git subcommands (`rev-parse`,
  `for-each-ref`, `log`) — never `checkout`, `reset`, or `commit` — so the
  checked-out branch, index and working tree are provably unchanged (4.5, 8.2, 10.7).

### `live_status.LiveStatusGateway`

```python
LiveStatus = Literal["running", "stopped", "partly running", "unknown"]

@dataclass(frozen=True)
class LiveStatusResult:
    status: LiveStatus
    running_count: int

class ComposePsRunner(Protocol):
    def __call__(self, compose_file: Path, timeout: float) -> ProcessResult: ...

class LiveStatusGateway:
    def __init__(self, runner: ComposePsRunner = default_compose_ps_runner): ...
    def query(self, fleet: DiscoveredFleet) -> LiveStatusResult: ...
    def query_many(self, fleets: Sequence[DiscoveredFleet]) -> dict[str, LiveStatusResult]: ...
```

- The fixed template is
  `("docker", "compose", "-f", str(compose_file), "ps", "--format", "json")`
  run through `doctor_ros.ports.process.ProcessRunner.run(..., cwd=fleet_root, timeout=10)`
  — the same argv-only, no-shell execution style as every other Doctor ROS
  process call. "Robot_Service" is identified the same way
  `services/compose_robots.py` already identifies robot services (one
  `roslaunch`-starting service per robot), so `live_status.py` reuses
  `ComposeRobotReader` to get the Robot_Service name set from the parsed compose
  file and cross-references it against the `docker compose ps --format json`
  output's `Service`/`State` fields.
- `query_many` runs one `ComposePsRunner` call per fleet via
  `concurrent.futures.ThreadPoolExecutor` so the Dashboard_Page's total wait is
  bounded by the slowest single fleet, not the sum (5.9); each call has its own
  10s timeout (5.6) and a result is produced for every fleet even if others
  raise or time out.
- `ComposePsRunner` is the injection seam the test suite uses to avoid real
  Docker (10.5): tests supply a fake returning canned JSON, a fake that raises
  `FileNotFoundError` (compose not installed), and a fake that sleeps past the
  timeout.
- Classification is a pure function of `(robot_service_count, running_ids)`
  (used directly by Property 3 below): `running` iff count≥1 and running==count;
  `stopped` iff count≥1 and running==0; `partly running` iff
  0<running<count; `unknown` + running_count 0 when count==0 (no
  Robot_Service reported, 5.7) or when the compose call itself fails/times out
  (5.6) or there is no Compose_File at all (5.8, no process spawned in that
  case).

### `git_read.GitReadOnlyReader`

```python
@dataclass(frozen=True)
class FileReadResult:
    status: Literal["ok", "not_found", "too_large", "timed_out", "branch_unreadable"]
    content: str | None
    branch: str
    short_commit: str | None

class GitReadOnlyReader:
    MAX_BYTES = 5 * 1024 * 1024
    TIMEOUT_SECONDS = 10.0

    def read(self, git: GitRepository, branch: str, path: str) -> FileReadResult: ...
```

- Uses `git cat-file -s <branch>:<path>` first to get the size without loading
  content, enforcing the 5 MiB cap (8.9) before ever reading the blob; then
  `git show <branch>:<path>` (through `ProcessRunner.run(..., timeout=10)`) to
  fetch content (8.1), never `git checkout` — so this alone cannot modify the
  working tree, index or current branch (8.2, 10.7). Short commit hash comes
  from `git rev-parse --short=7 <branch>` (8.4).
- `cat-file`/`show` failing because the path doesn't exist on that branch →
  `not_found` (8.5); branch missing locally or any other Git failure →
  `branch_unreadable` (8.7); either call exceeding the timeout → `timed_out`
  (8.10). No Migration_State at all means this reader is never invoked (8.6).
- The fleet page renderer wraps `content` (whatever it is, including a
  deliberately hostile `<script>` payload) inside
  `<iframe sandbox="" srcdoc="...">`, HTML-escaped into the `srcdoc` attribute
  value, with the response that originally served the dashboard page carrying
  `Content-Security-Policy: sandbox` (8.3, 8.8). The Report_File/Chart_File
  bytes are never written to a separate served URL — serving them as their own
  resource would need its own CSP header, but `srcdoc` keeps the sandboxing
  entirely declarative and inline, so there is exactly one response (the fleet
  page) to apply the header to, which is simpler to get right than
  coordinating headers across two responses.

### `credits.CreditsStore`

```python
@dataclass(frozen=True)
class CreditEntry:
    date: str            # YYYY-MM-DD, real calendar date
    stage: str           # 1..100 chars
    credits: Decimal     # 0..999999.99, <=2 decimal places
    note: str = ""        # 0..500 chars

class CreditsStore:
    def __init__(self, path: Path): ...
    def read(self) -> CreditsReadResult: ...   # entries (valid + invalid w/ position), parse error, total
    def ensure_exists(self) -> Path: ...         # creates empty template if missing
    def write(self, entries: Sequence[CreditEntry]) -> None: ...  # atomic, round-trippable
```

**Location decision — under the Git common dir, next to Migration_State, not
in the working tree.**

The credits file is kept at
`<common_dir>/doctor-ros/<fleet-key>/credits.yaml` (top-level fleets use
`<common_dir>/doctor-ros/credits.yaml`), mirroring exactly
`GitLayout.state_path`'s own placement and subfolder-keying scheme. This
reuses the already-resolved `GitLayout.common_dir` (`.git` or, for a worktree,
the main repository's shared `.git` directory) and the fleet's
`GitLayout.fleet_key`, so the file is colocated with `state.yaml` and inherits
the same guarantee: it is never inside the fleet's own working tree, so it can
never show up as an untracked or modified file in `git status` for that fleet
(2.9 / Requirement 9.2) and never needs its own `.gitignore` entry. The
alternative — a path under the user's config/cache directory
(e.g. `platformdirs`-style `~/.doctor-ros/credits/<fleet-key>.yaml`) — was
rejected because it would need a new dependency (`platformdirs`) or hand-rolled
per-OS path logic for no benefit: the Git common dir is already resolved for
every fleet we show, already keyed per fleet, and already proven not to dirty
the working tree.

**Format — YAML, using the repo's existing PyYAML dependency.**

`pyproject.toml` already depends on `PyYAML>=6.0` for compose-file and fleet
profile parsing, and the credits schema (a short list of 4-field records) is
exactly the shape `yaml.safe_load`/`yaml.safe_dump` handles well without any
custom parser. JSON was the alternative (`json` is stdlib, no dependency at
all) but the Credits_File is meant to be hand-edited by the user in a text
editor while tracking spend (per the user story), and YAML's comments and
block-list style make the empty template self-documenting (9.5: "an empty
template that explains the entry fields") in a way JSON cannot (JSON has no
comments). Using the dependency the repo already ships keeps "no new runtime
dependency" true (1.10) while giving a better hand-editing experience than
hand-rolled parsing would.

```yaml
# Kiro credits spent on this fleet's migration.
# One entry per line item. Fields: date (YYYY-MM-DD), stage, credits, note.
entries:
  - date: "2024-01-15"
    stage: "analyze"
    credits: 12.50
    note: "initial scan"
```

- `write` uses the same atomic write pattern as `GitStateStore.write_text_atomic`
  (`tempfile.mkstemp` + `os.replace`) to avoid partial writes.
- `read` parses the YAML, validates each of up to 1000 entries against the four
  field rules (9.1), keeping valid entries with their original 1-based index for
  invalid ones (9.6), silently dropping any key outside
  `{date, stage, credits, note}` per entry (9.10) without ever surfacing it
  in the page, and computing the total only over valid entries, formatted as
  `f"{total:.2f} credits"` (9.3, 9.4). A YAML document that doesn't even parse,
  or whose top level isn't an `entries` list, is a whole-file parse error (9.7),
  distinct from a single invalid entry.
- `ensure_exists` is the one Phase-1 side effect allowed from a `GET /fleet/{id}`
  request (2.8, 9.5); a write failure (permissions) on either `ensure_exists` or
  a future write surfaces as an error naming the path, not an exception leaking
  to the client (9.8).

## Data Models

```python
@dataclass(frozen=True)
class DiscoveredFleet:
    fleet_id: str
    name: str
    path: Path

@dataclass(frozen=True)
class FleetViewModel:
    """Everything one dashboard/fleet-page row needs; built once, shown twice."""
    fleet: DiscoveredFleet
    ros_label: Literal["ROS 1", "ROS 2"]
    ros_label_note: str | None       # "state unreadable" / "history unreadable" / None
    live_status: LiveStatus
    running_count: int
    robot_service_count: int

@dataclass(frozen=True)
class CreditEntry:
    date: str
    stage: str
    credits: Decimal
    note: str = ""

@dataclass(frozen=True)
class CreditsReadResult:
    valid_entries: tuple[CreditEntry, ...]
    invalid_positions: tuple[int, ...]     # 1-based
    total: Decimal
    parse_error: str | None

@dataclass(frozen=True)
class FileReadResult:
    status: Literal["ok", "not_found", "too_large", "timed_out", "branch_unreadable"]
    content: str | None
    branch: str
    short_commit: str | None
```

`FleetViewModel` is the single object both `dashboard_page.py` and
`fleet_page.py` render from (built by one `build_fleet_view_model(fleet, git,
live_status_gateway)` function), which is what makes Property 7 (dashboard/fleet
consistency) true by construction rather than by coincidence.

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

### Property 1: Invalid `--port` values are always rejected before any socket opens

For any string that is not an integer in `[1, 65535]` (non-numeric, negative,
zero, fractional, or greater than 65535), passing it as `--port` causes
`run_dashboard` to print an error naming that value and the allowed range,
return a non-zero exit code, and never construct a `DashboardServer`.

**Validates: Requirements 1.7**

### Property 2: Host/Origin gating is a pure function of the request

For any HTTP method and any `Host`/`Origin` header combination, the router
rejects with 403 if and only if the `Host` header (ignoring any port) does not
resolve to `127.0.0.1` or `localhost`, or — for a state-changing method
(POST/PUT/PATCH/DELETE) — the `Origin` header is present and differs from
`http://127.0.0.1:<port>` and `http://localhost:<port>`; in every rejection
case no fleet lookup, no file read and no process is invoked.

**Validates: Requirements 2.2, 2.3**

### Property 3: Only known routes and methods can act, and never on an unknown fleet

For any request path and method, the router performs an action if and only if
the path matches a known route pattern, the method is in that route's allowed
set, and (for `/fleet/{fleet_id}` routes) `fleet_id` is a `Discovered_Fleet` of
the current scan; otherwise it responds 404 (unknown `fleet_id`) or 405 (known
route, disallowed method) and performs no action and runs no external command.

**Validates: Requirements 2.4, 2.5, 2.7**

### Property 4: Fleet discovery depends only on compose+package presence or recorded state, respecting the skip list

For any folder tree up to depth 2 under the start folder, a folder is a
`Discovered_Fleet` if and only if it has a Compose_File and at least one
ROS_Package anywhere beneath it, or Doctor ROS has recorded Migration_State for
it; folders whose name starts with `.` or is `node_modules`, `build`, `install`
or `log` are never discovered and never descended into; and a folder already
discovered this way does not cause its qualifying or non-qualifying subfolders
to be reported as additional, separate fleets unless they themselves
independently satisfy the same rule.

**Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.10**

### Property 5: Fleet ids are unique and stable

For any set of discovered fleet folders, every `fleet_id` in that set is
distinct, and for any single folder path, scanning it twice (including across
separate `FleetScanner` instances, modeling a server restart) produces the same
`fleet_id`.

**Validates: Requirements 3.5**

### Property 6: Dashboard rows are name-then-path sorted

For any set of discovered fleets, the order of rendered rows equals the fleets
sorted by case-insensitive name ascending, with ties broken by folder path
ascending.

**Validates: Requirements 4.1**

### Property 7: Dashboard and fleet page agree, and both show every required field as text

For any `FleetViewModel`, the rendered Dashboard_Page row and the rendered
Fleet_Page for that fleet both contain, as visible text, the fleet name, the
folder path, the ROS_Label, the Live_Status and the Running_Count, the two
pages' values for ROS_Label/Live_Status/Running_Count are identical, and the
row links to `/fleet/<fleet_id>`.

**Validates: Requirements 4.2, 4.3, 4.4, 7.1, 7.6**

### Property 8: ROS_Label reflects Migrated_Fleet status without mutating the repository

For any combination of (Migration_State present or absent, named branch
existing or not, branch history containing a `migrate: success` commit or not),
`derive_ros_label` returns `ROS 2` if and only if the state is readable, the
named branch exists locally, and that branch's history contains a commit whose
subject is exactly `migrate: success`; in every case the repository's active
branch, index and working tree are byte-identical before and after the call.

**Validates: Requirements 4.5, 8.2, 10.7**

### Property 9: Live status and running count are a pure function of service totals

For any non-negative total Robot_Service count and any subset of those services
reported running, `LiveStatusGateway`'s classification returns `running` iff
total≥1 and running==total, `stopped` iff total≥1 and running==0,
`partly running` iff 0<running<total, and `unknown` with running_count 0 iff
total==0; the returned `running_count` always equals the size of the running
subset actually reported.

**Validates: Requirements 5.2, 5.3, 5.4, 5.5**

### Property 10: Logo-or-fallback and in-palette contrast hold for every page

For any `FleetViewModel` (including one whose logo bytes are replaced with
missing/corrupt data), every rendered page — dashboard, fleet, and 404 — shows
either the packaged logo markup or the literal fallback text `Doctor ROS` in
its header and still responds 200; and for every (text colour, background
colour) pair declared in `PALETTE` that the stylesheet actually pairs together,
the WCAG 2.1 contrast ratio between them is at least 4.5:1.

**Validates: Requirements 6.2, 6.3, 6.6**

### Property 11: The Open-RMF placeholder text matches migration status exactly

For any `FleetViewModel`, the Fleet_Page's reserved Open-RMF section always
contains `Live Open-RMF map, goals and robot edits are coming next.`, and additionally contains
`Migrate this fleet to ROS 2 Jazzy first.` if and only if the
fleet's ROS_Label is `ROS 1` (not a Migrated_Fleet).

**Validates: Requirements 7.3, 7.4**

### Property 12: Reading the report/chart from a branch tip is a content round trip that never mutates the repository

For any text content written as the Report_File or Chart_File on the tip
commit of a branch in a test repository, reading it back through
`GitReadOnlyReader.read` returns that exact content, tagged with that branch's
name and the 7-character short hash of its tip commit, and the repository's
active branch, `git status --porcelain` output and index are byte-identical
before and after the read.

**Validates: Requirements 8.1, 8.2, 8.4, 10.7**

### Property 13: Report/chart content is always shown sandboxed, regardless of content

For any file content read for the Report_File or Chart_File — including
adversarial HTML containing `<script>` tags, event handlers, or attempted frame
escapes — the Fleet_Page embeds it only inside an `<iframe sandbox="">` (never
inline, never executed) and the response carries
`Content-Security-Policy: sandbox`.

**Validates: Requirements 8.3, 8.8**

### Property 14: The 5 MiB size gate on report/chart files is exact

For any file size, `GitReadOnlyReader` renders `File too large to show` without
ever fetching that file's content if and only if the size exceeds 5 MiB
(5 × 1024 × 1024 bytes); at or below that size, content is fetched and rendered
normally (subject to the file existing and the read not timing out).

**Validates: Requirements 8.9**

### Property 15: Credit entry validity is exactly the four-field rule, and unknown fields never surface

For any candidate credit entry (valid fields, boundary values, or fields
violating date/length/range/decimal-place rules, with or without extra unknown
keys), `CreditsStore` accepts it as valid if and only if the date is a real
`YYYY-MM-DD` calendar date, the stage/task name is 1-100 characters, the
credits amount is a number from 0 to 999,999.99 with at most 2 decimal places,
and the note is 0-500 characters; any keys other than `date`, `stage`,
`credits`, `note` are ignored and never appear in `read()`'s output or in any
rendered page.

**Validates: Requirements 9.1, 9.9, 9.10**

### Property 16: Totals and ordering are correct under mixed valid/invalid entries

For any list of up to 1000 candidate entries, some valid and some invalid at
arbitrary positions, `CreditsStore.read()` reports each invalid entry's
original 1-based position, excludes every invalid entry from the total, sums
only the valid entries' credits amounts, formats that total as
`f"{total:.2f} credits"`, and orders the valid entries by date descending with
entries sharing a date kept in their original relative (file) order.

**Validates: Requirements 9.3, 9.4, 9.6**

### Property 17: Credits round trip, and the credits file never dirties the fleet's working tree

For any list of valid credit entries, writing them through
`CreditsStore.write` and then reading them back with
`CreditsStore.read` produces the same entries in the same order; and for any
sequence of credits reads/writes on a fleet, the fleet's own `git status
--porcelain` output is unaffected, because the file lives under the Git common
directory rather than the fleet's working tree.

**Validates: Requirements 9.2, 9.11**

## Error Handling

Every handler-level failure follows the same two rules already used throughout
the Doctor ROS CLI/MCP adapters: (1) never leak a raw exception or stack trace
to the HTTP response body, and (2) never let one fleet's failure take down the
response for other fleets.

| Condition | Response | Notes |
|---|---|---|
| Unreadable/missing Start_Folder | CLI exits non-zero before binding a socket | 3.9 |
| Port in use (`OSError`/`EADDRINUSE`) | CLI exits non-zero, no server | 1.6 |
| Invalid `--port` | CLI exits non-zero, no server | 1.7, Property 1 |
| Browser fails to open | Server still runs; address + warning printed | 1.8 |
| Bad/missing `Host` | 403, no action | 2.2, Property 2 |
| Mismatched `Origin` on a mutating method | 403, no action | 2.3, Property 2 |
| Unknown `fleet_id` | 404, no action | 2.5, 7.5, Property 3 |
| Disallowed method on a known route | 405, no action | 2.7, Property 3 |
| Unreadable fleet subfolder during scan | That folder skipped, scan continues | 3.8 |
| Migration_State unreadable | ROS_Label `ROS 1` + `state unreadable`, other rows unaffected | 4.6 |
| Branch history unreadable | ROS_Label `ROS 1` + `history unreadable`, other rows unaffected | 4.7 |
| Docker Compose missing/slow/erroring | `unknown` status, running_count 0, other fleets unaffected | 5.6 |
| Logo missing/unreadable | Fallback text, still 200 | 6.3 |
| Missing Web_Asset | 404, other requests keep serving | 6.8 |
| No Migration_State for report/chart | `No migration yet`, no branch read attempted | 8.6 |
| Report/Chart file missing on branch | `Not generated yet` for that file only | 8.5 |
| Branch missing/unreadable for report/chart | Git error text shown, credits still shown, 200 | 8.7 |
| Report/Chart file over 5 MiB | `File too large to show`, not fetched | 8.9, Property 14 |
| Git read of report/chart times out (>10s) | `Git read timed out`, other file + credits unaffected | 8.10 |
| Credits file missing | Created as empty template; `0.00 credits` shown | 9.5 |
| Invalid individual credit entry | Shown as `Invalid entry` at its position; excluded from total | 9.6, Property 16 |
| Whole credits file unparsable | Parse error naming the path; `0.00 credits`; file untouched | 9.7 |
| Credits file location not writable | Error naming the path; `0.00 credits` | 9.8 |
| Any uncaught handler exception | 500 with no internal detail; logged server-side only | general |

## Testing Strategy

PBT applies here: `FleetScanner`, `derive_ros_label`, `LiveStatusGateway`'s
classifier, `GitReadOnlyReader`, and `CreditsStore` are pure or
test-double-isolated functions over inputs (directory shapes, branch/state
combinations, service-count tuples, file content/size, entry lists) with clear
universal properties, matching the "pure function / clear input-output /
universal property" profile this workflow calls for. UI layout and the exact
look of the pages are not property-tested — those use snapshot-style unit
assertions on rendered strings instead, per the "UI rendering" exclusion for
PBT.

**Library:** [Hypothesis](https://hypothesis.readthedocs.io/), already a
declared dev dependency (`hypothesis>=6.100` in `pyproject.toml`'s
`[dependency-groups] dev`) and the library this repository already uses
throughout (`.hypothesis/` cache present, existing property tests in
`test_foundation_properties.py` and others). No new dependency is introduced.

**Configuration:** every property test uses
`@given(...)` with `@settings(max_examples=100)` at minimum (matching this
repo's existing property-test convention), and each test's docstring/comment
carries the traceability tag:

`# Feature: local-dashboard, Property N: <property title>`

**Unit and integration tests** (not property-based) cover:
- CLI-surface facts: `start` is a registered subcommand, `COMMANDS` (the six
  dispatch commands) is unchanged, the MCP tool list and `__version__` are
  unchanged (1.9, 1.10) — same style as the existing
  `test_parser_exposes_exactly_six_commands_and_stable_options`.
- Packaging: wheel/sdist contain every `doctor_ros/web/*` asset and the logo
  (6.7), force-include entries added to `pyproject.toml` for the new `web/`
  files — same style as `test_packaging.py`'s existing dist-content checks.
  No version bump accompanies this change.
- Static asset scan: no shipped HTML/CSS/JS file contains an `href`, `src`,
  `action` or `url()` starting with `http:`, `https:`, or `//`, and loads no
  web font or CDN resource (6.5).
- Fixed-text scenarios: default port 8765 (1.1), Ctrl+C lifecycle (1.5), port-in-use
  message (1.6), empty-fleets message (4.8), missing-file creation message (9.5),
  back-link target (7.8), Phase-1 RMF placeholder text (7.3).
- Call-count/recording-double assertions: Compose is queried exactly once per
  fleet that has a Compose_File (5.1), never for a fleet without one (5.8), and
  `git show`/`cat-file` is never invoked when there is no Migration_State (8.6).
- Timing/concurrency bounds measured with controllable-delay test doubles
  rather than real Docker/Git: full dashboard response ≤15s (4.9) and ≤12s
  specifically under parallel Compose queries (5.9).
- **Example-fleets integration suite** (Requirement 10), run against
  the Example_Fleets_Location with Docker, internet access and the
  browser replaced by test doubles (`ComposePsRunner` fake,
  `browser_opener` no-op). The location is read from the environment variable
  `DOCTOR_ROS_EXAMPLE_FLEETS` and defaults to the `examples/` Git submodule of
  this repository (the example-fleets repository) when the variable is unset
  (10.8). No test hard-codes a machine-specific path. The submodule is pinned to
  a commit from before `hospital_fleets` existed, so the tests expect
  `my_hospital_fleet` always and expect `hospital_fleets` only when the folder
  `hospital_fleets` exists at the location:
  - discovery finds `my_hospital_fleet`, and `hospital_fleets` when its folder
    exists, with distinct `fleet_id`s (10.1);
  - `/` returns 200 and contains a row for each expected fleet (10.2);
  - `/fleet/<id>` returns 200 for each expected fleet and 404 for an unknown id (10.3);
  - every bound socket of the running server resolves to `127.0.0.1` (10.4);
  - these tests are skipped (not passed) when the location does not exist or is
    empty (CI checks out without submodules); the skip reason names the
    resolved location and `DOCTOR_ROS_EXAMPLE_FLEETS` (10.6);
  - reading the report/chart from `my_hospital_fleet`'s current state (today,
    `analyze: incomplete` on `ros2-jazzy-doctor`, not yet `migrate: success`)
    confirms the repository's checked-out branch, `git status --porcelain`
    output and index are identical before and after the read (10.7), exercising
    both the "no migration recorded"/"history unreadable" branches on the
    current fixture state and, where a `migrate: success` commit is later
    present, the full report/chart read path — both are covered by Property 8
    and Property 12 at the unit level regardless of the fixture's current state,
    with this integration pass as the real-repository regression check.
  - the suite is marked so it participates in the existing
    `pytest -m 'not ros_containers and not rmf_containers and not fleet_demo'`
    default filter correctly (no real `docker compose` execution needed for
    these four checks; a Compose test double is injected).
- **Manual smoke check** (not an automated test), done once before the PR: run
  `doctor-ros start` against `C:\Users\marim\Documents\example-fleets` (a
  checkout that has `hospital_fleets`) and use `curl` on the Dashboard_Page to
  confirm that rows for both `my_hospital_fleet` and `hospital_fleets` are
  returned (3.7). This is the only place that path appears.

All scratch files produced while developing or debugging this feature (temporary
compose fixtures, ad hoc server logs, etc.) go under `%TEMP%`, never inside the
repository.

---

## Phase 2 (specified now, not built in this phase)

Everything below documents Requirements 11-14 for later work. No code for this
section ships with Phase 1.

### Phase 2 starting point: get the generated ROS 2 fleet to actually come up

The generated `migration/deploy/demo/compose.yaml` tree
(`doctor_ros/deploy/demo.py`) has never been run end-to-end — Requirement 11.1
makes "run it until every Robot_Service stays up for 30 consecutive seconds, and
record every fix" the first Phase 2 task, before any dashboard integration work.

**Recorded fixes (placeholder — to be filled in during Phase 2 execution):**

| # | Failing service | Cause | Fix |
|---|---|---|---|
| — | _(not yet attempted)_ | _(leave filled in once the demo has actually been run)_ | — |

### Running a migrated fleet from a worktree

```mermaid
sequenceDiagram
    participant U as User (Fleet_Page)
    participant D as Dashboard_Server
    participant G as Git (main repo)
    participant W as Migration_Worktree
    U->>D: Start ROS 2 fleet
    D->>G: is Migration_Branch checked out in the main worktree?
    alt not checked out elsewhere
        D->>G: git worktree add --detach <path> <migration_branch>
        D->>W: docker compose up (api-server, dashboard, robots)
    else already checked out in main worktree
        D->>G: run fleet directly from main working tree
    end
    D->>U: poll container/service state every 2s until running or 120s timeout
```

- One `Migration_Worktree` per fleet, created outside the fleet folder (so the
  source branch stays checked out in the main working tree) and reused on
  subsequent starts rather than recreated (11.2, 11.3); if the branch happens to
  already be checked out in the main working tree, the fleet runs there instead
  and no worktree is created (11.5).
- Stopping runs the fixed `compose down` template, keeps the worktree for reuse,
  and updates Live_Status once Compose reports no running Robot_Service (11.4).
- Any compose/worktree failure shows the last 50 output lines (or all of them if
  fewer), leaves the main repository's branch/index/working tree untouched, and
  a non-finishing command after 120s is abandoned with `start timed out` plus the
  tail of its output (11.6, 11.7).

### Open-RMF view and start/stop buttons

- `rmf-web`'s `api-server` and `dashboard` containers are added to the
  per-fleet compose set, published on `127.0.0.1` only (12.5). The Fleet_Page
  embeds the dashboard in an iframe once both containers are confirmed running
  (12.1); otherwise it shows a `Start ROS 2 fleet` button (12.2).
- Pressing start disables the button, starts api-server + dashboard + the
  fleet's Robot_Services, and shows a per-container/service state line
  (`starting`/`running`/`failed`) refreshed at least every 2 seconds (12.3); a
  second press while a start is in progress is ignored outright (12.8).
- Success within 120s embeds the dashboard and flips to `Stop ROS 2 fleet`
  (12.4); failure to answer in time leaves containers running but shows
  `Open-RMF did not start` plus output tail and the `Start` button again
  (12.6); a hard Compose start failure names the failed
  container/service alongside the same message (12.7).
- Stop tears down `rmf-web` and the Robot_Services, then removes the embedded
  frame and restores the `Start` button (12.9); a stop that doesn't finish
  within 60s, or errors, keeps showing `Stop ROS 2 fleet` with the output tail
  (12.10).

### Sending a goal

- While the api-server is running, the Fleet_Page shows a robot selector and a
  place selector sourced from `Fleet_Profile` (13.1, disabled with explanatory
  text when the api-server is down (13.7) or the profile has no robots/waypoints
  (13.8)). Submitting a valid pair sends exactly one Open-RMF task and shows the
  returned task id/state within 10s (13.2); an unknown robot/place is rejected
  with 400 before anything is sent to the api-server (13.3); a missing
  selection is rejected the same way (13.6); an api-server rejection or timeout
  is shown as an error with no retry (13.4, 13.5).

### Editing robot details

- The Fleet_Page shows one edit form per robot sourced from `Fleet_Profile`
  (name, colour, plan, and every other defined field) (14.1). A save validates
  against the profile schema, writes changes with `provenance: user` on each
  changed value, regenerates the fleet config, and — if that generation
  succeeds and the services were running — restarts the Robot_Services (14.2,
  14.3). A failed validation leaves the profile untouched, returns 400, and
  echoes field-level errors plus the user's in-progress form values (14.4); a
  failed generation restores the previous profile, skips the restart, and shows
  the generation error tail (14.5). Colour must match `#RRGGBB` (14.6); names
  must be non-empty, ≤64 chars, and unique among the fleet's robots (14.7); an
  unknown robot name in a save request is rejected with 400 without touching the
  profile (14.8); a profile that can't be read or written leaves state
  unchanged and names the path in the error (14.9).
- **Round trip (14.10):** for any valid robot details, saving and then reading
  `Fleet_Profile` produces the same robot details — this will become a
  Phase 2 correctness property analogous to Property 17 above, once the save
  path is designed in detail.
