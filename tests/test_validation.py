import json
import os
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

from markdown_print.assets import digest
from markdown_print.checks import ink_difference, inspect_build
from markdown_print.cli import main
from markdown_print.document import Options
from markdown_print.pdf import FORMAT, extract, read_bundle
from markdown_print.pipeline import generate
from markdown_print.validation import main as validate

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def test_recover_source_and_assets(tmp_path):
    src = EXAMPLES / "field-notes.md"
    css = EXAMPLES / "field-notes.css"
    build = generate(src, Options(self_contained=True, toc=True), css=css, embed=True)
    assert b"data:font/ttf;base64," in build.html
    assert not inspect_build(build)["failures"]
    pdf = tmp_path / "test.pdf"
    pdf.write_bytes(build.pdf)
    out = tmp_path / "new"
    assert extract(pdf, out).read_bytes() == src.read_bytes()
    for name in ("reach.svg", "field-notes.css"):
        assert (out / name).read_bytes() == (EXAMPLES / name).read_bytes()
    with pytest.raises(FileExistsError):
        extract(pdf, out)
    assert json.loads((out / "manifest.json").read_text())["sha256"][src.name] == digest(
        src.read_bytes()
    )


@pytest.mark.parametrize("name", ["../x", "/x", "C:/x", "a\\..\\x", "ok.md"])
def test_bundle_rejects_bad_names_and_checksum(name):
    with pymupdf.open() as doc:
        doc.new_page()
        doc.embfile_add(name, b"changed")
        doc.embfile_add(
            "manifest.json",
            json.dumps(
                {"source": name, "format": FORMAT, "sha256": {name: digest(b"original")}}
            ).encode(),
        )
        with pytest.raises(ValueError):
            read_bundle(doc)


def test_failed_checks_preserve_outputs(tmp_path):
    src = tmp_path / "doc.md"
    src.write_text("[Missing](#absent)")
    path = src.with_suffix(".pdf")
    path.write_bytes(b"old")
    assert main([str(src), "--check", "--overwrite"]) == 1
    assert path.read_bytes() == b"old"
    assert not src.with_suffix(".html").exists()
    assert validate([str(src)]) == 1


def test_stale_pair_and_exact_paths(tmp_path):
    src = tmp_path / "doc.md"
    src.write_text("old")
    assert validate([str(src)]) == 0
    report = tmp_path / "report.json"
    src.write_text("new")
    os.utime(src.with_suffix(".html"), (10, 10))
    assert validate([str(src), "--no-render"]) == 1
    assert validate([str(src), "--json", str(report)]) == 0
    record = json.loads(report.read_text())["results"][0]
    html = Path(record["outputs"]["html"])
    assert html != src.with_suffix(".html") and "new" in html.read_text()
    assert validate([str(src), "--no-render", "--stem", str(html.with_suffix(""))]) == 0
    html.write_text(html.read_text().replace("new", "wrong"))
    assert validate([str(src), "--no-render", "--stem", str(html.with_suffix(""))]) == 1


def test_mixed_pair_and_missing_file(tmp_path):
    src = tmp_path / "doc.md"
    assert validate([str(src)]) == 1
    src.write_text("# Now it exists")
    assert validate([str(src), "--no-render"]) == 1
    assert validate([str(src)]) == 0
    src.with_suffix(".pdf").write_bytes(generate(src, Options(theme="minimal")).pdf)
    assert validate([str(src), "--no-render"]) == 1


def test_blank_is_not_similar(tmp_path):
    blank = Image.new("RGB", (640, 800), "white")
    ink = blank.copy()
    ink.putpixel((10, 20), (0, 0, 0))
    assert ink_difference(ink, blank) == 1
    assert ink_difference(ink, ink) == 0
    src = tmp_path / "doc.md"
    src.write_text("one line")
    assert validate([str(src)]) == 0
    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(tmp_path / "blank.pdf")
    args = [str(src), "--no-render", "--reference"]
    assert validate(args + [str(src.with_suffix(".pdf"))]) == 0
    assert validate(args + [str(tmp_path / "blank.pdf")]) == 1


def test_actual_blank_and_hidden_content(tmp_path):
    src = tmp_path / "doc.md"
    src.write_text("secret")
    css = tmp_path / "hide.css"
    css.write_text("body { display:none }")
    failures = inspect_build(generate(src, css=css))["failures"]
    assert any("Blank" in f for f in failures)
    assert any("text runs" in f for f in failures)


def test_lost_indentation_and_corruption(tmp_path):
    src = tmp_path / "doc.md"
    src.write_text("~~~python\nif True:\n    print(1)\n~~~")
    css = tmp_path / "bad.css"
    css.write_text("pre {white-space: normal}")
    build = generate(src, css=css)
    assert any("Code block" in f for f in inspect_build(build)["failures"])
    build.html = build.html.replace(b"print", b"other")
    assert any("Markdown and HTML" in f for f in inspect_build(build)["failures"])


def test_multipage_table(tmp_path):
    src = tmp_path / "large.md"
    src.write_text("|Entry|Amount|\n|---|---|\n" + "".join(f"|ITEM-{i}|{i}|\n" for i in range(90)))
    build = generate(src)
    result = inspect_build(build)
    assert result["pages"] > 1
    assert not result["failures"]
    assert any("Table spans" in w for w in result["warnings"])
    with pymupdf.open(stream=build.pdf, filetype="pdf") as pdf:
        assert all("Entry" in p.get_text() for p in pdf)


def test_stale_asset(tmp_path):
    src = tmp_path / "doc.md"
    src.write_text("![Square](shape.png)")
    img = tmp_path / "shape.png"
    Image.new("RGB", (30, 30), "red").save(img)
    assert validate([str(src)]) == 0
    Image.new("RGB", (30, 30), "blue").save(img)
    assert validate([str(src), "--no-render"]) == 1


def test_hidden_vector_figure(tmp_path):
    src = tmp_path / "doc.md"
    src.write_text("Visible paragraph\n\n![Drawing](picture.svg)")
    (tmp_path / "picture.svg").write_bytes((EXAMPLES / "reach.svg").read_bytes())
    css = tmp_path / "hide.css"
    css.write_text("img {display:none}")
    assert any(
        "PDF figure" in failure for failure in inspect_build(generate(src, css=css))["failures"]
    )


def test_pdf_without_attachments(tmp_path):
    src = tmp_path / "doc.md"
    src.write_text("original")
    with pymupdf.open(stream=generate(src).pdf, filetype="pdf") as doc:
        assert not doc.embfile_names()


def test_unicode_source_and_image_names(tmp_path):
    source = tmp_path / "café-春.md"
    image = tmp_path / "測定 1.png"
    Image.new("RGB", (30, 30), "blue").save(image)
    source.write_bytes("# Café\n\n![Readings](<測定 1.png>)\r\n".encode())
    pdf = tmp_path / "output.pdf"
    pdf.write_bytes(generate(source, embed=True).pdf)
    recovered = extract(pdf, tmp_path / "recovered")
    assert recovered.name == source.name
    assert recovered.read_bytes() == source.read_bytes()
    assert (recovered.parent / image.name).read_bytes() == image.read_bytes()
