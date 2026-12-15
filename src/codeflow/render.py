"""Render call graphs and scenario diffs as Graphviz DOT text or as self-contained HTML pages."""

import json
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from codeflow.graph import CodeGraph, Edge, NodeInfo, ScenarioDiff

_ADDED_COLOUR = "green3"
_DELETED_COLOUR = "red"
_UNCHANGED_COLOUR = "grey60"
_CHANGED_NODE_FILL = "orange"
_LIBRARY_FILL = "grey90"
_LIBRARY_COLOUR = "grey50"

_STATIC_DIR = Path(__file__).parent / "static"
NodeStatus = Literal["unchanged", "added", "dropped", "edited"]
EdgeStatus = Literal["unchanged", "added", "removed", "count_changed"]


def to_dot(subject: CodeGraph | ScenarioDiff, only_changes: bool = False) -> str:
    """Graphviz DOT text for a call graph or a scenario diff.

    Repo nodes are boxes grouped into a cluster per module, with methods in a
    class cluster nested in their module's cluster; library nodes are grey
    ellipses grouped into dashed clusters per library module. For a diff, added
    edges are green, deleted edges red and dashed, unchanged edges grey and
    edges whose count changed carry a "start→end" label; changed nodes are
    filled orange, and nodes touched only by deleted (added) edges have a red
    (green) outline. With `only_changes`, a diff is cut down to its changed
    edges and nodes, their direct neighbours and the edges among those nodes.
    The output is sorted and therefore deterministic.
    """
    if isinstance(subject, CodeGraph):
        return _render(
            label=subject.scenario,
            node_info=subject.node_info,
            edges=[(edge, _count_label(count), "") for edge, count in subject.edges.items()],
            node_attributes={},
        )
    return _render_diff(subject, only_changes)


def _render_diff(diff: ScenarioDiff, only_changes: bool) -> str:
    start_outcome = diff.start.outcome if diff.start is not None else "missing"
    end_outcome = diff.end.outcome if diff.end is not None else "missing"
    label = f"{diff.scenario}\nstart: {start_outcome}, end: {end_outcome}"
    delta = diff.delta
    if only_changes and delta.is_empty:
        return _render(f"{label}\nno changes", {}, [], {})

    node_info: dict[str, NodeInfo] = {}
    for graph in (diff.start, diff.end):
        if graph is not None:
            node_info.update(graph.node_info)

    edges: dict[Edge, tuple[str, str]] = {}
    unchanged: dict[Edge, int] = {}
    if diff.end is not None:
        unchanged = {edge: count for edge, count in diff.end.edges.items() if edge not in delta.count_changes}
    for edge, count in unchanged.items():
        if edge not in delta.added_edges:
            edges[edge] = (_count_label(count), f'color="{_UNCHANGED_COLOUR}"')
    for edge, count in delta.added_edges.items():
        edges[edge] = (_count_label(count), f'color="{_ADDED_COLOUR}"')
    for edge, count in delta.deleted_edges.items():
        edges[edge] = (_count_label(count), f'color="{_DELETED_COLOUR}", style=dashed')
    for edge, (start_count, end_count) in delta.count_changes.items():
        edges[edge] = (f"{start_count}→{end_count}", "")

    touched_by_added = {name for edge in delta.added_edges for name in edge}
    touched_by_deleted = {name for edge in delta.deleted_edges for name in edge}
    touched_by_other = {name for edge in edges if edge not in delta.added_edges and edge not in delta.deleted_edges for name in edge}
    node_attributes: dict[str, dict[str, str]] = defaultdict(dict)
    for name in touched_by_deleted - touched_by_added - touched_by_other:
        node_attributes[name] |= {"color": f'"{_DELETED_COLOUR}"', "penwidth": "2"}
    for name in touched_by_added - touched_by_deleted - touched_by_other:
        node_attributes[name] |= {"color": f'"{_ADDED_COLOUR}"', "penwidth": "2"}
    for name in delta.changed_nodes:
        node_attributes[name] |= {"style": "filled", "fillcolor": f'"{_CHANGED_NODE_FILL}"'}

    if only_changes:
        kept = set(delta.changed_nodes)
        for edge in [*delta.added_edges, *delta.deleted_edges, *delta.count_changes]:
            kept.update(edge)
        neighbours = {name for edge in edges for name in edge if edge[0] in delta.changed_nodes or edge[1] in delta.changed_nodes}
        kept |= neighbours
        edges = {edge: value for edge, value in edges.items() if edge[0] in kept and edge[1] in kept}
        node_info = {name: info for name, info in node_info.items() if name in kept}

    return _render(
        label=label,
        node_info=node_info,
        edges=[(edge, edge_label, attributes) for edge, (edge_label, attributes) in edges.items()],
        node_attributes=node_attributes,
    )


