"""Unit tests for graph deltas and end-to-end tests for diffing revisions of a git fixture repo."""

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from codeflows import Codeflow, CodeflowError, CodeGraph, GraphDelta, NodeInfo, ScenarioDiff


def node(name: str, fingerprint: str | None) -> NodeInfo:
    return NodeInfo(
        name=name, kind="function", parent="m", file="m.py", start_line=1, end_line=2, fingerprint=fingerprint
    )


def graph(edges: dict[tuple[str, str], int], fingerprints: dict[str, str | None]) -> CodeGraph:
    return CodeGraph(
        scenario="s",
        edges=edges,
        node_info={name: node(name, fingerprint) for name, fingerprint in fingerprints.items()},
        outcome="passed",
    )


def test_delta_with_reports_exact_differences() -> None:
    start = graph(
        {("a", "b"): 1, ("a", "c"): 2, ("a", "d"): 1},
        {"a": "fa", "b": "fb", "c": "fc", "d": "fd", "lib": None},
    )
    end = graph(
        {("a", "b"): 1, ("a", "c"): 3, ("a", "e"): 4},
        {"a": "fa", "b": "fb2", "c": "fc", "e": "fe", "lib": None},
    )
    assert start.delta_with(end) == GraphDelta(
        added_edges={("a", "e"): 4},
        deleted_edges={("a", "d"): 1},
        count_changes={("a", "c"): (2, 3)},
        changed_nodes={"b"},
    )


def test_none_fingerprints_are_never_changed_nodes() -> None:
    start = graph({("a", "b"): 1}, {"a": None, "b": "fb"})
    end = graph({("a", "b"): 1}, {"a": "fa", "b": None})
    assert start.delta_with(end).is_empty


def test_identical_graphs_have_empty_delta() -> None:
    same = graph({("a", "b"): 1}, {"a": "fa", "b": "fb"})
    assert same.delta_with(same).is_empty


def test_delta_and_scenario_diff_round_trip() -> None:
    start = graph({("a", "b"): 1}, {"a": "fa", "b": "fb"})
    end = graph({("a", "b"): 2, ("a", "c"): 1}, {"a": "fa2", "b": "fb", "c": "fc"})
    diff = ScenarioDiff.between("s", start, end)
    assert ScenarioDiff.from_dict(diff.to_dict()) == diff
    assert GraphDelta.from_dict(diff.delta.to_dict()) == diff.delta
    missing_start = ScenarioDiff.between("s", None, end)
    assert ScenarioDiff.from_dict(missing_start.to_dict()) == missing_start


def test_missing_side_counts_as_empty_graph() -> None:
    end = graph({("a", "b"): 1}, {"a": "fa", "b": "fb"})
    assert ScenarioDiff.between("s", None, end).delta == GraphDelta({("a", "b"): 1}, {}, {}, set())
    assert ScenarioDiff.between("s", end, None).delta == GraphDelta({}, {("a", "b"): 1}, {}, set())


CALC_BEFORE = """
def helper_a(x):
    return x + 1


def helper_b(x):
    return x * 2


def body(x):
    return x - 1


def run(x):
    return helper_a(x) + helper_b(x) + body(x)
"""

CALC_AFTER = """
def helper_a(x):
    return x + 1


def helper_b(x):
    return x * 2


def extra(x):
    return x + 100


def body(x):
    return x - 2


def run(x):
    return helper_a(x) + extra(x) + body(x)
"""

CALC_WORKING_TREE = CALC_AFTER.replace("return x + 1\n", "return x + 10\n", 1)

SCENARIO_ONE = """
from codeflows import golden_scenario
from shop.calc import run


@golden_scenario("one")
def test_one():
    assert run(1) is not None
"""

SCENARIO_TWO = """

@golden_scenario("two")
def test_two():
    assert run(2) is not None
"""

PYPROJECT = """
[project]
name = "shop"
version = "0.1.0"

[tool.pytest.ini_options]
pythonpath = ["src"]
testpaths = ["tests"]
"""

ROOT_ONE = "test_flow:test_one"
ROOT_TWO = "test_flow:test_two"
RUN = "shop.calc:run"


def write(repo: Path, relative_path: str, content: str) -> None:
    path = repo / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content).lstrip())


def git(repo: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *arguments], check=True, capture_output=True, text=True
    ).stdout


def commit_all(repo: Path, message: str) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


@pytest.fixture(scope="module")
def git_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    repo = tmp_path_factory.mktemp("git-shop")
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.com")
    write(repo, "pyproject.toml", PYPROJECT)
    write(repo, "src/shop/__init__.py", "")
    write(repo, "src/shop/calc.py", CALC_BEFORE)
    write(repo, "tests/test_flow.py", SCENARIO_ONE)
    commit_all(repo, "first")
    write(repo, "src/shop/calc.py", CALC_AFTER)
    write(repo, "tests/test_flow.py", SCENARIO_ONE + SCENARIO_TWO)
    commit_all(repo, "second")
    write(repo, "src/shop/calc.py", CALC_WORKING_TREE)
    return repo


@pytest.fixture(scope="module")
def codeflow(git_repo: Path) -> Codeflow:
    return Codeflow(git_repo, run_command=(sys.executable, "-m", "pytest", "-p", "no:cacheprovider"))


def assert_no_extra_worktrees(repo: Path) -> None:
    assert len(git(repo, "worktree", "list").strip().splitlines()) == 1


def test_diff_between_two_commits(codeflow: Codeflow, git_repo: Path) -> None:
    diffs = codeflow.diff("HEAD~1", "HEAD")
    assert set(diffs) == {"one", "two"}

    one = diffs["one"]
    assert one.start is not None and one.end is not None
    assert one.delta == GraphDelta(
        added_edges={(RUN, "shop.calc:extra"): 1},
        deleted_edges={(RUN, "shop.calc:helper_b"): 1},
        count_changes={},
        changed_nodes={RUN, "shop.calc:body"},
    )
    assert one.start.node_info["shop.calc:body"].file == "src/shop/calc.py"

    two = diffs["two"]
    assert two.start is None
    assert two.end is not None
    assert two.delta == GraphDelta(
        added_edges={
            (ROOT_TWO, RUN): 1,
            (RUN, "shop.calc:helper_a"): 1,
            (RUN, "shop.calc:extra"): 1,
            (RUN, "shop.calc:body"): 1,
        },
        deleted_edges={},
        count_changes={},
        changed_nodes=set(),
    )
    assert_no_extra_worktrees(git_repo)


def test_diff_head_against_working_tree(codeflow: Codeflow, git_repo: Path) -> None:
    diffs = codeflow.diff("HEAD")
    assert set(diffs) == {"one", "two"}
    for scenario in ("one", "two"):
        assert diffs[scenario].delta == GraphDelta({}, {}, {}, {"shop.calc:helper_a"})
    assert_no_extra_worktrees(git_repo)


def test_unknown_revision_names_the_failing_side(codeflow: Codeflow, git_repo: Path) -> None:
    with pytest.raises(CodeflowError, match=r"start \(no-such-revision\)"):
        codeflow.diff("no-such-revision")
    assert_no_extra_worktrees(git_repo)
