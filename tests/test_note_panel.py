"""Browser test: a node's optional note is shown as literal text in the details panel after a click."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from codeflow import CodeGraph, NodeInfo, to_html

PUPPETEER = Path(os.environ.get("PUPPETEER_PATH", ""))
CLICK_SCRIPT = Path(__file__).parent / "note_click.js"
NOTE = "see <b>x</b> for a long explanation that should wrap normally"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None or not os.environ.get("PUPPETEER_PATH") or not PUPPETEER.exists(), reason="node and puppeteer are required"
)


def page_with_note(note: str | None) -> str:
    info = NodeInfo(name="app:solo", kind="function", parent="app", file=None, start_line=None, end_line=None, fingerprint="f")
    html = to_html(CodeGraph("s", {}, {"app:solo": info}, "passed"), end_revision="HEAD")
    if note is None:
        return html
    match = re.search(r'(<script id="graph-data" type="application/json">)(.*?)(</script>)', html, re.S)
    assert match is not None
    data = json.loads(match.group(2))
    data["nodes"][0]["note"] = note
    payload = json.dumps(data).replace("<", "\\u003c")
    return html[: match.start(2)] + payload + html[match.end(2) :]


def click_node(tmp_path: Path, note: str | None) -> dict:
    page = tmp_path / "page.html"
    page.write_text(page_with_note(note), encoding="utf-8")
    result = subprocess.run(
        ["node", str(CLICK_SCRIPT), str(page), str(PUPPETEER)], capture_output=True, text=True, check=True, timeout=60
    )
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_note_is_shown_as_literal_text(tmp_path: Path) -> None:
    result = click_node(tmp_path, NOTE)
    assert result == {"visible": True, "noteText": NOTE, "boldCount": 0}


def test_node_without_a_note_has_no_note_element(tmp_path: Path) -> None:
    result = click_node(tmp_path, None)
    assert result["visible"] is True
    assert result["noteText"] is None
