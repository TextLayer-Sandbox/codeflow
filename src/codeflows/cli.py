"""Command-line interface: renders the call graphs or diffs of golden scenarios to image or DOT files."""

import argparse
import hashlib
import importlib.util
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from codeflows.graph import CodeGraph, ScenarioDiff
from codeflows.render import to_dot
from codeflows.runner import Codeflow, CodeflowError

_FORMATS = ("png", "svg", "dot")
_DEFAULT_RUN_COMMAND = "uv run pytest"
_DEFAULT_TIMEOUT_SECONDS = 600.0
_EXIT_OK = 0
_EXIT_FAILED = 1
_EXIT_GRAPHVIZ_MISSING = 2
_SLUG_HASH_LENGTH = 8


def main(argv: Sequence[str] | None = None) -> int:
    """Run the `codeflows` command line with `argv` (default sys.argv[1:]) and return its exit code."""
    parser = _build_parser()
    arguments = parser.parse_args(argv)
    run_command = shlex.split(arguments.run_command)
    if not run_command:
        parser.error("--run-command must not be empty")

    if arguments.format != "dot" and _available_renderer() is None:
        print(
            "codeflows: no Graphviz renderer found; install `codeflows[render]` (or Graphviz) or use --format dot",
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
        print(f"codeflows: {error}", file=sys.stderr)
        return _EXIT_FAILED

    only_changes = arguments.command == "diff" and arguments.only_changes
    return _write_scenarios(subjects, arguments.out, arguments.format, only_changes)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="codeflows", description="Render the call graphs of golden scenarios.")
    commands = parser.add_subparsers(dest="command", required=True)

    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--out", required=True, type=Path, help="directory to write one file per scenario into")
    shared.add_argument("--format", choices=_FORMATS, default="png", help="output format (default: png)")
    shared.add_argument("--repo", type=Path, default=Path.cwd(), help="repository path (default: current directory)")
    shared.add_argument(
        "--run-command",
        default=_DEFAULT_RUN_COMMAND,
        help=f'pytest invocation that runs the scenarios (default: "{_DEFAULT_RUN_COMMAND}")',
    )
    shared.add_argument(
        "--timeout", type=float, default=_DEFAULT_TIMEOUT_SECONDS, help="seconds allowed per scenario run"
    )

    diff = commands.add_parser("diff", parents=[shared], help="render how scenarios changed between two revisions")
    diff.add_argument("start", nargs="?", default="HEAD", help="start revision (default: HEAD)")
    diff.add_argument("end", nargs="?", default=None, help="end revision (default: the working tree)")
    diff.add_argument("--only-changes", action="store_true", help="show only changed edges and their neighbours")

    show = commands.add_parser("show", parents=[shared], help="render the scenarios at one revision")
    show.add_argument("revision", nargs="?", default=None, help="revision (default: the working tree)")
    return parser


def _write_scenarios(
    subjects: dict[str, CodeGraph | ScenarioDiff], out_dir: Path, output_format: str, only_changes: bool
) -> int:
    """Write one file per scenario into `out_dir`, continuing past scenarios that fail to render."""
    out_dir.mkdir(parents=True, exist_ok=True)
    failed_scenarios: list[str] = []
    taken_slugs: set[str] = set()
    for name, subject in subjects.items():
        path = out_dir / f"{_unique_slug(name, taken_slugs)}.{output_format}"
        dot_text = to_dot(subject, only_changes=only_changes)
        try:
            _write_rendering(dot_text, path, output_format)
        except (OSError, CodeflowError) as error:
            print(f"codeflows: rendering scenario {name!r} failed: {error}", file=sys.stderr)
            failed_scenarios.append(name)
            continue
        print(path)
    if failed_scenarios:
        print(f"codeflows: {len(failed_scenarios)} scenario(s) failed: {', '.join(failed_scenarios)}", file=sys.stderr)
        return _EXIT_FAILED
    return _EXIT_OK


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