def _count_label(count: int) -> str:
    return str(count) if count > 1 else ""


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _quote(text: str) -> str:
    return f'"{_escape(text)}"'


def _short_label(info: NodeInfo) -> str:
    """The qualname part of a node name; methods are shortened to `Class.method`."""
    qualname = info.name.split(":", 1)[-1]
    if info.kind == "method" and ":" in info.parent:
        class_qualname = info.parent.split(":", 1)[1]
        if qualname.startswith(f"{class_qualname}."):
            class_name = class_qualname.rsplit(".", 1)[-1]
            return class_name + qualname[len(class_qualname) :]
    return qualname


def _render(
    label: str,
    node_info: dict[str, NodeInfo],
    edges: list[tuple[Edge, str, str]],
    node_attributes: dict[str, dict[str, str]],
) -> str:
    modules: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    libraries: dict[str, list[str]] = defaultdict(list)
    for name, info in node_info.items():
        if info.kind == "library":
            libraries[info.parent].append(name)
        elif info.kind == "method" and ":" in info.parent:
            modules[info.parent.split(":", 1)[0]][info.parent].append(name)
        else:
            modules[info.parent][""].append(name)

    lines = ["digraph {", f"  label={_quote(label)};", "  labelloc=t;", "  node [shape=box];"]
    cluster_count = 0

    def node_line(name: str, indent: str) -> str:
        info = node_info[name]
        attributes = {"label": _quote(_short_label(info))}
        if info.kind == "library":
            attributes |= {
                "shape": "ellipse",
                "style": "filled",
                "fillcolor": f'"{_LIBRARY_FILL}"',
                "color": f'"{_LIBRARY_COLOUR}"',
            }
        attributes |= node_attributes.get(name, {})
        return f"{indent}{_quote(name)} [{', '.join(f'{key}={value}' for key, value in attributes.items())}];"

    def open_cluster(cluster_label: str, indent: str, style: str) -> None:
        nonlocal cluster_count
        lines.append(f"{indent}subgraph cluster_{cluster_count} {{")
        cluster_count += 1
        lines.append(f"{indent}  label={_quote(cluster_label)};")
        lines.append(f"{indent}  {style}")

    for module in sorted(modules):
        open_cluster(module, "  ", 'style=solid; color="grey40";')
        groups = modules[module]
        for name in sorted(groups.get("", [])):
            lines.append(node_line(name, "    "))
        for group in sorted(key for key in groups if key):
            open_cluster(group.split(":", 1)[1], "    ", 'style=solid; color="grey70";')
            for name in sorted(groups[group]):
                lines.append(node_line(name, "      "))
            lines.append("    }")
        lines.append("  }")
    for module in sorted(libraries):
        open_cluster(module, "  ", f'style=dashed; color="{_LIBRARY_COLOUR}";')
        for name in sorted(libraries[module]):
            lines.append(node_line(name, "    "))
        lines.append("  }")

    for (caller, callee), edge_label, attributes in sorted(edges, key=lambda item: item[0]):
        parts = ([f"label={_quote(edge_label)}"] if edge_label else []) + ([attributes] if attributes else [])
        suffix = f" [{', '.join(parts)}]" if parts else ""
        lines.append(f"  {_quote(caller)} -> {_quote(callee)}{suffix};")
    lines.append("}")
    return "\n".join(lines) + "\n"


def to_html(
    subject: CodeGraph | ScenarioDiff,
    start_revision: str | None = None,
    end_revision: str | None = None,
    notes: Mapping[str, str] | None = None,
) -> str:
    """A self-contained HTML page showing a call graph or a scenario diff.

    The page inlines its JavaScript libraries and the graph data (see
    `graph_view_data`), so it needs no network access. `start_revision` and
    `end_revision` only label the page's header; for a plain call graph only
    `end_revision` is used. `notes` maps node ids to text shown, verbatim, in the
    details panel of the matching nodes.
    """
    data = graph_view_data(subject, start_revision, end_revision, notes)
    template = (_STATIC_DIR / "viewer.html").read_text(encoding="utf-8")
    # Replacing the data last keeps placeholder-like text inside it from being substituted.
    replacements = {
        "__TITLE__": _escape_html(data["scenario"]),
        "__CYTOSCAPE__": _read_script("cytoscape.min.js"),
        "__DAGRE__": _read_script("dagre.min.js"),
        "__CYTOSCAPE_DAGRE__": _read_script("cytoscape-dagre.js"),
        "__VIEWER__": _read_script("viewer.js"),
        "__DATA__": json.dumps(data, sort_keys=True).replace("</", "<\\/"),
    }
    for placeholder, text in replacements.items():
        template = template.replace(placeholder, text)
    return template


