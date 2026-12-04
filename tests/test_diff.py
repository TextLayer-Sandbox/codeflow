"""Unit tests for graph deltas and end-to-end tests for diffing revisions of a git fixture repo."""

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from codeflow import Codeflow, CodeflowError, CodeGraph, GraphDelta, NodeInfo, ScenarioDiff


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
from codeflow import golden_scenario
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


def build_shop_repo(repo: Path) -> Path:
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.com")
    write(repo, ".gitignore", "__pycache__/\n")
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
def git_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_shop_repo(tmp_path_factory.mktemp("git-shop"))


@pytest.fixture
def scratch_repo(tmp_path: Path) -> Path:
    """A fresh copy of the shop repo that a test may leave dirty."""
    repo = tmp_path / "scratch-shop"
    repo.mkdir()
    return build_shop_repo(repo)


@pytest.fixture(scope="module")
def codeflow(git_repo: Path) -> Codeflow:
    return Codeflow(git_repo, run_command=(sys.executable, "-m", "pytest", "-p", "no:cacheprovider"))


def repo_state(repo: Path) -> dict[str, str]:
    """Everything a codeflow run must leave exactly as it found it."""
    return {
        "branch": git(repo, "branch", "--show-current"),
        "head": git(repo, "rev-parse", "HEAD"),
        "status": git(repo, "status", "--porcelain", "--untracked-files=all"),
        "stash": git(repo, "stash", "list"),
        "worktrees": git(repo, "worktree", "list").count("\n").__str__(),
    }


def assert_repo_restored(repo: Path, before: dict[str, str]) -> None:
    assert repo_state(repo) == before


def test_diff_between_two_commits(codeflow: Codeflow, git_repo: Path) -> None:
    before = repo_state(git_repo)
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
    assert_repo_restored(git_repo, before)


def test_diff_head_against_working_tree(codeflow: Codeflow, git_repo: Path) -> None:
    before = repo_state(git_repo)
    diffs = codeflow.diff("HEAD")
    assert set(diffs) == {"one", "two"}
    for scenario in ("one", "two"):
        assert diffs[scenario].delta == GraphDelta({}, {}, {}, {"shop.calc:helper_a"})
    assert_repo_restored(git_repo, before)


def test_unknown_revision_names_the_failing_side(codeflow: Codeflow, git_repo: Path) -> None:
    before = repo_state(git_repo)
    with pytest.raises(CodeflowError, match=r"start \(no-such-revision\)"):
        codeflow.diff("no-such-revision")
    assert_repo_restored(git_repo, before)


@pytest.fixture
def observed_runs(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, str]]:
    """Records the repo's HEAD, branch and stash list at the moment each scenario run starts."""
    runs: list[dict[str, str]] = []
    original = Codeflow._run_scenarios

    def observing(self: Codeflow, root: Path, environment: dict[str, str], label: str):
        runs.append(
            {
                "label": label,
                "root": str(root),
                "branch": git(root, "branch", "--show-current"),
                "head": git(root, "rev-parse", "HEAD").strip(),
                "stash": git(root, "stash", "list"),
                "calc": (root / "src/shop/calc.py").read_text(),
            }
        )
        return original(self, root, environment, label)

    monkeypatch.setattr(Codeflow, "_run_scenarios", observing)
    return runs


def shop_codeflow(repo: Path, run_command: tuple[str, ...] | None = None) -> Codeflow:
    return Codeflow(repo, run_command=run_command or (sys.executable, "-m", "pytest", "-p", "no:cacheprovider"))


def test_dirty_working_tree_is_restored_after_diffing_a_revision(
    scratch_repo: Path, observed_runs: list[dict[str, str]]
) -> None:
    write(scratch_repo, "notes.txt", "scribbles\n")
    before = repo_state(scratch_repo)
    contents_before = (scratch_repo / "src/shop/calc.py").read_text()

    diffs = shop_codeflow(scratch_repo).diff("HEAD~1")

    assert set(diffs) == {"one", "two"}
    assert_repo_restored(scratch_repo, before)
    assert (scratch_repo / "src/shop/calc.py").read_text() == contents_before
    assert (scratch_repo / "notes.txt").read_text() == "scribbles\n"
    assert git(scratch_repo, "branch", "--show-current").strip() == "main"
    assert git(scratch_repo, "stash", "list") == ""
    assert [run["label"] for run in observed_runs] == ["working tree", "HEAD~1"]


