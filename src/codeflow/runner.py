"""Runs a repo's golden scenarios in a subprocess and loads the recorded call graphs."""

import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from collections.abc import Sequence
from pathlib import Path

from codeflow.graph import CodeGraph, ScenarioDiff, build_code_graph

_PYTEST_EXIT_OK = 0
_PYTEST_EXIT_TESTS_FAILED = 1
_PYTEST_EXIT_NO_TESTS_COLLECTED = 5
_STASH_MESSAGE = "codeflow: auto-stash"
_OPERATION_IN_PROGRESS_MARKERS = (
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "rebase-merge",
    "rebase-apply",
)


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

        `revision` None runs the current working tree in place. Any git revision is
        checked out (detached) in the repo itself, with uncommitted and untracked changes
        stashed meanwhile, and run there; the original branch and the stashed changes
        are always put back afterwards. Node file paths are relative to the repo.

        Pytest exit codes 0 and 1 are normal (1 means some scenario failed), 5 means no
        scenarios were found; anything else raises CodeflowError with pytest's output.
        """
        if revision is None:
            return self._run_scenarios(self.repo_path, dict(os.environ), "working tree")
        with self._checkout(revision) as checkout:
            return self._run_scenarios(checkout, self._checkout_environment(), revision)

    def diff(self, start: str = "HEAD", end: str | None = None) -> dict[str, ScenarioDiff]:
        """Compare the scenarios at revision `start` with those at `end` (None is the working tree).

        Returns scenario name -> ScenarioDiff for every scenario present on either side.
        Raises CodeflowError naming the side that could not be run.
        """
        graphs = {}
        sides = (("start", start), ("end", end))
        # The working tree is recorded before any revision is checked out over it.
        for side, revision in sorted(sides, key=lambda pair: pair[1] is not None):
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
        """Check out `revision` (detached) in the repo itself and yield the repo path, restoring the repo on exit.

        Uncommitted and untracked (not ignored) changes are stashed first and popped again on exit,
        and the original branch (or commit when HEAD was detached) is checked out again. If the
        repo cannot be restored the stash is kept and a CodeflowError says how to finish by hand.
        """
        self._refuse_if_operation_in_progress()
        original_ref = self._current_ref()
        stashed = False
        if self._git("status", "--porcelain", "--untracked-files=all").strip():
            self._announce_stash(original_ref)
            stash_before = self._git("rev-parse", "--quiet", "--verify", "refs/stash", allowed_failure=True)
            self._git("stash", "push", "--include-untracked", "--message", _STASH_MESSAGE)
            stashed = self._git("rev-parse", "--quiet", "--verify", "refs/stash", allowed_failure=True) != stash_before
        try:
            self._git("checkout", "--detach", revision)
            yield self.repo_path
        finally:
            self._restore(original_ref, stashed)

    def _refuse_if_operation_in_progress(self) -> None:
        for marker in _OPERATION_IN_PROGRESS_MARKERS:
            marker_path = self.repo_path / self._git("rev-parse", "--git-path", marker).strip()
            if marker_path.exists():
                raise CodeflowError(
                    f"{self.repo_path} is in the middle of a merge, rebase, cherry-pick or revert ({marker} exists); "
                    "finish or abort it before running codeflow"
                )

    def _current_ref(self) -> str:
        """The checked-out branch name, or the commit sha when HEAD is detached."""
        try:
            branch = self._git("symbolic-ref", "--quiet", "--short", "HEAD", allowed_failure=True).strip()
            if branch:
                return branch
            return self._git("rev-parse", "--verify", "HEAD").strip()
        except CodeflowError as error:
            raise CodeflowError(f"cannot determine where HEAD is in {self.repo_path}: {error}") from error

    def _announce_stash(self, original_ref: str) -> None:
        print(
            f"codeflow: stashing your uncommitted and untracked changes in {self.repo_path} "
            f"({_STASH_MESSAGE!r}) to check out another revision.\n"
            "codeflow: if this process is killed, restore your work with:\n"
            f"  git -C {self.repo_path} checkout {original_ref}\n"
            f"  git -C {self.repo_path} stash pop",
            file=sys.stderr,
        )

    def _restore(self, original_ref: str, stashed: bool) -> None:
        try:
            self._git("checkout", original_ref)
        except CodeflowError as error:
            kept = " Your changes are still in the stash (`git stash list`)." if stashed else ""
            follow_up = " then run `git stash pop`" if stashed else ""
            raise CodeflowError(
                f"could not check {original_ref} out again in {self.repo_path}, so the repo is left on another "
                f"revision.{kept} Run `git -C {self.repo_path} checkout {original_ref}`{follow_up}. {error}"
            ) from error
        if not stashed:
            return
        try:
            self._git("stash", "pop")
        except CodeflowError as error:
            raise CodeflowError(
                f"{self.repo_path} is back on {original_ref} but your stashed changes did not apply cleanly "
                "and are kept in the stash. Resolve the conflicts, then run "
                f"`git -C {self.repo_path} stash drop` (or `git stash pop` again after cleaning up). {error}"
            ) from error

    def _git(self, *arguments: str, allowed_failure: bool = False) -> str:
        """Run git in the repo and return its stdout; a failure raises CodeflowError unless `allowed_failure`."""
        command = ["git", "-C", str(self.repo_path), *arguments]
        try:
            completed = subprocess.run(command, capture_output=True, text=True)
        except OSError as os_error:
            raise CodeflowError(f"could not run {' '.join(command)}: {os_error}") from os_error
        if completed.returncode != 0 and not allowed_failure:
            raise CodeflowError(f"{' '.join(command)} failed: {completed.stderr.strip()}")
        return completed.stdout

    def _checkout_environment(self) -> dict[str, str]:
        """Process environment for running an older revision with the repo's existing virtualenv."""
        environment = dict(os.environ)
        if self.run_command and Path(self.run_command[0]).name == "uv":
            environment["UV_NO_SYNC"] = "1"
        return environment

    def _run_scenarios(self, root: Path, environment: dict[str, str], label: str) -> dict[str, CodeGraph]:
        with tempfile.TemporaryDirectory(prefix="codeflow-") as out_dir:
            command = [*self.run_command, f"--codeflow-out={out_dir}"]
            print(f"codeflow: running golden scenarios at {label} in {root} ...", file=sys.stderr)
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
                print("codeflow: no golden scenarios found", file=sys.stderr)
                return {}
            if completed.returncode not in (_PYTEST_EXIT_OK, _PYTEST_EXIT_TESTS_FAILED):
                raise CodeflowError(
                    f"{' '.join(command)} exited with code {completed.returncode}\n"
                    f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
                )
            graphs = self._load_graphs(Path(out_dir), root)
        print(f"codeflow: recorded {len(graphs)} scenarios", file=sys.stderr)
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
