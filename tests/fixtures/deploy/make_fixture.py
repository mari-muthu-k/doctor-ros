"""Regenerate verification.json and topics/*.yaml in this fixture: ``uv run python tests/fixtures/deploy/make_fixture.py``."""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path[:0] = [str(HERE.parents[2] / "src"), str(HERE.parents[1])]

from doctor_ros.domain.baseline import TopicMapping, TopicsSpec  # noqa: E402
from fakes.deploy import topics_spec, verification_report  # noqa: E402

VERDICTS = {"linen_bot": "PASS", "meal_bot": "PARTIAL", "tray_bot": "FAIL"}
PAIRS = {"linen_bot": [{
    "topic": "/linen_bot/odom", "publisher": "/linen_bot/base", "subscriber": "/fleet_adapter", "compatible": True,
    "publisher_qos": "depth=5, durability=VOLATILE, history=KEEP_LAST, reliability=RELIABLE",
    "subscriber_qos": "depth=5, durability=VOLATILE, history=KEEP_LAST, reliability=RELIABLE",
}]}


def main() -> None:
    report = verification_report(VERDICTS, PAIRS)
    (HERE / "verification.json").write_text(json.dumps(report.to_dict(), indent=2, sort_keys=True) + "\n",
                                            encoding="utf-8", newline="\n")
    (HERE / "topics").mkdir(exist_ok=True)
    for robot_id in VERDICTS:
        spec = topics_spec(robot_id)
        if robot_id == "linen_bot":
            # A custom message type with a recorded ROS 2 type: bridged, and listed as a bridge build requirement.
            spec = TopicsSpec(robot_id, topics=spec.topics + (TopicMapping(
                "/linen_bot/tray", "/linen_bot/tray", "ward_msgs/TrayState", "ward_msgs/msg/TrayState", "output"),))
        (HERE / "topics" / f"{robot_id}.yaml").write_text(spec.to_yaml(), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
