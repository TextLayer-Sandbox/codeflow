"""Tests for the embeddable viewer parts, the standalone page's exact output and the package's public exports."""

from pathlib import Path

import codeflow
from codeflow import view
from test_html import make_diff

GOLDEN_PAGE = Path(__file__).parent / "golden" / "to_html_diff.html"


def test_standalone_page_matches_the_golden_page_byte_for_byte() -> None:
    expected = GOLDEN_PAGE.read_bytes()
    assert codeflow.to_html(make_diff(), "HEAD~1", "HEAD").encode("utf-8") == expected


def test_scripts_cannot_close_their_script_element() -> None:
    assert len(view.scripts()) == 4
    assert all("</script" not in script.lower() for script in view.scripts())


def test_styles_cannot_close_their_style_element() -> None:
    assert view.styles().strip()
    assert "</style" not in view.styles().lower()


def test_body_has_the_markup_and_no_script_or_data_element() -> None:
    assert 'id="cy"' in view.body()
    assert "<script" not in view.body().lower()


def test_viewer_reads_its_data_from_the_embedding_id_before_the_standalone_id() -> None:
    viewer_script = view.scripts()[-1]
    assert viewer_script.index("heimdall-view-data") < viewer_script.index("graph-data")


def test_version_and_new_exports() -> None:
    assert isinstance(codeflow.__version__, str) and codeflow.__version__
    assert callable(codeflow.build_code_graph) and callable(codeflow.graph_view_data)
    assert codeflow.CodeGraph and codeflow.ScenarioDiff
