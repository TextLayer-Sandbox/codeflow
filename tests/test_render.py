"""Tests for DOT rendering of call graphs and scenario diffs."""

import re
import shutil
import subprocess

import pytest

from codeflows import CodeGraph, NodeInfo, ScenarioDiff, to_dot


def info(name: str, kind: str, parent: str, fingerprint: str | None) -> NodeInfo:
    return NodeInfo(
        name=name, kind=kind, parent=parent, file=None, start_line=None, end_line=None, fingerprint=fingerprint
    )


def make_nodes(fingerprints: dict[str, str]) -> dict[str, NodeInfo]:
    return {
        "app:main": info("app:main", "function", "app", fingerprints["app:main"]),
        "app:Svc.run": info("app:Svc.run", "method", "app:Svc", "m1"),
        "app:f.<locals>.inner": info("app:f.<locals>.inner", "function", "app", "i1"),
        "app:old": info("app:old", "function", "app", "o1"),
        "app:new": info("app:new", "function", "app", "n1"),
        "json:dumps": info("json:dumps", "library", "json", None),
    }


START_EDGES = {
    ("app:main", "app:Svc.run"): 1,
    ("app:Svc.run", "app:f.<locals>.inner"): 2,
    ("app:main", "app:old"): 1,
    ("app:Svc.run", "json:dumps"): 1,
}
END_EDGES = {
    ("app:main", "app:Svc.run"): 1,
    ("app:Svc.run", "app:f.<locals>.inner"): 5,
    ("app:main", "app:new"): 3,
    ("app:Svc.run", "json:dumps"): 1,
}


def make_diff() -> ScenarioDiff:
    start_nodes = make_nodes({"app:main": "m0"})
    del start_nodes["app:new"]
    end_nodes = make_nodes({"app:main": "m1"})
    del end_nodes["app:old"]
    start = CodeGraph("tests/x.py::t", START_EDGES, start_nodes, "passed")
    end = CodeGraph("tests/x.py::t", END_EDGES, end_nodes, "failed")
    return ScenarioDiff.between("tests/x.py::t", start, end)


FULL_DOT = r'''digraph {
  label="tests/x.py::t\nstart: passed, end: failed";
  labelloc=t;
  node [shape=box];
  subgraph cluster_0 {
    label="app";
    style=solid; color="grey40";
    "app:f.<locals>.inner" [label="f.<locals>.inner"];
    "app:main" [label="main", style=filled, fillcolor="orange"];
    "app:new" [label="new", color="green3", penwidth=2];
    "app:old" [label="old", color="red", penwidth=2];
    subgraph cluster_1 {
      label="Svc";
      style=solid; color="grey70";
      "app:Svc.run" [label="Svc.run"];
    }
  }
  subgraph cluster_2 {
    label="json";
    style=dashed; color="grey50";
    "json:dumps" [label="dumps", shape=ellipse, style=filled, fillcolor="grey90", color="grey50"];
  }
  "app:Svc.run" -> "app:f.<locals>.inner" [label="2→5"];
  "app:Svc.run" -> "json:dumps" [color="grey60"];
  "app:main" -> "app:Svc.run" [color="grey60"];
  "app:main" -> "app:new" [label="3", color="green3"];
  "app:main" -> "app:old" [color="red", style=dashed];
}
'''


def test_diff_dot_is_exact() -> None:
    assert to_dot(make_diff()) == FULL_DOT


def node_ids(dot: str) -> set[str]:
    return set(re.findall(r'^\s+"([^"]+)" \[label', dot, flags=re.M))


def edge_ids(dot: str) -> set[tuple[str, str]]:
    return set(re.findall(r'^\s+"([^"]+)" -> "([^"]+)"', dot, flags=re.M))


def test_full_diff_has_all_nodes_and_edges() -> None:
    dot = to_dot(make_diff())
    assert node_ids(dot) == set(make_nodes({"app:main": "x"}))
    assert edge_ids(dot) == set(START_EDGES) | set(END_EDGES)


