"""Pure comparison of baseline outputs with outputs replayed through migrated nodes."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from doctor_ros.domain.baseline import MessageSample, Tolerances, TopicsSpec
from doctor_ros.domain.verification import CheckResult, Criterion

from .topics_draft import INFRASTRUCTURE_TOPICS
from .verdicts import make_check

Samples = Mapping[str, Sequence[MessageSample]]


def map_field(path: str, field_map: Mapping[str, str]) -> str:
    """Rename a ROS 1 field path through the longest matching ``field_map`` prefix."""

    for source in sorted(field_map, key=len, reverse=True):
        if path == source or path.startswith(source + "."):
            return field_map[source] + path[len(source):]
    return path


def _ignored(path: str, ignore: Sequence[str]) -> bool:
    return any(path == item or path.startswith(item + ".") for item in ignore)


def comparable(fields: Mapping[str, Any], tolerances: Tolerances, field_map: Mapping[str, str] | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for path, value in fields.items():
        target = map_field(path, field_map or {})
        if not _ignored(target, tolerances.ignore_fields) and not _ignored(path, tolerances.ignore_fields):
            result[target] = value
    return result


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def close(expected: Any, observed: Any, tolerances: Tolerances) -> bool:
    if _is_number(expected) and _is_number(observed):
        return abs(float(observed) - float(expected)) <= tolerances.numeric_abs + tolerances.numeric_rel * abs(float(expected))
    return expected == observed


def first_mismatch(expected: Mapping[str, Any], observed: Mapping[str, Any], tolerances: Tolerances) -> tuple[str, Any, Any] | None:
    # A pair with no shared comparable field is not comparable at all; the caller reports it as UNRESOLVED.
    if not (set(expected) & set(observed)):
        return None
    for path in sorted(expected):
        if path not in observed:
            return path, expected[path], None
        if not close(expected[path], observed[path], tolerances):
            return path, expected[path], observed[path]
    return None


def _start(samples: Samples, names: Sequence[str]) -> int | None:
    times = [item.time_ns for name in names for item in samples.get(name, ())]
    return min(times) if times else None


def compare_replay(
    spec: TopicsSpec,
    baseline: Samples,
    observed: Samples,
    *,
    evidence_path: str,
) -> CheckResult:
    """Compare coverage, counts, numeric values, order and (soft) latency.

    ``baseline`` is keyed by ROS 1 topic names, ``observed`` by ROS 2 names.
    """

    tolerances = spec.tolerances
    outputs = spec.topic_mappings("output")
    inputs = spec.topic_mappings("input")
    known = {item.ros2_name for item in spec.topic_mappings()}
    criteria: list[Criterion] = []
    topics: dict[str, dict[str, Any]] = {}
    base_start = _start(baseline, [item.ros1_name for item in inputs])
    observed_start = _start(observed, [item.ros2_name for item in inputs])

    for mapping in outputs:
        base = list(baseline.get(mapping.ros1_name, ()))
        seen = list(observed.get(mapping.ros2_name, ()))
        name = mapping.ros2_name
        covered = bool(seen) or not base
        criteria.append(Criterion(
            f"coverage:{name}", True, covered,
            f"output {name} published ({len(base)} baseline messages)",
            f"{len(seen)} messages" if seen else "no messages", evidence_path,
        ))
        difference = len(seen) - len(base)
        criteria.append(Criterion(
            f"count:{name}", True, abs(difference) <= tolerances.count_abs,
            f"{len(base)} messages (tolerance {tolerances.count_abs})",
            f"{len(seen)} messages (difference {difference:+d})", evidence_path,
        ))
        record: dict[str, Any] = {"baseline_count": len(base), "observed_count": len(seen),
                                  "value_mismatches": [], "ordering_violations": []}
        count = min(len(base), len(seen))
        if count:
            expected = [comparable(item.fields, tolerances, mapping.field_map) for item in base]
            actual = [comparable(item.fields, tolerances) for item in seen]
            no_common = any(expected[i] and actual[i] and not (set(expected[i]) & set(actual[i])) for i in range(count))
            for index in range(count):
                mismatch = first_mismatch(expected[index], actual[index], tolerances)
                if mismatch is None:
                    continue
                elsewhere = any(
                    other != index and first_mismatch(expected[other], actual[index], tolerances) is None
                    and set(expected[other]) & set(actual[index])
                    for other in range(len(expected))
                )
                entry = {"index": index, "field": mismatch[0], "expected": mismatch[1], "observed": mismatch[2]}
                record["ordering_violations" if elsewhere else "value_mismatches"].append(entry)
            mismatches = record["value_mismatches"]
            passed: bool | None
            if mismatches:
                first = mismatches[0]
                passed = False
                text = (
                    f"{len(mismatches)} mismatches; first at index {first['index']} field {first['field']}: "
                    f"expected {first['expected']!r}, observed {first['observed']!r}"
                )
            elif no_common:
                passed, text = None, "no comparable fields; add a field_map entry"
            else:
                passed, text = True, "all fields within tolerance"
            criteria.append(Criterion(
                f"values:{name}", True, passed,
                f"fields within abs {tolerances.numeric_abs} / rel {tolerances.numeric_rel}",
                text, evidence_path,
            ))
            violations = record["ordering_violations"]
            criteria.append(Criterion(
                f"order:{name}", True, not violations, "recorded message order preserved",
                "order preserved" if not violations else
                f"{len(violations)} messages out of order; first at index {violations[0]['index']} "
                f"field {violations[0]['field']}: expected {violations[0]['expected']!r}, "
                f"observed {violations[0]['observed']!r}",
                evidence_path,
            ))
        if base and seen and base_start is not None and observed_start is not None:
            base_delay = (base[0].time_ns - base_start) / 1e6
            seen_delay = (seen[0].time_ns - observed_start) / 1e6
            criteria.append(Criterion(
                f"latency:{name}", False, seen_delay - base_delay <= tolerances.latency_ms,
                f"first output within {tolerances.latency_ms} ms of baseline delay {base_delay:.1f} ms",
                f"first output after {seen_delay:.1f} ms", evidence_path,
            ))
        topics[name] = record

    unexpected = sorted(
        name for name, items in observed.items()
        if items and name not in known and name not in INFRASTRUCTURE_TOPICS
    )
    for name in unexpected:
        criteria.append(Criterion(
            f"unexpected:{name}", True, False, "only mapped output topics",
            f"unexpected output topic {name}", evidence_path,
        ))
    missing = sorted(m.ros2_name for m in outputs if not observed.get(m.ros2_name) and baseline.get(m.ros1_name))
    return make_check(
        "replay",
        spec.robot_id,
        criteria,
        default_evidence=evidence_path,
        evidence=(evidence_path,),
        details={"topics": topics, "missing_outputs": missing, "unexpected_outputs": unexpected},
    )


__all__ = ["close", "comparable", "compare_replay", "first_mismatch", "map_field"]
