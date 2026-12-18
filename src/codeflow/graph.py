"""Per-scenario call graph data model and node-detail computation from source files."""

from __future__ import annotations

import ast
import hashlib
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

NodeKind = Literal["function", "method", "library", "generated"]
Edge = tuple[str, str]


@dataclass
class NodeInfo:
    """Details of one graph node.

    `parent` is the module name for functions, library nodes and generated
    nodes, and `module:ClassQualname` for methods. A "generated" node is a
    function Python built from text at runtime that is attached to no class.
    `file` is relative to the repo root and is None for library and generated
    nodes. Line numbers are None for library and generated nodes and when a
    definition could not be located. A nested function whose free variables
    hold exactly one function is named `module:qualname[target module:target
    qualname]`; its details are those of the definition without the bracketed
    suffix, and a library node with such a name has `parent` set to its module.
    `fingerprint` is the sha256 of the
    definition's `ast.dump` for functions and methods defined in source, the
    sha256 of the code object (bytecode, constants, names, variable names) for
    generated nodes and for methods generated at runtime (those cover the
    lines of their class definition), and None for library nodes.
    """

    name: str
    kind: NodeKind
    parent: str
    file: str | None
    start_line: int | None
    end_line: int | None
    fingerprint: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "parent": self.parent,
            "file": self.file,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "fingerprint": self.fingerprint,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "NodeInfo":
        return cls(
            name=data["name"],
            kind=data["kind"],
            parent=data["parent"],
            file=data["file"],
            start_line=data["start_line"],
            end_line=data["end_line"],
            fingerprint=data["fingerprint"],
        )