def graph_view_data(
    subject: CodeGraph | ScenarioDiff,
    start_revision: str | None = None,
    end_revision: str | None = None,
    notes: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The JSON-serialisable data behind an HTML page.

    Every node carries its `status` (unchanged, added when only the end graph
    has it, dropped when only the start graph has it, edited when its code
    fingerprint differs), a `library` flag and `visible_in_changes_only`: true
    for changed nodes, for nodes on an added, removed or count-changed edge and
    for nodes directly connected by any edge to an added, dropped or edited
    node. Every edge carries its `status` and a `label` (the call count, or
    "start→end" when the count changed). For a plain call graph all nodes and
    edges are unchanged and `is_diff` is false. A node whose id is a key of
    `notes` also carries that `note`.
    """
    data = _graph_view_data(subject, start_revision, end_revision)
    if notes:
        for node in data["nodes"]:
            if node["id"] in notes:
                node["note"] = notes[node["id"]]
    return data


def _graph_view_data(
    subject: CodeGraph | ScenarioDiff,
    start_revision: str | None,
    end_revision: str | None,
) -> dict[str, Any]:
    if isinstance(subject, CodeGraph):
        edge_statuses = {edge: ("unchanged", _count_label(count)) for edge, count in subject.edges.items()}
        node_info = dict(subject.node_info)
        node_statuses: dict[str, NodeStatus] = {name: "unchanged" for name in node_info}
        revisions = end_revision or "working tree"
        return {
            "scenario": subject.scenario,
            "revisions": f"{revisions} ({subject.outcome})",
            "is_diff": False,
            "has_changes": False,
            **_assemble(node_info, node_statuses, edge_statuses, visible_in_changes_only=set(node_info)),
        }

    delta = subject.delta
    start_names = set(subject.start.node_info) if subject.start is not None else set()
    end_names = set(subject.end.node_info) if subject.end is not None else set()
    node_info = {}
    for graph in (subject.start, subject.end):
        if graph is not None:
            node_info.update(graph.node_info)
    node_statuses = {}
    for name in node_info:
        if name in delta.changed_nodes:
            node_statuses[name] = "edited"
        elif name not in start_names:
            node_statuses[name] = "added"
        elif name not in end_names:
            node_statuses[name] = "dropped"
        else:
            node_statuses[name] = "unchanged"

    edge_statuses = {}
    if subject.end is not None:
        for edge, count in subject.end.edges.items():
            edge_statuses[edge] = ("unchanged", _count_label(count))
    for edge, count in delta.added_edges.items():
        edge_statuses[edge] = ("added", _count_label(count))
    for edge, count in delta.deleted_edges.items():
        edge_statuses[edge] = ("removed", _count_label(count))
    for edge, (start_count, end_count) in delta.count_changes.items():
        edge_statuses[edge] = ("count_changed", f"{start_count}→{end_count}")

    changed_edges = {edge for edge, (status, _) in edge_statuses.items() if status != "unchanged"}
    changed_names = {name for name, status in node_statuses.items() if status != "unchanged"}
    visible = set(changed_names)
    for edge in edge_statuses:
        if edge in changed_edges or edge[0] in changed_names or edge[1] in changed_names:
            visible.update(edge)

    start_outcome = subject.start.outcome if subject.start is not None else "missing"
    end_outcome = subject.end.outcome if subject.end is not None else "missing"
    start_label = f"{start_revision or 'start'} ({start_outcome})"
    end_label = f"{end_revision or 'working tree'} ({end_outcome})"
    return {
        "scenario": subject.scenario,
        "revisions": f"{start_label} \u2192 {end_label}",
        "is_diff": True,
        "has_changes": not delta.is_empty,
        **_assemble(node_info, node_statuses, edge_statuses, visible),
    }


def _assemble(
    node_info: dict[str, NodeInfo],
    node_statuses: dict[str, NodeStatus],
    edge_statuses: dict[Edge, tuple[str, str]],
    visible_in_changes_only: set[str],
) -> dict[str, Any]:
    nodes = [
        {
            "id": name,
            "label": _short_label(node_info[name]),
            "library": node_info[name].kind == "library",
            "status": node_statuses[name],
            "visible_in_changes_only": name in visible_in_changes_only,
        }
        for name in sorted(node_info)
    ]
    edges = [
        {"source": caller, "target": callee, "status": status, "label": label}
        for (caller, callee), (status, label) in sorted(edge_statuses.items())
    ]
    return {"nodes": nodes, "edges": edges}


def _read_script(file_name: str) -> str:
    return (_STATIC_DIR / file_name).read_text(encoding="utf-8").replace("</script", "<\\/script")


def _escape_html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
