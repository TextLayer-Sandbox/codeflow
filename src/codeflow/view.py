"""The interactive call-graph viewer as separate parts (scripts, styles, markup) for embedding in a page.

The viewer reads its graph data as JSON from a `<script type="application/json">`
element whose id is `heimdall-view-data`, or `graph-data` when that element is absent.
"""

from pathlib import Path

_STATIC_DIR = Path(__file__).parent / "static"
_SCRIPT_FILES = ("cytoscape.min.js", "dagre.min.js", "cytoscape-dagre.js", "viewer.js")
_STYLE_CLOSE = "</style>\n"


def scripts() -> tuple[str, ...]:
    """The viewer's JavaScript sources in load order, safe to inline in a `<script>` element."""
    return tuple(_read_script(file_name) for file_name in _SCRIPT_FILES)


def styles() -> str:
    """The viewer's CSS, without the surrounding `<style>` element."""
    markup = _read_markup()
    return markup[len("<style>\n") : markup.index(_STYLE_CLOSE)]


def body() -> str:
    """The viewer's HTML markup, without the data element or any script elements."""
    markup = _read_markup()
    return markup[markup.index(_STYLE_CLOSE) + len(_STYLE_CLOSE) :].rstrip("\n")


def _read_markup() -> str:
    return (_STATIC_DIR / "viewer.html").read_text(encoding="utf-8")


def _read_script(file_name: str) -> str:
    return (_STATIC_DIR / file_name).read_text(encoding="utf-8").replace("</script", "<\\/script")
