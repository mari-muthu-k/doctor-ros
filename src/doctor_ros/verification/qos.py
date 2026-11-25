"""Pure ROS 2 QoS compatibility checks for mapped Fleet Interface topics."""

from __future__ import annotations

from typing import Mapping

from doctor_ros.domain.baseline import EndpointInfo, RosGraph, TopicMapping, TopicsSpec
from doctor_ros.domain.verification import CheckResult, Criterion

from .topics_draft import is_infrastructure_node
from .verdicts import make_check

_ALIASES = {
    "RELIABLE": "RELIABLE",
    "BEST_EFFORT": "BEST_EFFORT",
    "BESTEFFORT": "BEST_EFFORT",
    "VOLATILE": "VOLATILE",
    "TRANSIENT_LOCAL": "TRANSIENT_LOCAL",
    "TRANSIENTLOCAL": "TRANSIENT_LOCAL",
    "KEEP_LAST": "KEEP_LAST",
    "KEEP_ALL": "KEEP_ALL",
}


def normalize(value: str | None) -> str | None:
    """Return a canonical QoS policy value, or None when it is unknown."""

    if value is None:
        return None
    text = str(value).strip().upper().split(".")[-1].replace(" ", "_")
    return _ALIASES.get(text)


def reliability_compatible(publisher: str | None, subscriber: str | None) -> bool | None:
    publisher, subscriber = normalize(publisher), normalize(subscriber)
    if publisher is None or subscriber is None:
        return None
    return not (publisher == "BEST_EFFORT" and subscriber == "RELIABLE")


def durability_compatible(publisher: str | None, subscriber: str | None) -> bool | None:
    publisher, subscriber = normalize(publisher), normalize(subscriber)
    if publisher is None or subscriber is None:
        return None
    return not (publisher == "VOLATILE" and subscriber == "TRANSIENT_LOCAL")


def _history(qos: Mapping[str, str] | None) -> str:
    if qos is None:
        return "unknown"
    kind = normalize(qos.get("history")) or "unknown"
    return f"{kind}({qos.get('depth', '?')})" if kind == "KEEP_LAST" else kind


def _qos_text(qos: Mapping[str, str] | None) -> str:
    if qos is None:
        return "unknown"
    return ", ".join(f"{key}={qos[key]}" for key in sorted(qos))


def _expected_checks(
    mapping: TopicMapping,
    endpoint: EndpointInfo,
    role: str,
    evidence_path: str,
) -> list[Criterion]:
    expected = mapping.expected_qos
    criteria: list[Criterion] = []
    qos = endpoint.qos
    label = f"{role}:{endpoint.node}@{mapping.ros2_name}"
    wanted_history = normalize(expected.get("history"))
    if wanted_history:
        observed_history = normalize(qos.get("history")) if qos else None
        observed_depth = qos.get("depth") if qos else None
        if qos is None or observed_history is None:
            passed = None
        else:
            passed = observed_history == wanted_history and (
                wanted_history != "KEEP_LAST" or str(observed_depth) == str(expected.get("depth"))
            )
        criteria.append(Criterion(
            f"history:{label}", True, passed,
            f"history {wanted_history}" + (f" depth {expected.get('depth')}" if wanted_history == "KEEP_LAST" else ""),
            f"history {_history(qos)}", evidence_path,
        ))
    for policy in ("durability", "reliability"):
        if policy == "durability" and role != "publisher":
            continue  # latch is a publisher property in ROS 1
        wanted = normalize(expected.get(policy))
        if not wanted:
            continue
        observed = normalize(qos.get(policy)) if qos else None
        criteria.append(Criterion(
            f"{policy}:{label}", True, None if observed is None else observed == wanted,
            f"{policy} {wanted}", f"{policy} {observed or 'unknown'}", evidence_path,
        ))
    return criteria


def check_qos(observed: RosGraph, spec: TopicsSpec, *, evidence_path: str) -> CheckResult:
    """Check every publisher/subscriber pair on mapped topics plus expected profiles."""

    criteria: list[Criterion] = []
    pairs: list[dict[str, object]] = []
    for mapping in spec.topic_mappings():
        topic = mapping.ros2_name
        publishers = [e for e in observed.publishers.get(topic, ()) if not is_infrastructure_node(e.node)]
        subscribers = [e for e in observed.subscribers.get(topic, ()) if not is_infrastructure_node(e.node)]
        for publisher in publishers:
            for subscriber in subscribers:
                pub_qos, sub_qos = publisher.qos or {}, subscriber.qos or {}
                label = f"{publisher.node}->{subscriber.node}@{topic}"
                reliability = reliability_compatible(
                    pub_qos.get("reliability") if publisher.qos is not None else None,
                    sub_qos.get("reliability") if subscriber.qos is not None else None,
                )
                durability = durability_compatible(
                    pub_qos.get("durability") if publisher.qos is not None else None,
                    sub_qos.get("durability") if subscriber.qos is not None else None,
                )
                criteria.append(Criterion(
                    f"reliability:{label}", True, reliability,
                    "a RELIABLE subscription needs a RELIABLE publisher",
                    f"publisher {pub_qos.get('reliability', 'unknown')}, subscriber {sub_qos.get('reliability', 'unknown')}",
                    evidence_path,
                ))
                criteria.append(Criterion(
                    f"durability:{label}", True, durability,
                    "a TRANSIENT_LOCAL subscription needs a TRANSIENT_LOCAL publisher",
                    f"publisher {pub_qos.get('durability', 'unknown')}, subscriber {sub_qos.get('durability', 'unknown')}",
                    evidence_path,
                ))
                # ROS 2 matches endpoints regardless of history; report both settings.
                criteria.append(Criterion(
                    f"history:{label}", True,
                    None if publisher.qos is None or subscriber.qos is None else True,
                    "any history (ROS 2 does not reject on history)",
                    f"publisher {_history(publisher.qos)}, subscriber {_history(subscriber.qos)}",
                    evidence_path,
                ))
                pairs.append({
                    "topic": topic,
                    "publisher": publisher.node,
                    "subscriber": subscriber.node,
                    "publisher_qos": _qos_text(publisher.qos),
                    "subscriber_qos": _qos_text(subscriber.qos),
                    "compatible": reliability is not False and durability is not False,
                })
        if mapping.expected_qos:
            own = publishers if mapping.direction == "output" else subscribers
            role = "publisher" if mapping.direction == "output" else "subscriber"
            for endpoint in own:
                criteria.extend(_expected_checks(mapping, endpoint, role, evidence_path))
    return make_check(
        "qos",
        spec.robot_id,
        criteria,
        default_evidence=evidence_path,
        evidence=(evidence_path,),
        details={"pairs": pairs},
    )


__all__ = [
    "check_qos",
    "durability_compatible",
    "normalize",
    "reliability_compatible",
]
