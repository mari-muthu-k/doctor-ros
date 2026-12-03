"""Helper source inlined into migrated Python scripts.

No import path is guaranteed to exist where a migrated script runs, so these
helpers are never imported.  The migration rules paste the pieces a script
needs into that script, right after its imports.  Each piece defines exactly
the names listed in ``Piece.defines``, which lets a second migration pass
recognise a piece that is already present and skip it.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass


@dataclass(frozen=True)
class Piece:
    name: str
    defines: tuple[str, ...]
    imports: tuple[str, ...]
    requires: tuple[str, ...]
    code: str


_SPIN = Piece(
    "spin",
    ("_doctor_ros_spin_in_background", "_doctor_ros_wait_for_shutdown"),
    ("import rclpy", "import threading", "from rclpy.executors import MultiThreadedExecutor"),
    (),
    '''def _doctor_ros_spin_in_background(node):
    """Spin ``node`` in a MultiThreadedExecutor on a daemon thread.

    ROS 1 ran callbacks on their own threads. In ROS 2 they only run while an
    executor spins, so a script that blocks its main thread needs this.
    """
    executor = MultiThreadedExecutor()
    executor.add_node(node)

    def _run():
        try:
            executor.spin()
        except Exception:
            pass  # the context was shut down while spinning

    threading.Thread(target=_run, daemon=True).start()
    return executor


def _doctor_ros_wait_for_shutdown():
    """Block until rclpy shuts down (replaces ROS 1 spin() next to a background executor)."""
    event = threading.Event()
    while rclpy.ok():
        event.wait(0.1)''',
)

_SECONDS = Piece(
    "seconds",
    ("_doctor_ros_seconds",),
    (),
    (),
    '''def _doctor_ros_seconds(value):
    """Seconds as a float from a number or an rclpy Duration."""
    nanoseconds = getattr(value, "nanoseconds", None)
    return nanoseconds / 1e9 if nanoseconds is not None else float(value)''',
)

_TOSEC = Piece(
    "tosec",
    ("_doctor_ros_to_sec", "_doctor_ros_is_zero"),
    (),
    (),
    '''def _doctor_ros_to_sec(value):
    """ROS 1 to_sec() for an rclpy Time or Duration and for a builtin_interfaces message."""
    nanoseconds = getattr(value, "nanoseconds", None)
    if nanoseconds is not None:
        return nanoseconds / 1e9
    return value.sec + value.nanosec / 1e9


def _doctor_ros_is_zero(value):
    """ROS 1 is_zero()."""
    return _doctor_ros_to_sec(value) == 0''',
)

_DICT_PARAMETER = Piece(
    "dict_parameter",
    ("_doctor_ros_dict_parameter",),
    (),
    (),
    '''def _doctor_ros_dict_parameter(node, name, default):
    """ROS 1 dict parameter: the nested ``<name>.<key>`` parameters, merged over ``default``.

    ROS 2 has no dict parameter type; a launch file passes a mapping as nested
    parameters. Each key given at launch is declared and read. rclpy keeps the
    launch values in Node._parameter_overrides; it has no public getter.
    """
    prefix = name + "."
    values = dict(default)
    for key in sorted(getattr(node, "_parameter_overrides", {})):
        if key.startswith(prefix):
            if node.has_parameter(key):
                values[key[len(prefix):]] = node.get_parameter(key).value
            else:
                values[key[len(prefix):]] = node.declare_parameter(key).value
    return values''',
)

_MESSAGE = Piece(
    "message",
    ("_doctor_ros_message",),
    (),
    (),
    '''def _doctor_ros_message(msg_type, *args):
    """ROS 1 publish(*args): a message instance is used as is, other values fill the fields in order."""
    if len(args) == 1 and isinstance(args[0], msg_type):
        return args[0]
    return msg_type(**dict(zip(msg_type.get_fields_and_field_types(), args)))''',
)

_RATE = Piece(
    "rate",
    ("_DoctorRosRate",),
    ("from rclpy.duration import Duration",),
    (),
    '''class _DoctorRosRate:
    """ROS 1 Rate driven by the node clock, so it follows simulated time."""

    def __init__(self, node, hz):
        self._clock = node.get_clock()
        self._period = Duration(seconds=1.0 / float(hz))
        self._next = self._clock.now() + self._period

    def sleep(self):
        now = self._clock.now()
        remaining = self._next - now
        if remaining.nanoseconds > 0:
            self._clock.sleep_for(remaining)
            self._next = self._next + self._period
        elif -remaining.nanoseconds > self._period.nanoseconds:
            self._next = now + self._period  # late by more than a period: restart
        else:
            self._next = self._next + self._period''',
)

_WAIT_MESSAGE = Piece(
    "wait_for_message",
    ("_doctor_ros_wait_for_message",),
    (
        "import rclpy",
        "import threading",
        "from rclpy.qos import QoSProfile, QoSDurabilityPolicy",
        "from rclpy.wait_for_message import wait_for_message as _doctor_ros_rclpy_wait_for_message",
    ),
    ("seconds",),
    '''def _doctor_ros_wait_for_message(node, topic, msg_type, timeout=None, latched=False):
    """ROS 1 wait_for_message: return the next message, raise TimeoutError after ``timeout`` seconds.

    ``latched`` subscribes TRANSIENT_LOCAL, so the last message of a latched topic arrives even
    when it was published before this call (ROS 1 did that for every latched topic).
    A node that an executor already spins (_doctor_ros_spin_in_background) gets the message
    through a subscription callback: rclpy's wait_for_message would race that executor for it.
    """
    seconds = None if timeout is None else _doctor_ros_seconds(timeout)
    if latched:
        qos = QoSProfile(depth=1, durability=QoSDurabilityPolicy.TRANSIENT_LOCAL)
    else:
        qos = QoSProfile(depth=1)
    if node.executor is None:
        received, message = _doctor_ros_rclpy_wait_for_message(
            msg_type, node, topic, qos_profile=qos, time_to_wait=-1.0 if seconds is None else seconds,
        )
        if not received:
            raise TimeoutError("timed out waiting for a message on %s" % topic)
        return message
    got = threading.Event()
    box = []

    def _on_message(msg):
        if not box:
            box.append(msg)
            got.set()

    subscription = node.create_subscription(msg_type, topic, _on_message, qos)
    try:
        waited = 0.0
        while rclpy.ok() and not got.wait(0.1):
            waited += 0.1
            if seconds is not None and waited >= seconds:
                break
    finally:
        node.destroy_subscription(subscription)
    if not box:
        raise TimeoutError("timed out waiting for a message on %s" % topic)
    return box[0]''',
)


_WAIT_SERVICE = Piece(
    "wait_for_service",
    ("_doctor_ros_wait_for_service",),
    ("import rclpy", "import threading", "from rclpy.duration import Duration"),
    ("seconds",),
    '''def _doctor_ros_wait_for_service(node, service, timeout=None):
    """ROS 1 wait_for_service: return once ``service`` exists, raise TimeoutError after ``timeout`` seconds."""
    name = node.resolve_service_name(service)
    clock = node.get_clock()
    deadline = None
    if timeout is not None:
        deadline = clock.now() + Duration(seconds=_doctor_ros_seconds(timeout))
    event = threading.Event()
    while rclpy.ok():
        if any(name == known for known, _types in node.get_service_names_and_types()):
            return
        if deadline is not None and clock.now() >= deadline:
            raise TimeoutError("timed out waiting for service %s" % name)
        event.wait(0.1)''',
)

_CALL = Piece(
    "call_service",
    ("_DoctorRosServiceException", "_doctor_ros_call_service"),
    (),
    (),
    '''class _DoctorRosServiceException(Exception):
    """A service call failed (replaces ROS 1 ServiceException)."""


def _doctor_ros_call_service(client, request):
    """ROS 1 ServiceProxy call: block for the response, raise _DoctorRosServiceException on failure."""
    if not client.service_is_ready():
        raise _DoctorRosServiceException("service %s is not available" % client.srv_name)
    try:
        response = client.call(request)
    except Exception as error:
        raise _DoctorRosServiceException(str(error)) from error
    if response is None:
        raise _DoctorRosServiceException("service %s returned no response" % client.srv_name)
    return response''',
)

_MOVE_BASE = Piece(
    "move_base",
    ("_DoctorRosMoveBaseClient",),
    (
        "import rclpy",
        "import threading",
        "from action_msgs.msg import GoalStatus",
        "from nav2_msgs.action import NavigateToPose",
        "from rclpy.action import ActionClient",
        "from rclpy.duration import Duration",
        "from std_srvs.srv import Trigger",
        "import time",
    ),
    ("seconds",),
    '''class _DoctorRosMoveBaseClient:
    """The ROS 1 move_base SimpleActionClient behaviour on a Nav2 NavigateToPose ActionClient.

    Keeps the timeouts and outcomes of the original: wait_for_result(timeout)
    returns False on timeout (measured on the node clock), get_state() is
    compared with GoalStatus.STATUS_SUCCEEDED, cancel_goal() cancels.
    """

    def __init__(self, node, action_name="navigate_to_pose"):
        self._node = node
        self._client = ActionClient(node, NavigateToPose, action_name)
        self._generation = 0
        self._done = None
        self._handle = None
        self._result = None
        self._rejected = False
        self._cancel_requested = False

    def wait_for_server(self, timeout=None):
        """ROS 1 move_base offered its action only once it could take goals. Nav2 offers
        navigate_to_pose before its lifecycle manager activates the stack and rejects goals until
        then, so this also waits for lifecycle_manager_navigation/is_active to report true.
        Without that service (no Nav2 lifecycle manager in this namespace) the action server is enough.
        """
        seconds = None if timeout is None else _doctor_ros_seconds(timeout)
        if seconds is not None and seconds <= 0:
            seconds = None  # a zero ROS 1 Duration means wait forever
        start = time.monotonic()
        if not self._client.wait_for_server(timeout_sec=seconds):
            return False
        active = self._node.create_client(Trigger, "lifecycle_manager_navigation/is_active")
        try:
            pause = threading.Event()
            while rclpy.ok():
                left = None if seconds is None else seconds - (time.monotonic() - start)
                if left is not None and left <= 0:
                    return False
                if active.wait_for_service(timeout_sec=1.0 if left is None else min(1.0, left)):
                    future = active.call_async(Trigger.Request())
                    answered = threading.Event()
                    future.add_done_callback(lambda _done: answered.set())
                    answered.wait(5.0)
                    response = future.result() if future.done() else None
                    if response is not None and response.success:
                        return True
                elif time.monotonic() - start > 30.0:
                    return True  # no Nav2 lifecycle manager here: the action server is all there is
                pause.wait(1.0)
            return False
        finally:
            self._node.destroy_client(active)

    def send_goal(self, goal):
        self._generation += 1
        generation = self._generation
        self._done = threading.Event()
        self._handle = None
        self._result = None
        self._rejected = False
        self._cancel_requested = False
        future = self._client.send_goal_async(goal)
        future.add_done_callback(lambda done: self._on_goal_response(generation, done))

    def _on_goal_response(self, generation, future):
        if generation != self._generation:
            return
        try:
            handle = future.result()
        except Exception:
            self._rejected = True
            self._done.set()
            return
        if not handle.accepted:
            self._rejected = True
            self._done.set()
            return
        self._handle = handle
        if self._cancel_requested:
            handle.cancel_goal_async()
        handle.get_result_async().add_done_callback(lambda done: self._on_result(generation, done))

    def _on_result(self, generation, future):
        if generation != self._generation:
            return
        try:
            self._result = future.result()
        except Exception:
            self._rejected = True
        self._done.set()

    def wait_for_result(self, timeout=None):
        done = self._done
        if done is None:
            return False
        clock = self._node.get_clock()
        seconds = None if timeout is None else _doctor_ros_seconds(timeout)
        deadline = None
        if seconds is not None and seconds > 0:
            deadline = clock.now() + Duration(seconds=seconds)
        while rclpy.ok() and not done.is_set():
            if deadline is not None and clock.now() >= deadline:
                return False
            done.wait(0.05)
        return done.is_set()

    def get_state(self):
        if self._result is not None:
            return self._result.status
        if self._rejected:
            return GoalStatus.STATUS_ABORTED
        if self._handle is not None:
            return self._handle.status
        return GoalStatus.STATUS_UNKNOWN

    def get_goal_status_text(self):
        if self._result is not None:
            text = getattr(self._result.result, "error_msg", "")
            if text:
                return text
            names = {
                GoalStatus.STATUS_SUCCEEDED: "SUCCEEDED",
                GoalStatus.STATUS_ABORTED: "ABORTED",
                GoalStatus.STATUS_CANCELED: "CANCELED",
            }
            return names.get(self._result.status, "")
        if self._rejected:
            return "goal rejected"
        return ""

    def cancel_goal(self):
        if self._handle is not None:
            self._handle.cancel_goal_async()
        else:
            self._cancel_requested = True''',
)

PIECES: dict[str, Piece] = {
    piece.name: piece
    for piece in (_SECONDS, _SPIN, _TOSEC, _DICT_PARAMETER, _MESSAGE, _RATE, _WAIT_MESSAGE, _WAIT_SERVICE, _CALL, _MOVE_BASE)
}


def module_level_names(tree: ast.Module) -> set[str]:
    """Names defined by top-level def, class and assignment statements."""
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
    return names


def has_import(tree: ast.Module, statement: str) -> bool:
    """True when an equivalent top-level import statement is already present."""
    wanted = ast.parse(statement).body[0]
    for node in tree.body:
        if isinstance(wanted, ast.Import) and isinstance(node, ast.Import):
            if all(any(a.name == w.name and a.asname == w.asname for a in node.names) for w in wanted.names):
                return True
        if isinstance(wanted, ast.ImportFrom) and isinstance(node, ast.ImportFrom):
            if node.module == wanted.module and node.level == wanted.level and all(
                any(a.name == w.name and a.asname == w.asname for a in node.names) for w in wanted.names
            ):
                return True
    return False


def compose_preamble(tree: ast.Module, imports: list[str], pieces: set[str], assume: frozenset[str] = frozenset()) -> str:
    """Import lines and helper code to paste after the last import, or ``""``.

    Pieces already defined at module level are skipped, so migrating an
    already migrated file adds nothing.
    """
    defined = module_level_names(tree)
    order: list[str] = []

    def add(name: str) -> None:
        piece = PIECES[name]
        for required in piece.requires:
            add(required)
        if name not in order and not all(item in defined for item in piece.defines):
            order.append(name)

    for name in sorted(pieces):
        add(name)
    lines: list[str] = []
    for statement in [*imports, *(item for name in order for item in PIECES[name].imports)]:
        if statement not in lines and statement not in assume and not has_import(tree, statement):
            lines.append(statement)
    codes = [PIECES[name].code for name in order]
    text = "\n".join(lines)
    if codes:
        text = (text + "\n\n\n" if text else "") + "\n\n\n".join(codes)
    return text
