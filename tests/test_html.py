"""Tests for the self-contained HTML page: node statuses, changes-only visibility and offline output."""

import json
import re

from codeflows import CodeGraph, NodeInfo, ScenarioDiff, to_html
from codeflows.render import graph_view_data


def info(name: str, kind: str, fingerprint: str | None) -> NodeInfo:
    parent = name.split(":", 1)[0]
    return NodeInfo(
        name=name, kind=kind, parent=parent, file=None, start_line=None, end_line=None, fingerprint=fingerprint
    )


def nodes(fingerprints: dict[str, str | None], skip: set[str]) -> dict[str, NodeInfo]:
    return {
        name: info(name, "library" if name.startswith("lib:") else "function", fingerprint)
        for name, fingerprint in fingerprints.items()
        if name not in skip
    }


FINGERPRINTS_START = {
    "app:main": "m",
    "app:far_a": "a",
    "app:far_b": "b",
    "app:near_edited": "n",
    "app:edited": "e0",
    "app:dropped": "d",
    "app:new": "x",
    "app:pair_a": "pa",
    "app:pair_b": "pb",
    "lib:near_change": None,
    "lib:far": None,
}
FINGERPRINTS_END = {**FINGERPRINTS_START, "app:edited": "e1"}

START_EDGES = {
    ("app:main", "app:far_a"): 1,
    ("app:far_a", "app:far_b"): 1,
    ("app:far_b", "lib:far"): 1,
    ("app:main", "app:edited"): 1,
    ("app:near_edited", "app:edited"): 1,
    ("app:main", "app:dropped"): 1,
    ("app:edited", "lib:near_change"): 1,
    ("app:far_a", "app:pair_a"): 1,
    ("app:far_a", "app:pair_b"): 1,
}
END_EDGES = {
    ("app:main", "app:far_a"): 1,
    ("app:far_a", "app:far_b"): 1,
    ("app:far_b", "lib:far"): 1,
    ("app:main", "app:edited"): 1,
    ("app:near_edited", "app:edited"): 1,
    ("app:main", "app:new"): 1,
    ("app:edited", "lib:near_change"): 1,
    ("app:far_a", "app:pair_a"): 1,
    ("app:far_a", "app:pair_b"): 1,
    ("app:pair_a", "app:pair_b"): 3,
}


def make_diff() -> ScenarioDiff:
    start = CodeGraph("s", START_EDGES, nodes(FINGERPRINTS_START, {"app:new"}), "passed")
    end = CodeGraph("s", END_EDGES, nodes(FINGERPRINTS_END, {"app:dropped"}), "passed")
    return ScenarioDiff.between("s", start, end)


def node_table(data: dict) -> dict[str, tuple[str, bool, bool]]:
    return {node["id"]: (node["status"], node["visible_in_changes_only"], node["library"]) for node in data["nodes"]}


def test_node_status_changes_only_visibility_and_library_flag() -> None:
    data = graph_view_data(make_diff(), "HEAD~1", "HEAD")
    assert node_table(data) == {
        "app:main": ("unchanged", True, False),
        "app:far_a": ("unchanged", False, False),
        "app:far_b": ("unchanged", False, False),
        "lib:far": ("unchanged", False, True),
        "app:near_edited": ("unchanged", True, False),
        "app:edited": ("edited", True, False),
        "app:dropped": ("dropped", True, False),
        "app:new": ("added", True, False),
        "app:pair_a": ("unchanged", True, False),
        "app:pair_b": ("unchanged", True, False),
        "lib:near_change": ("unchanged", True, True),
    }
    assert data["is_diff"] and data["has_changes"]


def test_count_change_makes_its_unchanged_endpoints_visible() -> None:
    shared = {"app:a": info("app:a", "function", "pa"), "app:b": info("app:b", "function", "pb")}
    start = CodeGraph("s", {("app:a", "app:b"): 2}, dict(shared), "passed")
    end = CodeGraph("s", {("app:a", "app:b"): 1}, dict(shared), "passed")
    data = graph_view_data(ScenarioDiff.between("s", start, end))
    assert node_table(data) == {"app:a": ("unchanged", True, False), "app:b": ("unchanged", True, False)}
    assert data["edges"] == [{"source": "app:a", "target": "app:b", "status": "count_changed", "label": "2→1"}]


def test_edge_statuses_and_labels() -> None:
    edges = {(edge["source"], edge["target"]): (edge["status"], edge["label"]) for edge in graph_view_data(make_diff())["edges"]}
    assert edges[("app:main", "app:dropped")] == ("removed", "")
    assert edges[("app:main", "app:new")] == ("added", "")
    assert edges[("app:pair_a", "app:pair_b")] == ("added", "3")
    assert edges[("app:main", "app:far_a")] == ("unchanged", "")


def test_diff_without_changes_reports_none() -> None:
    graph = CodeGraph("s", END_EDGES, nodes(FINGERPRINTS_END, {"app:dropped"}), "passed")
    data = graph_view_data(ScenarioDiff.between("s", graph, graph))
    assert not data["has_changes"]
    assert all(status == "unchanged" for status, _, _ in node_table(data).values())


def test_plain_graph_has_no_diff_statuses() -> None:
    graph = CodeGraph("s", END_EDGES, nodes(FINGERPRINTS_END, {"app:dropped"}), "passed")
    data = graph_view_data(graph, end_revision="HEAD")
    assert not data["is_diff"]
    assert {status for status, _, _ in node_table(data).values()} == {"unchanged"}
    assert data["revisions"] == "HEAD (passed)"


def test_html_is_offline_and_embeds_the_data() -> None:
    page = to_html(make_diff(), "HEAD~1", "HEAD")
    assert not re.search(r'(src|href)\s*=\s*["\']?(https?:)?//', page)
    assert not re.search(r'@import|url\(\s*["\']?https?:', page)
    match = re.search(r'<script id="graph-data" type="application/json">(.*?)</script>', page, re.S)
    assert match is not None
    assert json.loads(match.group(1)) == graph_view_data(make_diff(), "HEAD~1", "HEAD")
    assert "__DATA__" not in page and "__CYTOSCAPE__" not in page
    assert "cytoscape" in page and "dagre" in page
    assert "Changes only" in page and "Hide library code" in page