def test_only_changes_keeps_changed_edges_nodes_and_neighbours() -> None:
    dot = to_dot(make_diff(), only_changes=True)
    # Every edge is changed or touches the changed node app:main, except Svc.run -> dumps.
    assert node_ids(dot) == {"app:main", "app:Svc.run", "app:f.<locals>.inner", "app:old", "app:new"}
    assert edge_ids(dot) == {
        ("app:main", "app:Svc.run"),
        ("app:main", "app:old"),
        ("app:main", "app:new"),
        ("app:Svc.run", "app:f.<locals>.inner"),
    }


def test_only_changes_drops_unrelated_unchanged_nodes() -> None:
    nodes = {
        "m:a": info("m:a", "function", "m", "a"),
        "m:b": info("m:b", "function", "m", "b"),
        "m:c": info("m:c", "function", "m", "c"),
        "m:d": info("m:d", "function", "m", "d"),
    }
    edges = {("m:a", "m:b"): 1, ("m:b", "m:c"): 1, ("m:c", "m:d"): 1}
    start = CodeGraph("s", edges, nodes, "passed")
    changed = dict(nodes, **{"m:a": info("m:a", "function", "m", "a2")})
    end = CodeGraph("s", edges, changed, "passed")
    dot = to_dot(ScenarioDiff.between("s", start, end), only_changes=True)
    assert node_ids(dot) == {"m:a", "m:b"}
    assert edge_ids(dot) == {("m:a", "m:b")}


def test_only_changes_without_changes_has_just_the_label() -> None:
    graph = CodeGraph(
        "s",
        {("app:main", "app:old"): 1},
        {name: i for name, i in make_nodes({"app:main": "m0"}).items() if name in ("app:main", "app:old")},
        "passed",
    )
    dot = to_dot(ScenarioDiff.between("s", graph, graph), only_changes=True)
    assert dot == 'digraph {\n  label="s\\nstart: passed, end: passed\\nno changes";\n  labelloc=t;\n  node [shape=box];\n}\n'


def test_single_graph_is_neutral() -> None:
    graph = CodeGraph(
        "scn",
        {("app:main", "app:Svc.run"): 1, ("app:Svc.run", "json:dumps"): 4},
        {
            "app:main": info("app:main", "function", "app", "a"),
            "app:Svc.run": info("app:Svc.run", "method", "app:Svc", "b"),
            "json:dumps": info("json:dumps", "library", "json", None),
        },
        "passed",
    )
    assert to_dot(graph) == r'''digraph {
  label="scn";
  labelloc=t;
  node [shape=box];
  subgraph cluster_0 {
    label="app";
    style=solid; color="grey40";
    "app:main" [label="main"];
    subgraph cluster_1 {
      label="Svc";
      style=solid; color="grey70";
      "app:Svc.run" [label="Svc.run"];
    }
  }
  subgraph cluster_2 {
    label="json";
    style=dashed; color="grey50";
    "json:dumps" [label="dumps", shape=ellipse, style=filled, fillcolor="grey90", color="grey50"];
  }
  "app:Svc.run" -> "json:dumps" [label="4"];
  "app:main" -> "app:Svc.run";
}
'''


def test_names_are_escaped() -> None:
    graph = CodeGraph(
        'q"\\',
        {('m:a"b', "m:<lambda>"): 1},
        {
            'm:a"b': info('m:a"b', "function", "m", "a"),
            "m:<lambda>": info("m:<lambda>", "function", "m", "b"),
        },
        "passed",
    )
    dot = to_dot(graph)
    assert 'label="q\\"\\\\";' in dot
    assert '"m:a\\"b" -> "m:<lambda>";' in dot


@pytest.mark.skipif(shutil.which("dot") is None, reason="Graphviz is not installed")
def test_dot_accepts_the_output() -> None:
    for only_changes in (False, True):
        result = subprocess.run(
            ["dot", "-Tsvg"], input=to_dot(make_diff(), only_changes), capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr
