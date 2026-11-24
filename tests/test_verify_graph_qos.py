"""Task 3.1: pure graph diff and QoS compatibility checks."""

from __future__ import annotations

import itertools

from hypothesis import given, settings, strategies as st

from doctor_ros.domain.baseline import EndpointInfo, RosGraph, TopicMapping, TopicsSpec
from doctor_ros.verification.graph_diff import diff_graph
from doctor_ros.verification.qos import check_qos, durability_compatible, reliability_compatible

EVIDENCE = "migration/verification/r1/graph.json"
NODES = ("/a", "/b", "/c")
TOPICS = ("/t1", "/t2", "/t3")


def _spec(topics=TOPICS, node_map=None, renames=None, qos=None, direction="output") -> TopicsSpec:
    renames = renames or {}
    return TopicsSpec(
        "r1",
        node_map=node_map or {},
        topics=tuple(
            TopicMapping(t, renames.get(t, t), "std_msgs/String", "std_msgs/msg/String", direction,
                         expected_qos=(qos or {}))
            for t in topics
        ),
    )


@st.composite
def graphs(draw):
    nodes = draw(st.sets(st.sampled_from(NODES), min_size=1))
    topics = draw(st.sets(st.sampled_from(TOPICS), min_size=1))
    publishers, subscribers = {}, {}
    for topic in topics:
        pubs = draw(st.sets(st.sampled_from(sorted(nodes))))
        subs = draw(st.sets(st.sampled_from(sorted(nodes))))
        if pubs:
            publishers[topic] = tuple(EndpointInfo(n) for n in sorted(pubs))
        if subs:
            subscribers[topic] = tuple(EndpointInfo(n) for n in sorted(subs))
    return RosGraph(frozenset(nodes), {t: "std_msgs/String" for t in topics}, publishers, subscribers)


def _without_node(graph: RosGraph, node: str) -> RosGraph:
    return RosGraph(
        graph.nodes - {node}, graph.topics,
        {t: tuple(e for e in v if e.node != node) for t, v in graph.publishers.items()},
        {t: tuple(e for e in v if e.node != node) for t, v in graph.subscribers.items()},
    )


# Feature: verify, Property 4: graph diff
@settings(max_examples=200)
@given(graphs(), st.data())
def test_property_graph_diff_reports_exactly_the_removed_item(graph, data):
    spec = _spec(tuple(sorted(graph.topics)))
    same = diff_graph(graph, graph, spec, evidence_path=EVIDENCE)
    assert same.verdict == "PASS"
    assert not same.details["missing_nodes"] and not same.details["missing_topics"]
    assert not same.details["missing_connections"]

    kind = data.draw(st.sampled_from(("node", "topic", "connection")))
    if kind == "node":
        node = data.draw(st.sampled_from(sorted(graph.nodes)))
        result = diff_graph(graph, _without_node(graph, node), spec, evidence_path=EVIDENCE)
        assert [item["ros1"] for item in result.details["missing_nodes"]] == [node]
        assert not result.details["missing_topics"]
        assert result.verdict == "FAIL"
    elif kind == "topic":
        topic = data.draw(st.sampled_from(sorted(graph.topics)))
        observed = RosGraph(graph.nodes, {k: v for k, v in graph.topics.items() if k != topic},
                            graph.publishers, graph.subscribers)
        result = diff_graph(graph, observed, spec, evidence_path=EVIDENCE)
        assert [item["ros1"] for item in result.details["missing_topics"]] == [topic]
        assert not result.details["missing_nodes"]
        assert result.verdict == "FAIL"
    else:
        connections = [
            (t, p.node, s.node)
            for t in sorted(graph.publishers)
            for p in graph.publishers[t] for s in graph.subscribers.get(t, ())
        ]
        if not connections:
            return
        topic, publisher, _ = data.draw(st.sampled_from(connections))
        observed = RosGraph(
            graph.nodes, graph.topics,
            {**graph.publishers, topic: tuple(e for e in graph.publishers[topic] if e.node != publisher)},
            graph.subscribers,
        )
        result = diff_graph(graph, observed, spec, evidence_path=EVIDENCE)
        missing = result.details["missing_connections"]
        assert missing and all(item["source"] == publisher and item["topic"] == topic for item in missing)
        assert not result.details["missing_nodes"] and not result.details["missing_topics"]
        assert result.verdict == "FAIL"


@settings(max_examples=100)
@given(graphs())
def test_property_mapped_renames_are_not_reported(graph):
    renames = {t: t + "_ros2" for t in graph.topics}
    node_map = {n: n + "_ros2" for n in graph.nodes}
    observed = RosGraph(
        frozenset(node_map.values()),
        {renames[t]: v for t, v in graph.topics.items()},
        {renames[t]: tuple(EndpointInfo(node_map[e.node]) for e in v) for t, v in graph.publishers.items()},
        {renames[t]: tuple(EndpointInfo(node_map[e.node]) for e in v) for t, v in graph.subscribers.items()},
    )
    spec = _spec(tuple(sorted(graph.topics)), node_map=node_map, renames=renames)
    result = diff_graph(graph, observed, spec, evidence_path=EVIDENCE)
    assert result.verdict == "PASS"
    assert result.details["found"]["topics"]


