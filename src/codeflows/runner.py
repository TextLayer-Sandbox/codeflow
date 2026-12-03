"""Runs a repo's golden scenarios in a subprocess and loads the recorded call graphs."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from collections.abc import Sequence
from pathlib import Path

from codeflows.graph import CodeGraph, ScenarioDiff, build_code_graph

_PYTEST_EXIT_OK = 0
_PYTEST_EXIT_TESTS_FAILED = 1
_PYTEST_EXIT_NO_TESTS_COLLECTED = 5


class CodeflowError(Exception):
    """Running the scenarios or reading their recordings failed."""


class Codeflow:
    """The golden scenarios of one repo, run through `run_command` (a pytest invocation)."""

    def __init__(
        self,
        repo_path: str | Path,
        run_command: Sequence[str] = ("uv", "run", "pytest"),
        timeout: float = 600,
    ) -> None:
        self.repo_path = Path(repo_path)
        self.run_command = tuple(run_command)
        self.timeout = timeout

    def graphs_at(self, revision: str | None = None) -> dict[str, CodeGraph]:
        """Run the scenarios and return scenario name -> call graph.

        `revision` None runs the current working tree. Any git revision is
        checked out into a temporary detached worktree outside the repo and
        run there with the repo's existing environment, with the checkout's
        source root first on PYTHONPATH; the worktree is always removed.
        Node file paths are relative to the root that was run.

        Pytest exit codes 0 and 1 are normal (1 means some scenario failed), 5 means no
        scenarios were found; anything else raises CodeflowError with pytest's output.
        """
        if revision is None:
            return self._run_scenarios(self.repo_path, dict(os.environ), "working tree")
        with self._checkout(revision) as checkout:
            return self._run_scenarios(checkout, self._checkout_environment(checkout), revision)

    def diff(self, start: str = "HEAD", end: str | None = None) -> dict[str, ScenarioDiff]:
        """Compare the scenarios at revision `start` with those at `end` (None is the working tree).

        Returns scenario name -> ScenarioDiff for every scenario present on either side.
        Raises CodeflowError naming the side that could not be run.
        """
        graphs = {}
        for side, revision in (("start", start), ("end", end)):
            try:
                graphs[side] = self.graphs_at(revision)
            except CodeflowError as error:
                label = "working tree" if revision is None else revision
                raise CodeflowError(f"running the scenarios at the {side} ({label}) failed: {error}") from error
        return {
            scenario: ScenarioDiff.between(scenario, graphs["start"].get(scenario), graphs["end"].get(scenario))
            for scenario in sorted(graphs["start"].keys() | graphs["end"].keys())
        }

    @contextmanager
    def _checkout(self, revision: str) -> Iterator[Path]:
        """A detached git worktree of `revision` in a temporary directory, removed on exit."""
        directory = Path(tempfile.mkdtemp(prefix="codeflows-checkout-"))
        try:
            self._git("worktree", "add", "--detach", str(directory), revision)
            try:
                yield directory
            finally:
                removal = subprocess.run(
                    ["git", "-C", str(self.repo_path), "worktree", "remove", "--force", str(directory)],
                    capture_output=True,
                    text=True,
                )
                if removal.returncode != 0:
                    shutil.rmtree(directory, ignore_errors=True)
                    subprocess.run(
                        ["git", "-C", str(self.repo_path), "worktree", "prune"], capture_output=True, text=True
                    )
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def _git(self, *arguments: str) -> None:
        command = ["git", "-C", str(self.repo_path), *arguments]
        try:
            completed = subprocess.run(command, capture_output=True, text=True)
        except OSError as os_error:
            raise CodeflowError(f"could not run {' '.join(command)}: {os_error}") from os_error
        if completed.returncode != 0:
            raise CodeflowError(f"{' '.join(command)} failed: {completed.stderr.strip()}")

    def _checkout_environment(self, checkout: Path) -> dict[str, str]:
        """Process environment that imports the checkout's code with the original repo's environment."""
        environment = dict(os.environ)
        source_root = checkout / "src" if (checkout / "src").is_dir() else checkout
        environment["PYTHONPATH"] = os.pathsep.join(
            [str(source_root), *([environment["PYTHONPATH"]] if environment.get("PYTHONPATH") else [])]
        )
        if self.run_command and Path(self.run_command[0]).name == "uv":
            environment["UV_PROJECT_ENVIRONMENT"] = str(self.repo_path.resolve() / ".venv")
            environment["UV_NO_SYNC"] = "1"
        return environment

    def _run_scenarios(self, root: Path, environment: dict[str, str], label: str) -> dict[str, CodeGraph]:
        with tempfile.TemporaryDirectory(prefix="codeflows-") as out_dir:
            command = [*self.run_command, f"--codeflows-out={out_dir}"]
            print(f"codeflows: running golden scenarios at {label} in {root} ...", file=sys.stderr)
            try:
                completed = subprocess.run(
                    command,
                    cwd=root,
                    env=environment,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                )
            except subprocess.TimeoutExpired as timeout_error:
                raise CodeflowError(
                    f"{' '.join(command)} timed out after {self.timeout}s\n"
                    f"stdout:\n{_decode(timeout_error.stdout)}\nstderr:\n{_decode(timeout_error.stderr)}"
                ) from timeout_error
            except OSError as os_error:
                raise CodeflowError(f"could not run {' '.join(command)}: {os_error}") from os_error
            if completed.returncode == _PYTEST_EXIT_NO_TESTS_COLLECTED:
                print("codeflows: no golden scenarios found", file=sys.stderr)
                return {}
            if completed.returncode not in (_PYTEST_EXIT_OK, _PYTEST_EXIT_TESTS_FAILED):
                raise CodeflowError(
                    f"{' '.join(command)} exited with code {completed.returncode}\n"
                    f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
                )
            graphs = self._load_graphs(Path(out_dir), root)
        print(f"codeflows: recorded {len(graphs)} scenarios", file=sys.stderr)
        return graphs

    def _load_graphs(self, out_dir: Path, root: Path) -> dict[str, CodeGraph]:
        graphs: dict[str, CodeGraph] = {}
        for path in sorted(out_dir.glob("*.json")):
            graph = build_code_graph(json.loads(path.read_text(encoding="utf-8")), root)
            graphs[graph.scenario] = graph
        return graphs


def _decode(output: str | bytes | None) -> str:
    if isinstance(output, bytes):
        return output.decode(errors="replace")
    return output or ""
