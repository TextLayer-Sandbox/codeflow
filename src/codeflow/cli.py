"""Command-line interface: renders the call graphs or diffs of golden scenarios to image or DOT files."""

import argparse
import hashlib
import importlib.util
import json
import re
import shlex
import shutil
import subprocess
import sys
import webbrowser
from collections.abc import Sequence
from pathlib import Path

from codeflow.graph import CodeGraph, ScenarioDiff
from codeflow.render import to_dot, to_html
from codeflow.runner import Codeflow, CodeflowError

_FORMATS = ("html", "png", "svg", "dot")
_DEFAULT_RUN_COMMAND = "uv run pytest"
_DEFAULT_TIMEOUT_SECONDS = 600.0
_EXIT_OK = 0
_EXIT_FAILED = 1
_EXIT_GRAPHVIZ_MISSING = 2
_SLUG_HASH_LENGTH = 8


def main(argv: Sequence[str] | None = None) -> int:
    """Run the `codeflow` command line with `argv` (default sys.argv[1:]) and return its exit code."""
    parser = _build_parser()
    arguments = parser.parse_args(argv)
    run_command = shlex.split(arguments.run_command)
    if not run_command:
        parser.error("--run-command must not be empty")
    try:
        notes = _load_notes(arguments.notes) if arguments.notes is not None else None
    except ValueError as error:
        print(f"codeflow: {error}", file=sys.stderr)
        return _EXIT_FAILED

    if arguments.format not in ("html", "dot") and _available_renderer() is None:
        print(
            "codeflow: no Graphviz renderer found; install `codeflow[render]` (or Graphviz) or use --format dot",
            file=sys.stderr,
        )
        return _EXIT_GRAPHVIZ_MISSING

    codeflow = Codeflow(arguments.repo, run_command=run_command, timeout=arguments.timeout)
    try:
        if arguments.command == "diff":
            subjects: dict[str, CodeGraph | ScenarioDiff] = dict(codeflow.diff(arguments.start, arguments.end))
        else:
            subjects = dict(codeflow.graphs_at(arguments.revision))
    except CodeflowError as error:
        print(f"codeflow: {error}", file=sys.stderr)
        return _EXIT_FAILED

    only_changes = arguments.command == "diff" and arguments.only_changes
    if arguments.command == "diff":
        revisions = (arguments.start, arguments.end)
    else:
        revisions = (None, arguments.revision)
    exit_code = _write_scenarios(
        subjects,
        arguments.out,
        arguments.format,
        only_changes,
        revisions=revisions,
        open_in_browser=arguments.open,
        notes=notes if arguments.format == "html" else None,
    )
    if notes and arguments.format == "html":
        unmatched = sorted(set(notes) - _node_ids(subjects))
        if unmatched:
            print(f"codeflow: notes matched no node in any scenario: {', '.join(unmatched)}", file=sys.stderr)
    return exit_code


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="codeflow", description="Render the call graphs of golden scenarios.")
    commands = parser.add_subparsers(dest="command", required=True)

    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--out", required=True, type=Path, help="directory to write one file per scenario into")
    shared.add_argument("--format", choices=_FORMATS, default="html", help="output format (default: html)")
    shared.add_argument("--repo", type=Path, default=Path.cwd(), help="repository path (default: current directory)")
    shared.add_argument(
        "--run-command",
        default=_DEFAULT_RUN_COMMAND,
        help=f'pytest invocation that runs the scenarios (default: "{_DEFAULT_RUN_COMMAND}")',
    )
    shared.add_argument("--open", action="store_true", help="open each written html file in the default browser")
    shared.add_argument(
        "--notes",
        type=Path,
        help="JSON file mapping node ids to a note shown in the html details panel of that node",
    )
    shared.add_argument(
        "--timeout", type=float, default=_DEFAULT_TIMEOUT_SECONDS, help="seconds allowed per scenario run"
    )

    diff = commands.add_parser("diff", parents=[shared], help="render how scenarios changed between two revisions")
    diff.add_argument("start", nargs="?", default="HEAD", help="start revision (default: HEAD)")
    diff.add_argument("end", nargs="?", default=None, help="end revision (default: the working tree)")
    diff.add_argument("--only-changes", action="store_true", help="show only changed edges and their neighbours (png, svg, dot; html has a toggle instead)")

    show = commands.add_parser("show", parents=[shared], help="render the scenarios at one revision")
    show.add_argument("revision", nargs="?", default=None, help="revision (default: the working tree)")
    return parser


