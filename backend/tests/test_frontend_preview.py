"""The picked-file preview is built from DOM nodes, never from an HTML string."""

from pathlib import Path

APP_JS = Path(__file__).resolve().parents[1] / "static" / "app.js"


def test_file_pick_preview_does_not_use_inner_html():
    source = APP_JS.read_text(encoding="utf-8")
    body = source[source.index("function handleFilePick") : source.index("// paste image/text")]
    assert "innerHTML" not in body