def test_revision_is_checked_out_in_the_repo_itself(scratch_repo: Path, observed_runs: list[dict[str, str]]) -> None:
    write(scratch_repo, "notes.txt", "scribbles\n")
    first_commit = git(scratch_repo, "rev-parse", "HEAD~1").strip()

    shop_codeflow(scratch_repo).diff("HEAD~1")

    working_tree_run, revision_run = observed_runs
    assert working_tree_run["branch"].strip() == "main"
    assert working_tree_run["calc"] == CALC_WORKING_TREE.lstrip()
    assert revision_run["root"] == str(scratch_repo)
    assert revision_run["branch"] == ""
    assert revision_run["head"] == first_commit
    assert revision_run["calc"] == CALC_BEFORE.lstrip()
    assert "codeflow: auto-stash" in revision_run["stash"]


def test_clean_working_tree_creates_no_stash(scratch_repo: Path, observed_runs: list[dict[str, str]]) -> None:
    commit_all(scratch_repo, "working tree edits")
    before = repo_state(scratch_repo)

    shop_codeflow(scratch_repo).diff("HEAD~1", "HEAD")

    assert [run["stash"] for run in observed_runs] == ["", ""]
    assert_repo_restored(scratch_repo, before)


def test_detached_head_is_restored_to_the_same_commit(scratch_repo: Path) -> None:
    commit_all(scratch_repo, "working tree edits")
    git(scratch_repo, "checkout", "-q", "--detach", "HEAD~1")
    before = repo_state(scratch_repo)

    shop_codeflow(scratch_repo).diff("main")

    assert before["branch"] == ""
    assert_repo_restored(scratch_repo, before)


def test_failing_scenario_run_on_the_other_side_restores_the_repo(scratch_repo: Path) -> None:
    write(scratch_repo, "notes.txt", "scribbles\n")
    before = repo_state(scratch_repo)
    fails_when_scenario_two_is_absent = (
        sys.executable,
        "-c",
        "import pathlib, sys; sys.exit(0 if 'two' in pathlib.Path('tests/test_flow.py').read_text() else 2)",
    )

    with pytest.raises(CodeflowError, match=r"start \(HEAD~1\)"):
        shop_codeflow(scratch_repo, fails_when_scenario_two_is_absent).diff("HEAD~1")

    assert_repo_restored(scratch_repo, before)


def test_unknown_revision_restores_a_dirty_repo(scratch_repo: Path) -> None:
    write(scratch_repo, "notes.txt", "scribbles\n")
    before = repo_state(scratch_repo)

    with pytest.raises(CodeflowError, match=r"start \(no-such-revision\)"):
        shop_codeflow(scratch_repo).diff("no-such-revision")

    assert_repo_restored(scratch_repo, before)
    assert (scratch_repo / "notes.txt").read_text() == "scribbles\n"


def test_refuses_to_run_in_the_middle_of_a_merge(scratch_repo: Path) -> None:
    (scratch_repo / ".git" / "MERGE_HEAD").write_text(git(scratch_repo, "rev-parse", "HEAD~1"))
    before = repo_state(scratch_repo)

    with pytest.raises(CodeflowError, match="middle of a merge"):
        shop_codeflow(scratch_repo).diff("HEAD~1")

    assert_repo_restored(scratch_repo, before)


def leave_file_behind(monkeypatch: pytest.MonkeyPatch, relative_path: str) -> None:
    """Makes every revision run (not the working-tree run) write `relative_path` into the repo."""
    original = Codeflow._run_scenarios

    def leaving_a_file(self: Codeflow, root: Path, environment: dict[str, str], label: str):
        if label != "working tree":
            write(root, relative_path, "left behind by the revision run\n")
        return original(self, root, environment, label)

    monkeypatch.setattr(Codeflow, "_run_scenarios", leaving_a_file)


def test_failed_stash_pop_keeps_the_stash_and_explains(scratch_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(scratch_repo, "notes.txt", "scribbles\n")
    leave_file_behind(monkeypatch, "notes.txt")

    with pytest.raises(CodeflowError, match="did not apply cleanly"):
        shop_codeflow(scratch_repo).graphs_at("HEAD~1")

    assert git(scratch_repo, "branch", "--show-current").strip() == "main"
    assert "codeflow: auto-stash" in git(scratch_repo, "stash", "list")


def test_failed_checkout_back_keeps_the_stash_and_explains(scratch_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(scratch_repo, "notes.txt", "scribbles\n")
    leave_file_behind(monkeypatch, "src/shop/calc.py")

    with pytest.raises(CodeflowError, match=r"could not check main out again.*git stash pop"):
        shop_codeflow(scratch_repo).graphs_at("HEAD~1")

    assert "codeflow: auto-stash" in git(scratch_repo, "stash", "list")
