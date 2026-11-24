"""Pure comparison of the recorded ROS 1 graph with the running ROS 2 graph."""

from __future__ import annotations

from doctor_ros.domain.baseline import RosGraph, TopicsSpec
from doctor_ros.domain.verification import CheckResult, Criterion

from .topics_draft import is_infrastructure_node
from .verdicts import make_check


def _app_nodes(graph: RosGraph) -> list[str]:
    return sorted(node for node in graph.nodes if not is_infrastructure_node(node))


def diff_graph(
    baseline: RosGraph,
    observed: RosGraph,
    spec: TopicsSpec,
    *,
    evidence_path: str,
) -> CheckResult:
    """Report missing nodes, topics and connections, using topics.yaml mappings."""

    topic_map = {item.ros1_name: item.ros2_name for item in spec.topic_mappings()}

    def node(name: str) -> str:
        return spec.node_map.get(name, name)

    criteria: list[Criterion] = []
    missing_nodes: list[dict[str, str]] = []
    missing_topics: list[dict[str, str]] = []
    missing_connections: list[dict[str, str]] = []
    found = {"nodes": [], "topics": [], "connections": []}

    for ros1 in _app_nodes(baseline):
        expected = node(ros1)
        present = expected in observed.nodes
        criteria.append(Criterion(
            f"node:{ros1}", True, present, f"ROS 2 node {expected} (from ROS 1 {ros1})",
            "running" if present else "not running", evidence_path,
        ))
        (found["nodes"] if present else missing_nodes).append({"ros1": ros1, "ros2": expected})

    for mapping in spec.topic_mappings():
        present = mapping.ros2_name in observed.topics
        criteria.append(Criterion(
            f"topic:{mapping.ros1_name}", True, present,
            f"{mapping.direction} topic {mapping.ros2_name} ({mapping.ros2_type or 'any type'}) mapped from {mapping.ros1_name}",
            f"present as {observed.topics.get(mapping.ros2_name)}" if present else "not advertised or subscribed",
            evidence_path,
        ))
        (found["topics"] if present else missing_topics).append({
            "ros1": mapping.ros1_name, "ros2": mapping.ros2_name, "direction": mapping.direction,
        })

    for ros1_topic in sorted(topic_map):
        ros2_topic = topic_map[ros1_topic]
        publishers = [e.node for e in baseline.publishers.get(ros1_topic, ()) if not is_infrastructure_node(e.node)]
        subscribers = [e.node for e in baseline.subscribers.get(ros1_topic, ()) if not is_infrastructure_node(e.node)]
        observed_publishers = {e.node for e in observed.publishers.get(ros2_topic, ())}
        observed_subscribers = {e.node for e in observed.subscribers.get(ros2_topic, ())}
        for source in sorted(set(publishers)):
            for destination in sorted(set(subscribers)):
                expected = (node(source), ros2_topic, node(destination))
                present = expected[0] in observed_publishers and expected[2] in observed_subscribers
                record = {"source": expected[0], "topic": ros2_topic, "destination": expected[2],
                          "ros1": f"{source} -> {ros1_topic} -> {destination}"}
                criteria.append(Criterion(
                    f"connection:{source}->{ros1_topic}->{destination}", True, present,
                    f"{expected[0]} publishes {ros2_topic} to {expected[2]}",
                    "connected" if present else "connection missing", evidence_path,
                ))
                (found["connections"] if present else missing_connections).append(record)

    extra_nodes = sorted(
        item for item in observed.nodes
        if not is_infrastructure_node(item) and item not in {node(n) for n in baseline.nodes}
    )
    return make_check(
        "graph",
        spec.robot_id,
        criteria,
        default_evidence=evidence_path,
        evidence=(evidence_path,),
        details={
            "missing_nodes": missing_nodes,
            "missing_topics": missing_topics,
            "missing_connections": missing_connections,
            "found": found,
            "extra_nodes": extra_nodes,
        },
    )


__all__ = ["diff_graph"]
