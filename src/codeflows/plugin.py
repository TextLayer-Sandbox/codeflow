"""Pytest plugin that records one call graph per golden scenario.

Inert unless `--codeflows-out DIR` is passed. Then only golden scenarios run,
and each writes `<slug>-<hash>.json` into DIR when its teardown finishes.
"""

import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from codeflows.recorder import CallRecorder, SourceRoots
from codeflows.sdk import SCENARIO_ATTRIBUTE

RECORDING_FORMAT_VERSION = 2


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("codeflows")
    group.addoption(
        "--codeflows-out",
        dest="codeflows_out",
        default=None,
        metavar="DIR",
        help="Run only golden scenarios and write one call-graph recording per scenario into DIR.",
    )
    group.addoption(
        "--codeflows-source-root",
        dest="codeflows_source_roots",
        action="append",
        default=[],
        metavar="PATH",
        help="Directory counted as repo code (repeatable, relative to rootdir). "
        "Default: <rootdir>/src if it exists, else rootdir without test and virtualenv folders.",
    )


def pytest_configure(config: pytest.Config) -> None:
    out_dir = config.getoption("codeflows_out")
    if out_dir:
        config.pluginmanager.register(
            ScenarioRecordingPlugin(config, Path(out_dir)), "codeflows-scenario-recording"
        )


def scenario_name(item: pytest.Item) -> str | None:
    function = getattr(item, "function", None)
    return getattr(function, SCENARIO_ATTRIBUTE, None)


def recording_file_name(scenario: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", scenario.lower()).strip("-") or "scenario"
    digest = hashlib.sha256(scenario.encode()).hexdigest()[:8]
    return f"{slug}-{digest}.json"


def outcome_from_reports(reports: dict[str, pytest.TestReport]) -> str:
    """Collapse the setup, call and teardown reports of one test into one outcome."""
    setup, call, teardown = reports.get("setup"), reports.get("call"), reports.get("teardown")
    if setup is not None and setup.failed:
        return "error"
    if setup is not None and setup.skipped:
        return "skipped"
    if call is not None and call.failed:
        return "failed"
    if call is not None and call.skipped:
        return "skipped"
    if teardown is not None and teardown.failed:
        return "error"
    return "passed"


def write_json_atomically(path: Path, data: dict[str, Any]) -> None:
    with tempfile.NamedTemporaryFile(
        "w", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False, encoding="utf-8"
    ) as temporary:
        json.dump(data, temporary, indent=2)
        temporary.flush()
        os.fsync(temporary.fileno())
    os.replace(temporary.name, path)


class ScenarioRecordingPlugin:
    """Selects golden scenarios, records their calls and writes their recordings."""

    def __init__(self, config: pytest.Config, out_dir: Path) -> None:
        self._out_dir = out_dir
        self._source_roots = SourceRoots.resolve(
            Path(config.rootpath), config.getoption("codeflows_source_roots")
        )
        self._scenario_names: dict[str, str] = {}
        self._recorders: dict[str, CallRecorder] = {}
        self._reports: dict[str, dict[str, pytest.TestReport]] = {}

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(
        self, session: pytest.Session, config: pytest.Config, items: list[pytest.Item]
    ) -> None:
        scenario_items: dict[str, str] = {}
        selected = []
        deselected = []
        for item in items:
            name = scenario_name(item)
            if name is None:
                deselected.append(item)
                continue
            if name in scenario_items:
                raise pytest.UsageError(
                    f"codeflows: duplicate golden scenario name {name!r} on "
                    f"{scenario_items[name]} and {item.nodeid}"
                )
            scenario_items[name] = item.nodeid
            self._scenario_names[item.nodeid] = name
            selected.append(item)
        if deselected:
            config.hook.pytest_deselected(items=deselected)
        items[:] = selected
        self._out_dir.mkdir(parents=True, exist_ok=True)

    @pytest.hookimpl(hookwrapper=True)
    def pytest_pyfunc_call(self, pyfuncitem: pytest.Function) -> Any:
        if scenario_name(pyfuncitem) is None:
            yield
            return
        recorder = CallRecorder(pyfuncitem.function.__code__, self._source_roots)
        self._recorders[pyfuncitem.nodeid] = recorder
        previous_profile = sys.getprofile()
        sys.setprofile(recorder)
        try:
            yield
        finally:
            sys.setprofile(previous_profile)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.nodeid not in self._scenario_names:
            return
        reports = self._reports.setdefault(report.nodeid, {})
        reports[report.when] = report
        if report.when == "teardown":
            self._write_recording(report.nodeid, reports)

    def _write_recording(self, nodeid: str, reports: dict[str, pytest.TestReport]) -> None:
        recorder = self._recorders.pop(nodeid, None)
        del self._reports[nodeid]
        scenario = self._scenario_names[nodeid]
        recording_error = recorder.error if recorder is not None else None
        if recorder is not None and not recorder.root_seen and recording_error is None:
            recording_error = "the scenario test function was never observed running"
        edges = recorder.edges if recorder is not None else {}
        locations = recorder.locations if recorder is not None else {}
        generated_nodes = recorder.generated_nodes if recorder is not None else {}
        recording = {
            "version": RECORDING_FORMAT_VERSION,
            "scenario": scenario,
            "outcome": outcome_from_reports(reports),
            "recording_error": recording_error,
            "edges": [[caller, callee, count] for (caller, callee), count in sorted(edges.items())],
            "locations": {name: list(location) for name, location in sorted(locations.items())},
            "generated_nodes": dict(sorted(generated_nodes.items())),
        }
        write_json_atomically(self._out_dir / recording_file_name(scenario), recording)