@dataclass
class CodeGraph:
    """Calls observed while running one scenario at one revision.

    `edges` maps (caller, callee) node names to the number of observed calls;
    `node_info` has an entry for exactly every name that appears in `edges`.
    `outcome` is "passed", "failed", "error" or "skipped".
    """

    scenario: str
    edges: dict[Edge, int]
    node_info: dict[str, NodeInfo]
    outcome: str
    recording_error: str | None = None

    def delta_with(self, other: "CodeGraph") -> GraphDelta:
        """The delta from this graph (start) to `other` (end)."""
        shared_edges = self.edges.keys() & other.edges.keys()
        changed_nodes = set()
        for name in self.node_info.keys() & other.node_info.keys():
            start_fingerprint = self.node_info[name].fingerprint
            end_fingerprint = other.node_info[name].fingerprint
            if start_fingerprint is not None and end_fingerprint is not None and start_fingerprint != end_fingerprint:
                changed_nodes.add(name)
        return GraphDelta(
            added_edges={edge: count for edge, count in other.edges.items() if edge not in self.edges},
            deleted_edges={edge: count for edge, count in self.edges.items() if edge not in other.edges},
            count_changes={
                edge: (self.edges[edge], other.edges[edge])
                for edge in shared_edges
                if self.edges[edge] != other.edges[edge]
            },
            changed_nodes=changed_nodes,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario": self.scenario,
            "edges": [[caller, callee, count] for (caller, callee), count in sorted(self.edges.items())],
            "node_info": {name: info.to_dict() for name, info in sorted(self.node_info.items())},
            "outcome": self.outcome,
            "recording_error": self.recording_error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CodeGraph":
        return cls(
            scenario=data["scenario"],
            edges={(caller, callee): count for caller, callee, count in data["edges"]},
            node_info={name: NodeInfo.from_dict(info) for name, info in data["node_info"].items()},
            outcome=data["outcome"],
            recording_error=data["recording_error"],
        )


@dataclass
class GraphDelta:
    """What changed between a start graph and an end graph of one scenario.

    `added_edges` and `deleted_edges` carry the call count on the side where
    the edge exists; `count_changes` maps an edge present in both to its
    (start, end) counts when they differ. `changed_nodes` are the names known
    to both graphs whose fingerprints are both set and differ.
    """

    added_edges: dict[Edge, int]
    deleted_edges: dict[Edge, int]
    count_changes: dict[Edge, tuple[int, int]]
    changed_nodes: set[str]

    @property
    def is_empty(self) -> bool:
        return not (self.added_edges or self.deleted_edges or self.count_changes or self.changed_nodes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "added_edges": [[caller, callee, count] for (caller, callee), count in sorted(self.added_edges.items())],
            "deleted_edges": [
                [caller, callee, count] for (caller, callee), count in sorted(self.deleted_edges.items())
            ],
            "count_changes": [
                [caller, callee, start, end] for (caller, callee), (start, end) in sorted(self.count_changes.items())
            ],
            "changed_nodes": sorted(self.changed_nodes),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "GraphDelta":
        return cls(
            added_edges={(caller, callee): count for caller, callee, count in data["added_edges"]},
            deleted_edges={(caller, callee): count for caller, callee, count in data["deleted_edges"]},
            count_changes={(caller, callee): (start, end) for caller, callee, start, end in data["count_changes"]},
            changed_nodes=set(data["changed_nodes"]),
        )


@dataclass
class ScenarioDiff:
    """One scenario's graphs at the start and end of a comparison, and the delta between them.

    A graph is None when the scenario does not exist on that side; a missing
    side counts as a graph with no edges and no nodes in `delta`.
    """

    scenario: str
    start: "CodeGraph | None"
    end: "CodeGraph | None"
    delta: GraphDelta

    @classmethod
    def between(cls, scenario: str, start: "CodeGraph | None", end: "CodeGraph | None") -> "ScenarioDiff":
        empty = CodeGraph(scenario=scenario, edges={}, node_info={}, outcome="missing")
        delta = (start or empty).delta_with(end or empty)
        return cls(scenario=scenario, start=start, end=end, delta=delta)

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario": self.scenario,
            "start": self.start.to_dict() if self.start is not None else None,
            "end": self.end.to_dict() if self.end is not None else None,
            "delta": self.delta.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ScenarioDiff":
        return cls(
            scenario=data["scenario"],
            start=CodeGraph.from_dict(data["start"]) if data["start"] is not None else None,
            end=CodeGraph.from_dict(data["end"]) if data["end"] is not None else None,
            delta=GraphDelta.from_dict(data["delta"]),
        )


@dataclass
class _Definition:
    """A function or lambda found in a parsed source file."""

    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda
    enclosing_class: str | None

    @property
    def start_line(self) -> int:
        decorators = getattr(self.node, "decorator_list", [])
        return min([self.node.lineno, *(decorator.lineno for decorator in decorators)])


class _DefinitionIndex:
    """Functions and lambdas of one source file, keyed by runtime `__qualname__`."""

    def __init__(self, source: str) -> None:
        self._definitions: dict[str, list[_Definition]] = defaultdict(list)
        self._classes: dict[str, list[ast.ClassDef]] = defaultdict(list)
        self._walk(ast.parse(source).body, "", None)

    def find(self, qualname: str, first_line: int | None) -> _Definition | None:
        candidates = self._definitions.get(qualname, [])
        if len(candidates) > 1 and first_line is not None:
            candidates = [
                candidate
                for candidate in candidates
                if first_line in (candidate.start_line, candidate.node.lineno)
            ]
        if len(candidates) == 1:
            return candidates[0]
        return None

    def find_class(self, qualname: str) -> ast.ClassDef | None:
        candidates = self._classes.get(qualname, [])
        if len(candidates) == 1:
            return candidates[0]
        return None

    def _walk(self, nodes: list[ast.AST], prefix: str, enclosing_class: str | None) -> None:
        for node in nodes:
            if isinstance(node, ast.ClassDef):
                class_qualname = prefix + node.name
                self._classes[class_qualname].append(node)
                self._walk(node.decorator_list, prefix, enclosing_class)
                self._walk(node.body, class_qualname + ".", class_qualname)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qualname = prefix + node.name
                self._definitions[qualname].append(_Definition(node, enclosing_class))
                defaults = [*node.args.defaults, *(d for d in node.args.kw_defaults if d is not None)]
                self._walk([*node.decorator_list, *defaults], prefix, enclosing_class)
                self._walk(node.body, qualname + ".<locals>.", None)
            elif isinstance(node, ast.Lambda):
                qualname = prefix + "<lambda>"
                self._definitions[qualname].append(_Definition(node, enclosing_class))
                defaults = [*node.args.defaults, *(d for d in node.args.kw_defaults if d is not None)]
                self._walk(defaults, prefix, enclosing_class)
                self._walk([node.body], qualname + ".<locals>.", None)
            else:
                self._walk(list(ast.iter_child_nodes(node)), prefix, enclosing_class)


def build_code_graph(recording: dict[str, Any], repo_path: Path) -> CodeGraph:
    """Turn one scenario recording written by the pytest plugin into a CodeGraph.

    Node details of repo functions are computed by parsing the recorded source
    files; generated nodes take their details from the recording; every other
    node name in the edges becomes a library node.
    """
    edges = {(caller, callee): count for caller, callee, count in recording["edges"]}
    locations: dict[str, list[Any]] = recording["locations"]
    generated_nodes: dict[str, dict[str, Any]] = recording["generated_nodes"]
    indexes: dict[str, _DefinitionIndex | None] = {}
    node_info: dict[str, NodeInfo] = {}
    for name in sorted({name for edge in edges for name in edge}):
        if name in generated_nodes:
            node_info[name] = _generated_node_info(name, generated_nodes[name], repo_path, indexes)
        elif name in locations:
            file, first_line = locations[name]
            node_info[name] = _repo_node_info(name, file, first_line, repo_path, indexes)
        else:
            node_info[name] = NodeInfo(
                name=name,
                kind="library",
                parent=name.split(":", 1)[0],
                file=None,
                start_line=None,
                end_line=None,
                fingerprint=None,
            )
    return CodeGraph(
        scenario=recording["scenario"],
        edges=edges,
        node_info=node_info,
        outcome=recording["outcome"],
        recording_error=recording["recording_error"],
    )


def _repo_node_info(
    name: str,
    file: str,
    first_line: int | None,
    repo_path: Path,
    indexes: dict[str, _DefinitionIndex | None],
) -> NodeInfo:
    module, qualname = name.split(":", 1)
    qualname = qualname.split("[", 1)[0]
    if file not in indexes:
        indexes[file] = _parse_file(file)
    index = indexes[file]
    definition = index.find(qualname, first_line) if index is not None else None
    if definition is None:
        return NodeInfo(
            name=name,
            kind="function",
            parent=module,
            file=_relative_path(file, repo_path),
            start_line=first_line,
            end_line=None,
            fingerprint=None,
        )
    is_method = definition.enclosing_class is not None
    return NodeInfo(
        name=name,
        kind="method" if is_method else "function",
        parent=f"{module}:{definition.enclosing_class}" if is_method else module,
        file=_relative_path(file, repo_path),
        start_line=definition.start_line,
        end_line=definition.node.end_lineno,
        fingerprint=hashlib.sha256(ast.dump(definition.node).encode()).hexdigest(),
    )


def _generated_node_info(
    name: str,
    generated: dict[str, Any],
    repo_path: Path,
    indexes: dict[str, _DefinitionIndex | None],
) -> NodeInfo:
    class_file = generated["class_file"]
    if class_file is None:
        return NodeInfo(
            name=name,
            kind="generated",
            parent=generated["parent"],
            file=None,
            start_line=None,
            end_line=None,
            fingerprint=generated["fingerprint"],
        )
    if class_file not in indexes:
        indexes[class_file] = _parse_file(class_file)
    index = indexes[class_file]
    class_qualname = generated["parent"].split(":", 1)[1]
    class_definition = index.find_class(class_qualname) if index is not None else None
    start_line = end_line = None
    if class_definition is not None:
        start_line = min([class_definition.lineno, *(d.lineno for d in class_definition.decorator_list)])
        end_line = class_definition.end_lineno
    return NodeInfo(
        name=name,
        kind="method",
        parent=generated["parent"],
        file=_relative_path(class_file, repo_path),
        start_line=start_line,
        end_line=end_line,
        fingerprint=generated["fingerprint"],
    )


def _parse_file(file: str) -> _DefinitionIndex | None:
    try:
        return _DefinitionIndex(Path(file).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return None


def _relative_path(file: str, repo_path: Path) -> str:
    try:
        return Path(file).resolve().relative_to(repo_path.resolve()).as_posix()
    except ValueError:
        return file
