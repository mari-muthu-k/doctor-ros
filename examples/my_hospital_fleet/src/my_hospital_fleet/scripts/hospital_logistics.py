"""Physical cargo for the mission runner: items that exist in Gazebo, sit at stations,
get picked up onto the robot's cargo slots, ride along, and get dropped off.

Items are kinematic, collision-free Gazebo models (see config/items.yaml). While an item
is on the robot it is pinned to a slot by publishing its pose relative to the robot model
on /gazebo/set_model_state. Pickup/drop-off is animated as a short lifting arc.

Station behaviour (all optional, per station in the mission file):
  supplies:   {type: n}            keep n items of this type available here (restocked after pickup)
  consumes:   {type: seconds}      items of this type dropped here disappear after that time
  transforms: {type: [new, sec]}   items of this type turn into `new` after that time
"""
import collections
import itertools
import math
import threading

import rospy
from gazebo_msgs.msg import ModelState
from gazebo_msgs.srv import DeleteModel, GetModelState, GetWorldProperties, SpawnModel
from geometry_msgs.msg import Point, Pose, Quaternion
from nav_msgs.msg import OccupancyGrid

MATERIAL = ("<material><script><uri>file://media/materials/scripts/gazebo.material</uri>"
            "<name>Gazebo/{}</name></script></material>")


def yaw_quat(yaw):
    return Quaternion(0, 0, math.sin(yaw / 2), math.cos(yaw / 2))


def item_sdf(name, spec):
    x, y, z = spec["size"]
    body_h, lid_h = z * 0.9, z * 0.1
    return f"""<?xml version="1.0"?>
<sdf version="1.6"><model name="{name}">
  <link name="item">
    <kinematic>true</kinematic><gravity>false</gravity>
    <inertial><mass>0.5</mass><inertia><ixx>0.01</ixx><iyy>0.01</iyy><izz>0.01</izz></inertia></inertial>
    <visual name="body"><pose>0 0 {body_h / 2} 0 0 0</pose>
      <geometry><box><size>{x} {y} {body_h}</size></box></geometry>{MATERIAL.format(spec["color"])}</visual>
    <visual name="lid"><pose>0 0 {body_h + lid_h / 2} 0 0 0</pose>
      <geometry><box><size>{x + 0.01} {y + 0.01} {lid_h}</size></box></geometry>{MATERIAL.format(spec["accent"])}</visual>
  </link>
</model></sdf>"""


class Item:
    def __init__(self, name, kind):
        self.name, self.kind = name, kind
        self.since = rospy.get_time()   # when it arrived at its current place
        self.spot = None                # (x, y, yaw) while at a station


