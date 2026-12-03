"""Render call graphs and scenario diffs as Graphviz DOT text."""

from collections import defaultdict

from codeflows.graph import CodeGraph, Edge, NodeInfo, ScenarioDiff

_ADDED_COLOUR = "green3"
_DELETED_COLOUR = "red"
_UNCHANGED_COLOUR = "grey60"
_CHANGED_NODE_FILL = "orange"
_LIBRARY_FILL = "grey90"
_LIBRARY_COLOUR = "grey50"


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