def _write_scenarios(
    subjects: dict[str, CodeGraph | ScenarioDiff],
    out_dir: Path,
    output_format: str,
    only_changes: bool,
    revisions: tuple[str | None, str | None] = (None, None),
    open_in_browser: bool = False,
    notes: dict[str, str] | None = None,
) -> int:
    """Write one file per scenario into `out_dir`, continuing past scenarios that fail to render.

    `revisions` are the (start, end) revision labels shown on html pages;
    `open_in_browser` opens each written html file in the default browser;
    `notes` are attached to the matching nodes of html pages.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    failed_scenarios: list[str] = []
    taken_slugs: set[str] = set()
    for name, subject in subjects.items():
        path = out_dir / f"{_unique_slug(name, taken_slugs)}.{output_format}"
        try:
            if output_format == "html":
                path.write_text(to_html(subject, *revisions, notes=notes), encoding="utf-8")
            else:
                _write_rendering(to_dot(subject, only_changes=only_changes), path, output_format)
        except (OSError, CodeflowError) as error:
            print(f"codeflow: rendering scenario {name!r} failed: {error}", file=sys.stderr)
            failed_scenarios.append(name)
            continue
        print(path)
        if open_in_browser and output_format == "html":
            webbrowser.open(path.resolve().as_uri())
    if failed_scenarios:
        print(f"codeflow: {len(failed_scenarios)} scenario(s) failed: {', '.join(failed_scenarios)}", file=sys.stderr)
        return _EXIT_FAILED
    return _EXIT_OK


def _load_notes(path: Path) -> dict[str, str]:
    """The node-id-to-note mapping in the JSON file at `path`; raises ValueError if it is unreadable or malformed."""
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as error:
        raise ValueError(f"cannot read notes file {path}: {error}") from error
    except json.JSONDecodeError as error:
        raise ValueError(f"notes file {path} is not valid JSON: {error}") from error
    if not isinstance(loaded, dict):
        raise ValueError(f"notes file {path} must contain a JSON object mapping node ids to strings")
    for node_id, note in loaded.items():
        if not isinstance(note, str):
            raise ValueError(f"notes file {path}: the note for {node_id!r} must be a string")
    return loaded


def _node_ids(subjects: dict[str, CodeGraph | ScenarioDiff]) -> set[str]:
    """Every node id present in any of the `subjects`."""
    ids: set[str] = set()
    for subject in subjects.values():
        graphs = [subject] if isinstance(subject, CodeGraph) else [subject.start, subject.end]
        for graph in graphs:
            if graph is not None:
                ids.update(graph.node_info)
    return ids


def _available_renderer() -> str | None:
    """The renderer to use for png/svg output: system `dot` if on PATH, else `pygraphviz` if installed, else None."""
    if shutil.which("dot") is not None:
        return "dot"
    if importlib.util.find_spec("pygraphviz") is not None:
        return "pygraphviz"
    return None


def _write_rendering(dot_text: str, path: Path, output_format: str) -> None:
    if output_format == "dot":
        path.write_text(dot_text, encoding="utf-8")
        return
    if _available_renderer() == "pygraphviz":
        _write_rendering_with_pygraphviz(dot_text, path, output_format)
        return
    completed = subprocess.run(
        ["dot", f"-T{output_format}", "-o", str(path)],
        input=dot_text,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise CodeflowError(f"dot exited with code {completed.returncode}: {completed.stderr.strip()}")


def _write_rendering_with_pygraphviz(dot_text: str, path: Path, output_format: str) -> None:
    import pygraphviz

    try:
        pygraphviz.AGraph(string=dot_text).draw(str(path), format=output_format, prog="dot")
    except (ValueError, OSError) as error:
        raise CodeflowError(f"pygraphviz failed to render: {error}") from error


def _unique_slug(name: str, taken_slugs: set[str]) -> str:
    """A file-name-safe slug of `name`, suffixed with a short hash of the name if the slug is already taken."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "scenario"
    if slug in taken_slugs:
        slug = f"{slug}-{hashlib.sha256(name.encode()).hexdigest()[:_SLUG_HASH_LENGTH]}"
    taken_slugs.add(slug)
    return slug