class Logistics:
    CARRY_HZ = 20.0
    SPOT_STEP = 0.4      # spacing between items at a station (m)
    SPOT_DIST = 0.8      # distance of the drop zone from the robot's stop point (m)

    def __init__(self, robot, mission, items):
        self.robot, self.items = robot, items
        self.stations = mission["stations"]
        self.slots = [tuple(s) for s in mission["slots"]]
        self.restock_after = float(mission.get("restock_after", 45))
        self.carried = [None] * len(self.slots)
        self.at = collections.defaultdict(list)          # station -> [Item]
        self.restock_due = {s: 0.0 for s in self.stations}
        self.counter = itertools.count(1)
        self.lock = threading.RLock()

        rospy.wait_for_service("/gazebo/spawn_sdf_model")
        self.spawn_srv = rospy.ServiceProxy("/gazebo/spawn_sdf_model", SpawnModel)
        self.delete_srv = rospy.ServiceProxy("/gazebo/delete_model", DeleteModel)
        self.get_state = rospy.ServiceProxy("/gazebo/get_model_state", GetModelState)
        self.world = rospy.ServiceProxy("/gazebo/get_world_properties", GetWorldProperties)
        self.pose_pub = rospy.Publisher("/gazebo/set_model_state", ModelState, queue_size=100)
        self.map = rospy.wait_for_message("/map", OccupancyGrid)

        # Items left over from a previous run of this robot's container
        for name in self.world().model_names:
            if name.startswith(self.prefix()):
                self.delete_srv(name)
        self.zone = {s: self._drop_zone(st) for s, st in self.stations.items()}
        self.update_stations()
        rospy.Timer(rospy.Duration(1.0 / self.CARRY_HZ), self._carry_tick)
        rospy.Timer(rospy.Duration(1.0), lambda _: self.update_stations())

    # ------------------------------------------------------------------ helpers
    def prefix(self):
        return self.robot + "__"

    def label(self, kind):
        return self.items[kind]["label"]

    def cargo_text(self):
        with self.lock:
            counts = collections.Counter(i.kind for i in self.carried if i)
        if not counts:
            return "empty"
        return ", ".join("%dx %s" % (n, self.label(k)) for k, n in sorted(counts.items()))

    def _free(self, x, y, radius=0.35):
        """True if the map is free (not occupied/unknown) within radius of (x, y)."""
        m = self.map.info
        r = int(radius / m.resolution)
        cx, cy = int((x - m.origin.position.x) / m.resolution), int((y - m.origin.position.y) / m.resolution)
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                gx, gy = cx + dx, cy + dy
                if not (0 <= gx < m.width and 0 <= gy < m.height):
                    return False
                if dx * dx + dy * dy <= r * r and self.map.data[gy * m.width + gx] != 0:
                    return False
        return True

    def _drop_zone(self, st):
        """Pick the side of the stop point (left / right / behind) with room for a row of items.
        Returns (origin x, origin y, row direction yaw, item yaw)."""
        yaw = math.radians(st.get("yaw", 0.0))
        best = None
        for side in (math.pi / 2, -math.pi / 2, math.pi):
            a = yaw + side
            ox, oy = st["x"] + self.SPOT_DIST * math.cos(a), st["y"] + self.SPOT_DIST * math.sin(a)
            row = a + math.pi / 2  # items line up perpendicular to the offset
            score = sum(self._free(ox + k * self.SPOT_STEP * math.cos(row), oy + k * self.SPOT_STEP * math.sin(row))
                        for k in (0, 1, -1, 2, -2))
            if best is None or score > best[0]:
                best = (score, (ox, oy, row, yaw))
        return best[1]

    def _next_spot(self, station):
        ox, oy, row, yaw = self.zone[station]
        taken = {(round(i.spot[0], 2), round(i.spot[1], 2)) for i in self.at[station] if i.spot}
        for n in itertools.count(0):
            for k in ((0,) if n == 0 else (n, -n)):
                x, y = ox + k * self.SPOT_STEP * math.cos(row), oy + k * self.SPOT_STEP * math.sin(row)
                if (round(x, 2), round(y, 2)) not in taken:
                    return (x, y, yaw)

    def _spawn(self, kind, spot):
        item = Item("%s%s_%d" % (self.prefix(), kind, next(self.counter)), kind)
        p = Pose()
        p.position.x, p.position.y = spot[0], spot[1]
        p.orientation = yaw_quat(spot[2])
        self.spawn_srv(item.name, item_sdf(item.name, self.items[kind]), "", p, "world")
        item.spot = spot
        return item

    def _delete(self, item):
        try:
            self.delete_srv(item.name)
        except rospy.ServiceException as e:
            rospy.logwarn("could not delete %s: %s", item.name, e)

    # ------------------------------------------------------------------ station life
    def update_stations(self):
        """Consume / transform / restock items at stations (runs every second)."""
        now = rospy.get_time()
        with self.lock:
            for s, st in self.stations.items():
                keep = []
                for item in self.at[s]:
                    age = now - item.since
                    if item.kind in st.get("consumes", {}) and age > st["consumes"][item.kind]:
                        self._delete(item)
                        continue
                    if item.kind in st.get("transforms", {}):
                        new_kind, delay = st["transforms"][item.kind]
                        if age > delay:
                            self._delete(item)
                            item = self._spawn(new_kind, item.spot)
                    keep.append(item)
                self.at[s] = keep
                if now >= self.restock_due[s]:
                    for kind, n in st.get("supplies", {}).items():
                        for _ in range(n - sum(i.kind == kind for i in self.at[s])):
                            self.at[s].append(self._spawn(kind, self._next_spot(s)))

    # ------------------------------------------------------------------ carrying
    def _carry_tick(self, _):
        with self.lock:
            riding = [(i, slot) for i, slot in zip(self.carried, self.slots) if i is not None]
        for item, (sx, sy, sz) in riding:
            self.pose_pub.publish(ModelState(model_name=item.name, reference_frame=self.robot,
                                             pose=Pose(position=_point(sx, sy, sz), orientation=yaw_quat(0))))

    def _robot_pose(self):
        p = self.get_state(self.robot, "world").pose
        q = p.orientation
        yaw = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))
        return p.position.x, p.position.y, p.position.z, yaw

    def _slot_world(self, slot):
        rx, ry, rz, ryaw = self._robot_pose()
        sx, sy, sz = slot
        return (rx + sx * math.cos(ryaw) - sy * math.sin(ryaw),
                ry + sx * math.sin(ryaw) + sy * math.cos(ryaw), rz + sz, ryaw)

    def _animate(self, name, start, end, duration=2.0, lift=0.35):
        """Move a model from start to end (x, y, z, yaw world) along a lifting arc."""
        steps = int(duration * self.CARRY_HZ)
        dyaw = math.atan2(math.sin(end[3] - start[3]), math.cos(end[3] - start[3]))
        rate = rospy.Rate(self.CARRY_HZ)
        for k in range(1, steps + 1):
            t = k / steps
            s = t * t * (3 - 2 * t)  # ease in/out
            x, y = start[0] + (end[0] - start[0]) * s, start[1] + (end[1] - start[1]) * s
            z = start[2] + (end[2] - start[2]) * s + lift * math.sin(math.pi * t)
            self.pose_pub.publish(ModelState(model_name=name, reference_frame="world",
                                             pose=Pose(position=_point(x, y, z),
                                                       orientation=yaw_quat(start[3] + dyaw * s))))
            rate.sleep()

    def pickup(self, station, wanted, max_wait=60.0, status=None):
        """Load {kind: n} from the station onto free slots. Supplied kinds are always
        available; others (e.g. trays still being eaten from) are waited for up to max_wait."""
        moved = 0
        with self.lock:  # no restocking while the robot is loading (restock_due is set again below)
            self.restock_due[station] = float("inf")
        for kind, n in wanted.items():
            deadline = rospy.get_time() + max_wait
            while not rospy.is_shutdown():
                with self.lock:
                    here = [i for i in self.at[station] if i.kind == kind]
                    if len(here) < n and kind in self.stations[station].get("supplies", {}):
                        for _ in range(n - len(here)):  # staff bring out extra on demand
                            self.at[station].append(self._spawn(kind, self._next_spot(station)))
                        here = [i for i in self.at[station] if i.kind == kind]
                if len(here) >= n or rospy.get_time() > deadline:
                    break
                if status:
                    status("waiting for %s at %s" % (self.label(kind), self.stations[station]["label"]))
                rospy.sleep(2.0)
            for item in here[:n]:
                with self.lock:
                    if None not in self.carried:
                        rospy.logwarn("%s: no free cargo slot for %s", self.robot, item.name)
                        self.restock_due[station] = rospy.get_time() + self.restock_after
                        return moved
                    slot_i = self.carried.index(None)
                    self.at[station].remove(item)
                start = (item.spot[0], item.spot[1], 0.0, item.spot[2])
                self._animate(item.name, start, self._slot_world(self.slots[slot_i]))
                with self.lock:
                    self.carried[slot_i] = item
                moved += 1
        with self.lock:
            self.restock_due[station] = rospy.get_time() + self.restock_after
        return moved

    def dropoff(self, station, wanted):
        """Unload {kind: n} from the robot onto the station's drop zone."""
        moved = 0
        for kind, n in wanted.items():
            for _ in range(n):
                with self.lock:
                    slot_i = next((k for k, i in enumerate(self.carried) if i and i.kind == kind), None)
                    if slot_i is None:
                        break
                    item, self.carried[slot_i] = self.carried[slot_i], None
                    spot = self._next_spot(station)
                    item.spot = spot  # reserve the spot before the animation
                    self.at[station].append(item)
                    item.since = float("inf")  # not "at" the station until it lands
                self._animate(item.name, self._slot_world(self.slots[slot_i]), (spot[0], spot[1], 0.0, spot[2]))
                item.since = rospy.get_time()
                moved += 1
        return moved


def _point(x, y, z):
    return Point(x, y, z)
