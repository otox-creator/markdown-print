import io
from pathlib import Path
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup
from PIL import Image
from pypdf import PdfReader

from markdown_print.checks import inspect_build
from markdown_print.cli import main
from markdown_print.document import Options
from markdown_print.pipeline import generate
from markdown_print.themes import THEMES

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def write(tmp_path, text):
    src = tmp_path / "report.md"
    src.write_text(text, encoding="utf-8")
    return src


def test_math_never_rewrites_literals(tmp_path):
    text = "Tickets cost $5 or $10. Try CODEecho $HOME $PATHCODE and $E=mc^2$.\n\n"
    text += "~~~sh\necho $HOME $PATH\n~~~\n\n" + r"\$50 and \$70" + "\n"
    text = text.replace("CODE", chr(96))
    build = generate(write(tmp_path, text))
    soup = BeautifulSoup(build.html, "html.parser")
    assert "Tickets cost $5 or $10." in soup.get_text()
    assert "$50 and $70" in soup.get_text()
    assert soup.code.string == "echo $HOME $PATH"
    assert soup.pre.get_text() == "echo $HOME $PATH\n"
    assert soup.select_one(".math img")["alt"] == "E=mc^2"
    assert not inspect_build(build)["failures"]


def test_unsupported_math_reports_error(tmp_path):
    with pytest.raises(ValueError, match="unsupported equation"):
        generate(write(tmp_path, r"$\nonexistent{x}$"), engine="html")


def test_navigation_and_footnotes(tmp_path):
    text = "~~~sh\n# misleading\n~~~\n# Actual *title*\n\n## Café\n\n## Café\n\n[link](#café)[^1]\n\n[^1]: end"
    build = generate(write(tmp_path, text), Options(toc=True, lang="fr"))
    soup = BeautifulSoup(build.html.decode(), "html.parser")
    assert soup.title.text == "Actual title"
    assert soup.html["lang"] == "fr"
    assert [h["id"] for h in soup.select("h2")] == ["café", "café-1"]
    assert len(soup.select("nav a")) == 2
    assert soup.select_one(".footnotes")
    assert not inspect_build(build)["failures"]


@pytest.mark.parametrize("theme", THEMES)
def test_themes(theme):
    build = generate(EXAMPLES / "lorem-ipsum.md", Options(theme=theme, paper="Letter", toc=True))
    result = inspect_build(build)
    assert not result["failures"], result
    with PdfReader(io.BytesIO(build.pdf)) as doc:
        assert float(doc.pages[0].mediabox.width) == pytest.approx(612, abs=0.1)
        assert doc.outline[0].title.startswith("Lorem Ipsum")
    assert b'class="c1"' in build.html


def test_local_resources_and_css(tmp_path):
    src = write(tmp_path, '# Title\n\n![blue](blue%20box.png "Sample")')
    Image.new("RGB", (30, 18), "blue").save(tmp_path / "blue box.png")
    sub = tmp_path / "styles"
    sub.mkdir()
    Image.new("RGB", (16, 16), "red").save(sub / "red.png")
    css = sub / "style.css"
    css.write_text("h1 {color:red} .icon {background:url('red.png')}")
    build = generate(src, css=css, embed=True)
    assert build.html.count(b"data:image/png;base64,") == 2
    assert b"<figcaption>Sample</figcaption>" in build.html
    assert "styles/red.png" in build.meta["sha256"]
    assert not inspect_build(build)["failures"]


@pytest.mark.parametrize(
    "url",
    ["missing.png", "https://example.com/image.jpg", "file:///tmp/other.png", "../outside.jpg"],
)
def test_blocked_resource(tmp_path, url):
    with pytest.raises(ValueError):
        generate(write(tmp_path, f"![test]({url})"), engine="html")


def test_external_files_and_symlinks(tmp_path):
    Image.new("RGB", (30, 20), "red").save(tmp_path / "asset.png")
    sub = tmp_path / "src"
    sub.mkdir()
    (sub / "other.png").symlink_to(tmp_path / "asset.png")
    src = write(sub, "![test](other.png)")
    with pytest.raises(ValueError, match="outside"):
        generate(src, engine="html")
    assert b"data:image/png" in generate(src, engine="html", outside=True).html


def test_raw_html(tmp_path):
    src = write(tmp_path, "<script>bad()</script>")
    assert b"&lt;script&gt;" in generate(src, engine="html").html
    with pytest.raises(ValueError, match="unsupported HTML"):
        generate(src, Options(allow_html=True), engine="html")
    src = write(tmp_path, '<a id="notes"></a>\n\n[notes](#notes)')
    assert not inspect_build(generate(src, Options(allow_html=True)))["failures"]


def test_fallback():
    pytest.importorskip("xhtml2pdf")
    result = inspect_build(generate(EXAMPLES / "lorem-ipsum.md", engine="xhtml2pdf"))
    assert not result["failures"], result
    assert any("Unembedded" in w for w in result["warnings"])


def test_open_and_cli(tmp_path):
    src = write(tmp_path, "# Test")
    out = tmp_path / "custom.html"
    with patch("markdown_print.cli.open_document") as show:
        assert main([str(src), "-o", str(out), "--open", "--check"]) == 0
        show.assert_called_once_with(out)
    assert not src.with_suffix(".pdf").exists()
    assert main([str(src), "-o", str(out), "--fail-if-exists"]) == 1
    src.write_text("# Updated")
    assert main([str(src), "-o", str(out), "--overwrite"]) == 0
    assert "Updated" in out.read_text()


def test_shared_suffix(tmp_path):
    src = write(tmp_path, "# New")
    src.with_suffix(".pdf").write_bytes(b"old")
    assert main([str(src), "--manifest"]) == 0
    assert src.with_suffix(".pdf").read_bytes() == b"old"
    [new] = tmp_path.glob("report-????.pdf")
    assert new.with_suffix(".html").exists()
    assert new.with_suffix(".manifest.json").exists()


def test_watch_updates_same_pair(tmp_path):
    src = write(tmp_path, "first")

    def modify(delay):
        if delay == 0.5:
            if src.read_text() == "second":
                raise KeyboardInterrupt
            src.write_text("second")

    with patch("markdown_print.cli.time.sleep", side_effect=modify):
        assert main([str(src), "--html-only", "--watch"]) == 130
    assert "second" in src.with_suffix(".html").read_text()
    assert len(list(tmp_path.glob("*.html"))) == 1
