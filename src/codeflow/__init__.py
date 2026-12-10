"""Record the function calls observed while running golden pytest scenarios."""

from importlib.metadata import PackageNotFoundError, version

from codeflow.graph import CodeGraph, GraphDelta, NodeInfo, ScenarioDiff, build_code_graph
from codeflow.runner import Codeflow, CodeflowError
from codeflow.render import graph_view_data, to_dot, to_html
from codeflow.sdk import golden_scenario

try:
    __version__ = version("codeflow")
except PackageNotFoundError:
    __version__ = "0.0.0"

__all__ = [
    "Codeflow",
    "CodeGraph",
    "CodeflowError",
    "GraphDelta",
    "NodeInfo",
    "ScenarioDiff",
    "__version__",
    "build_code_graph",
    "golden_scenario",
    "graph_view_data",
    "to_dot",
    "to_html",
]
