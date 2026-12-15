"""Tests for the codeflow command line, run against a two-commit fixture repo."""

import json
import re
import stat
import xml.etree.ElementTree as ElementTree
import sys
from pathlib import Path

import pytest
from test_diff import CALC_AFTER, CALC_BEFORE, PYPROJECT, SCENARIO_ONE, SCENARIO_TWO, commit_all, git, write

from codeflow import Codeflow, to_dot
from codeflow.cli import _unique_slug, _write_rendering, main

RUN_COMMAND = f"{sys.executable} -m pytest -p no:cacheprovider"


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    repo = tmp_path_factory.mktemp("cli-shop")
    git(repo, "init", "-q")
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
    return repo


@pytest.fixture(scope="module")
def library(repo: Path) -> Codeflow:
    return Codeflow(repo, run_command=RUN_COMMAND.split())


def stub_dot(directory: Path) -> Path:
    """A `dot` stand-in that logs its arguments and writes the -o file."""
    directory.mkdir()
    log = directory / "calls.log"
    script = directory / "dot"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$@" >> "{log}"\n'
        'while [ $# -gt 0 ]; do\n'
        '  if [ "$1" = "-o" ]; then cat > "$2"; fi\n'
        "  shift\n"
        "done\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return log


def test_diff_dot_writes_one_file_per_scenario(
    repo: Path, library: Codeflow, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "nested" / "out"
    code = main(["diff", "HEAD~1", "HEAD", "--format", "dot", "--only-changes", "--repo", str(repo),
                 "--out", str(out), "--run-command", RUN_COMMAND])
    assert code == 0
    expected = library.diff("HEAD~1", "HEAD")
    assert {path.name for path in out.iterdir()} == {"one.dot", "two.dot"}
    for name, scenario_diff in expected.items():
        assert (out / f"{name}.dot").read_text() == to_dot(scenario_diff, only_changes=True)
    assert sorted(capsys.readouterr().out.split()) == [str(out / "one.dot"), str(out / "two.dot")]


def test_show_dot_writes_graph_of_revision(repo: Path, library: Codeflow, tmp_path: Path) -> None:
    code = main(["show", "HEAD~1", "--format", "dot", "--repo", str(repo), "--out", str(tmp_path),
                 "--run-command", RUN_COMMAND])
    assert code == 0
    graphs = library.graphs_at("HEAD~1")
    assert {path.name for path in tmp_path.iterdir()} == {"one.dot"}
    assert (tmp_path / "one.dot").read_text() == to_dot(graphs["one"])


def test_png_invokes_dot_with_format_and_output_path(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = stub_dot(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")
    out = tmp_path / "out"
    code = main(["show", "HEAD~1", "--format", "png", "--repo", str(repo), "--out", str(out),
                 "--run-command", RUN_COMMAND])
    assert code == 0
    assert log.read_text().split() == ["-Tpng", "-o", str(out / "one.png")]
    assert "digraph" in (out / "one.png").read_text()


def test_missing_dot_exits_2_before_running_scenarios(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setattr("codeflow.cli._available_renderer", lambda: None)
    marker = tmp_path / "ran"
    code = main(["show", "--format", "svg", "--repo", str(tmp_path), "--out", str(tmp_path / "out"),
                 "--run-command", f"{sys.executable} -c 'open({str(marker)!r}, \"w\")'"])
    assert code == 2
    assert "Graphviz" in capsys.readouterr().err
    assert not marker.exists()
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("output_format", ["png", "svg"])
def test_no_renderer_exits_2_with_install_hint(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], output_format: str
) -> None:
    monkeypatch.setattr("codeflow.cli._available_renderer", lambda: None)
    code = main(["show", "HEAD~1", "--format", output_format, "--repo", str(repo), "--out", str(tmp_path / "out"),
                 "--run-command", RUN_COMMAND])
    assert code == 2
    assert "codeflow[render]" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_dot_format_needs_no_renderer(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("codeflow.cli._available_renderer", lambda: None)
    code = main(["show", "HEAD~1", "--format", "dot", "--repo", str(repo), "--out", str(tmp_path),
                 "--run-command", RUN_COMMAND])
    assert code == 0
    assert (tmp_path / "one.dot").exists()


def test_html_is_the_default_format_and_needs_no_renderer(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("codeflow.cli._available_renderer", lambda: None)
    out = tmp_path / "out"
    code = main(["diff", "HEAD~1", "HEAD", "--repo", str(repo), "--out", str(out), "--run-command", RUN_COMMAND])
    assert code == 0
    assert {path.name for path in out.iterdir()} == {"one.html", "two.html"}
    show_out = tmp_path / "show"
    assert main(["show", "HEAD~1", "--repo", str(repo), "--out", str(show_out), "--run-command", RUN_COMMAND]) == 0
    assert (show_out / "one.html").read_text().startswith("<!DOCTYPE html>")


def test_open_flag_opens_each_html_file_in_the_browser(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    monkeypatch.setattr("codeflow.cli.webbrowser.open", opened.append)
    out = tmp_path / "out"
    assert main(["show", "HEAD~1", "--open", "--repo", str(repo), "--out", str(out), "--run-command", RUN_COMMAND]) == 0
    assert opened == [(out / "one.html").resolve().as_uri()]
    opened.clear()
    assert main(["show", "HEAD~1", "--repo", str(repo), "--out", str(out), "--run-command", RUN_COMMAND]) == 0
    assert opened == []


def test_pygraphviz_renders_png_and_svg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("pygraphviz")
    monkeypatch.setattr("codeflow.cli._available_renderer", lambda: "pygraphviz")
    dot_text = 'digraph { "a:f" -> "a:g"; }'
    _write_rendering(dot_text, tmp_path / "graph.png", "png")
    _write_rendering(dot_text, tmp_path / "graph.svg", "svg")
    assert (tmp_path / "graph.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert ElementTree.parse(tmp_path / "graph.svg").getroot().tag.endswith("}svg")


def test_codeflow_error_exits_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["show", "no-such-revision", "--format", "dot", "--repo", str(tmp_path), "--out", str(tmp_path / "out"),
                 "--run-command", RUN_COMMAND])
    assert code == 1
    assert capsys.readouterr().err.startswith("codeflow: ")


def test_render_failure_continues_and_exits_1(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "dot"
    script.write_text('#!/bin/sh\necho boom >&2\nexit 3\n')
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    code = main(["diff", "HEAD~1", "HEAD", "--format", "png", "--repo", str(repo), "--out", str(tmp_path / "out"),
                 "--run-command", RUN_COMMAND])
    assert code == 1
    error = capsys.readouterr().err
    assert "'one'" in error and "'two'" in error


def test_slugs_and_collisions() -> None:
    taken: set[str] = set()
    assert _unique_slug("Customer Pays: Invoice!", taken) == "customer-pays-invoice"
    collided = _unique_slug("customer pays invoice", taken)
    assert collided.startswith("customer-pays-invoice-") and len(collided) > len("customer-pays-invoice-")
    assert _unique_slug("???", taken) == "scenario"


def graph_data_in(page: str) -> dict:
    match = re.search(r'<script id="graph-data" type="application/json">(.*?)</script>', page, re.S)
    assert match is not None
    return json.loads(match.group(1))


def test_notes_are_attached_to_matching_nodes_and_unmatched_keys_reported(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    notes_file = tmp_path / "notes.json"
    notes_file.write_text(json.dumps({"shop.calc:extra": "new <b>helper</b>", "shop.calc:extrra": "typo"}))
    out = tmp_path / "out"
    code = main(["diff", "HEAD~1", "HEAD", "--notes", str(notes_file), "--repo", str(repo), "--out", str(out),
                 "--run-command", RUN_COMMAND])
    assert code == 0
    notes_by_node = {node["id"]: node.get("note") for node in graph_data_in((out / "two.html").read_text())["nodes"]}
    assert notes_by_node["shop.calc:extra"] == "new <b>helper</b>"
    assert [note for note in notes_by_node.values() if note is not None] == ["new <b>helper</b>"]
    error_lines = capsys.readouterr().err.splitlines()
    assert error_lines[-1] == "codeflow: notes matched no node in any scenario: shop.calc:extrra"
    assert sum("notes matched no node" in line for line in error_lines) == 1


@pytest.mark.parametrize(
    "content", ["{not json", "[1, 2]", '{"shop.calc:run": 3}', None], ids=["invalid-json", "array", "non-string", "missing"]
)
def test_invalid_notes_exit_1_without_running_scenarios(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str | None
) -> None:
    notes_file = tmp_path / "notes.json"
    if content is not None:
        notes_file.write_text(content)
    marker = tmp_path / "ran"
    code = main(["show", "--notes", str(notes_file), "--repo", str(tmp_path), "--out", str(tmp_path / "out"),
                 "--run-command", f"{sys.executable} -c 'open({str(marker)!r}, \"w\")'"])
    assert code == 1
    assert "notes" in capsys.readouterr().err
    assert not marker.exists()
    assert not (tmp_path / "out").exists()