def test_graph_diff_reports_identity_evidence_and_coverage():
    baseline = RosGraph(frozenset({"/a", "/b", "/rosout"}), {"/t1": "x"},
                        {"/t1": (EndpointInfo("/a"),)}, {"/t1": (EndpointInfo("/b"),)})
    observed = RosGraph(frozenset({"/a", "/_ros2cli_123"}), {"/t1": "x"}, {"/t1": (EndpointInfo("/a"),)}, {})
    result = diff_graph(baseline, observed, _spec(("/t1",)), evidence_path=EVIDENCE)
    assert result.details["missing_nodes"] == [{"ros1": "/b", "ros2": "/b"}]
    assert result.details["missing_connections"][0]["destination"] == "/b"
    assert result.details["found"]["nodes"] == [{"ros1": "/a", "ros2": "/a"}]
    assert all(f.evidence_path == EVIDENCE for f in result.failures)
    assert {f.criterion.split(":")[0] for f in result.failures} == {"node", "connection"}


def test_empty_graph_is_unresolved_not_pass():
    result = diff_graph(RosGraph(), RosGraph(), TopicsSpec("r1"), evidence_path=EVIDENCE)
    assert result.verdict == "UNRESOLVED"


RELIABILITY = ("RELIABLE", "BEST_EFFORT")
DURABILITY = ("VOLATILE", "TRANSIENT_LOCAL")


def _pair_graph(pub: dict, sub: dict, topic="/t1") -> RosGraph:
    return RosGraph(frozenset({"/p", "/s"}), {topic: "x"},
                    {topic: (EndpointInfo("/p", pub),)}, {topic: (EndpointInfo("/s", sub),)})


# Feature: verify, Property 5: QoS rules
def test_property_full_reliability_durability_table():
    for pr, sr, pd, sd in itertools.product(RELIABILITY, RELIABILITY, DURABILITY, DURABILITY):
        pub = {"reliability": pr, "durability": pd, "history": "KEEP_LAST", "depth": "10"}
        sub = {"reliability": sr, "durability": sd, "history": "KEEP_LAST", "depth": "1"}
        result = check_qos(_pair_graph(pub, sub), _spec(("/t1",)), evidence_path=EVIDENCE)
        incompatible = (pr == "BEST_EFFORT" and sr == "RELIABLE") or (pd == "VOLATILE" and sd == "TRANSIENT_LOCAL")
        assert result.verdict == ("FAIL" if incompatible else "PASS"), (pr, sr, pd, sd)
        assert result.details["pairs"][0]["compatible"] is (not incompatible)
        if incompatible:
            failure = result.failures[0]
            assert "/p->/s@/t1" in failure.criterion
            assert "publisher" in failure.observed and "subscriber" in failure.observed
            assert failure.expected


@settings(max_examples=100)
@given(st.sampled_from(RELIABILITY), st.sampled_from(RELIABILITY), st.sampled_from(DURABILITY), st.sampled_from(DURABILITY))
def test_property_rule_functions(pr, sr, pd, sd):
    assert reliability_compatible(pr, sr) is not (pr == "BEST_EFFORT" and sr == "RELIABLE")
    assert durability_compatible(pd, sd) is not (pd == "VOLATILE" and sd == "TRANSIENT_LOCAL")
    assert reliability_compatible("ReliabilityPolicy.BEST_EFFORT", "reliable") is False
    assert reliability_compatible(None, sr) is None


def test_history_is_checked_against_the_recorded_queue_size():
    expected = {"history": "KEEP_LAST", "depth": "10", "durability": "TRANSIENT_LOCAL", "reliability": "RELIABLE"}
    good = {"reliability": "RELIABLE", "durability": "TRANSIENT_LOCAL", "history": "KEEP_LAST", "depth": "10"}
    sub = {"reliability": "RELIABLE", "durability": "VOLATILE", "history": "KEEP_LAST", "depth": "5"}
    assert check_qos(_pair_graph(good, sub), _spec(("/t1",), qos=expected), evidence_path=EVIDENCE).verdict == "PASS"

    wrong_depth = {**good, "depth": "1"}
    result = check_qos(_pair_graph(wrong_depth, sub), _spec(("/t1",), qos=expected), evidence_path=EVIDENCE)
    assert result.verdict == "FAIL"
    assert any(f.criterion.startswith("history:publisher") and "depth 10" in f.expected for f in result.failures)
    pair_history = next(c for c in result.criteria if c.name == "history:/p->/s@/t1")
    assert "KEEP_LAST(1)" in pair_history.observed and "KEEP_LAST(5)" in pair_history.observed

    not_latched = {**good, "durability": "VOLATILE"}
    result = check_qos(_pair_graph(not_latched, sub), _spec(("/t1",), qos=expected), evidence_path=EVIDENCE)
    assert result.verdict == "FAIL"
    assert any(f.criterion.startswith("durability:publisher") for f in result.failures)


def test_unknown_qos_and_empty_graph_are_never_pass():
    unknown = RosGraph(frozenset({"/p", "/s"}), {"/t1": "x"},
                       {"/t1": (EndpointInfo("/p", None),)}, {"/t1": (EndpointInfo("/s", None),)})
    assert check_qos(unknown, _spec(("/t1",)), evidence_path=EVIDENCE).verdict == "UNRESOLVED"
    assert check_qos(RosGraph(), _spec(("/t1",)), evidence_path=EVIDENCE).verdict == "UNRESOLVED"
    # A wrong expectation is still FAIL even when another value is unknown.
    partial = RosGraph(frozenset({"/p"}), {"/t1": "x"}, {"/t1": (EndpointInfo("/p", {"reliability": "BEST_EFFORT"}),)}, {})
    spec = _spec(("/t1",), qos={"reliability": "RELIABLE", "history": "KEEP_LAST", "depth": "1"})
    assert check_qos(partial, spec, evidence_path=EVIDENCE).verdict == "FAIL"
