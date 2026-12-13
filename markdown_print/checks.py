"""Structural and visual checks. Missing content cannot be averaged away."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from urllib.parse import unquote

import pymupdf
from bs4 import BeautifulSoup
from PIL import Image, ImageChops, ImageOps

from .assets import digest
from .document import parser
from .pdf import MANIFEST, read_bundle


def compact(text):
    return (
        "".join(unicodedata.normalize("NFKC", text).split())
        .replace("\xad", "")
        .replace("\ufe0e", "")
    )


def check_html(soup, source, result):
    fail, warn = result["failures"], result["warnings"]
    tokens = parser(bool(soup.select_one('meta[name="mdprint-html"][content="1"]'))).parse(source)
    body = soup.body
    if not body:
        raise ValueError("missing HTML body")
    if not soup.html.get("lang"):
        warn.append("Document language missing")
    if not soup.title or not soup.title.get_text(strip=True):
        warn.append("Missing document title")
    ids = [t["id"] for t in soup.select("[id]")]
    for key, count in Counter(ids).items():
        if count > 1:
            fail.append(f"Duplicate HTML id: {key}")
    ids = set(ids) | {a["name"] for a in soup.select("a[name]")}
    broken = {
        a["href"]
        for a in soup.select('a[href^="#"]')
        if a["href"] != "#" and unquote(a["href"][1:]) not in ids
    }
    for ref in sorted(broken):
        fail.append(f"Broken internal link {ref}")
    for image in soup.find_all("img"):
        if not image.get("src", "").startswith("data:image/"):
            fail.append(f"Unresolved image: {image.get('alt', '')}")
        if not image.get("alt", "").strip():
            warn.append("Image without alternative text")
    blocks = [t.content for t in tokens if t.type in {"code_block", "fence"}]
    expected = Counter(
        t.tag
        for t in tokens
        if t.type in {"heading_open", "list_item_open", "table_open", "tr_open", "blockquote_open"}
    )
    expected["pre"] = len(blocks)
    expected["img"] = sum(1 for t in tokens for c in t.children or [] if c.type == "image")
    for tag, n in expected.items():
        found = len(body.select("img:not(.equation)" if tag == "img" else tag))
        if found < n:
            fail.append(f"Expected {n} <{tag}> elements, found {found}")
    actual = [pre.get_text() for pre in body.select("pre > code")]
    for n, code in enumerate(blocks):
        if n >= len(actual) or code != actual[n]:
            fail.append(f"Code block {n + 1} changed between Markdown and HTML")
    math = [
        c.content.strip() for t in tokens for c in (t.children or [t]) if c.type.startswith("math_")
    ]
    if math != [img.get("alt") for img in soup.select("img.equation")]:
        fail.append("Equation count or source text changed")
    result["structure"] = {
        tag: len(body.find_all(tag))
        for tag in ("h1", "h2", "h3", "h4", "h5", "h6", "p", "pre", "li", "table", "img", "a")
    }
    # Read text directly from source tokens. Never use a second HTML render as ground truth.
    fragments = [
        child.content
        for t in tokens
        for child in t.children or []
        if child.type in {"text", "code_inline"} and compact(child.content)
    ]
    plain = BeautifulSoup(str(body), "html.parser")
    for tag in plain.select("nav.contents, .footnote-ref, .footnote-backref, figcaption, pre"):
        tag.decompose()
    actual = compact(plain.get_text())
    cursor = 0
    for fragment in fragments:
        token = compact(fragment)
        pos = actual.find(token, cursor)
        if pos < 0:
            fail.append(f"Missing or reordered Markdown text in HTML: {fragment[:75]!r}")
            break
        cursor = pos + len(token)
    return blocks


def code_layout(blocks, lines, result):
    """Match logical lines, checking indentation geometrically when spaces aren't extracted."""
    cursor = 0
    for n, block in enumerate(blocks, start=1):
        indents = []
        for raw in block.expandtabs(4).splitlines():
            if not raw.strip():
                continue
            target = compact(raw)
            found = False
            for pos in range(cursor, len(lines)):
                text, x, unit, page = lines[pos]
                if not target.startswith(compact(text)):
                    continue
                end = pos + 1
                matched = compact(text)
                while matched != target and end < len(lines) and target.startswith(matched):
                    matched += compact(lines[end][0])
                    end += 1
                if matched != target:
                    continue
                cursor = end
                found = True
                spaces = len(raw) - len(raw.lstrip())
                indents.append((x + unit * (len(text) - len(text.lstrip())) - spaces * unit, unit))
                if end > pos + 1:
                    result["warnings"].append(f"Code block {n} wraps on page {page}")
                break
            if not found:
                result["failures"].append(f"Code block {n} lost a line or line break: {raw[:60]!r}")
                break
        if indents:
            origins = [x for x, _ in indents]
            if max(origins) - min(origins) > 0.8 * max(u for _, u in indents):
                result["failures"].append(f"Code block {n} indentation changed in PDF")


def check_pdf(soup, doc, blocks, result):
    fail, warn = result["failures"], result["warnings"]
    result["pages"] = len(doc)
    fonts = {}
    lines, pages, links = [], [], set()
    rasters = 0
    for number, page in enumerate(doc, start=1):
        for xref, _, _, name, *_ in page.get_fonts():
            if name not in fonts:
                fonts[name] = bool(xref and doc.extract_font(xref)[3])
        for link in page.get_links():
            if link.get("uri"):
                links.add(link["uri"])
        width, height = page.rect.width, page.rect.height
        images = page.get_image_info()
        rasters += len(images)
        margin = 44 if result["engine"] == "weasyprint" else 0
        body = pymupdf.Rect(0, margin, width, height - margin)
        pix = page.get_pixmap(
            matrix=pymupdf.Matrix(0.7, 0.7), colorspace=pymupdf.csGRAY, alpha=False, clip=body
        )
        if not pix.samples or min(pix.samples) > 246:
            fail.append(f"Blank page {number}")
        page_lines = []
        overflow = any(im["bbox"][0] < -1 or im["bbox"][2] > width + 1 for im in images)
        for block in page.get_text(
            "dict",
            flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES,
            clip=pymupdf.INFINITE_RECT(),
        )["blocks"]:
            for line in block.get("lines", []):
                x, y, r, b = line["bbox"]
                text = "".join(s["text"] for s in line["spans"])
                if "\ufffd" in text or any("LastResort" in s["font"] for s in line["spans"]):
                    fail.append(f"Possible missing glyphs on page {number}: {text[:50]!r}")
                if not text.strip():
                    continue
                if x < -1 or r > width + 1 or y < -1 or b > height + 1:
                    overflow = True
                if not body.contains(pymupdf.Point(x, (y + b) / 2)):
                    continue
                page_lines.append(text)
                lines.append((text, x, (r - x) / max(1, len(text)), number))
        if overflow:
            fail.append(f"Content exceeds page {number} bounds")
        pages.append(page_lines)
    result["fonts"] = fonts
    unembedded = sorted(name for name, embedded in fonts.items() if not embedded)
    if unembedded:
        warn.append("Unembedded fonts: " + ", ".join(unembedded))
    if doc.xref_get_key(doc.pdf_catalog(), "StructTreeRoot")[0] != "xref":
        warn.append("PDF has no structure tags")
    else:
        # SVGs are vector paths, so raster counts alone miss lost diagrams.
        figures = Counter(
            doc.xref_get_key(xref, "Alt")[1]
            for xref in range(1, doc.xref_length())
            if doc.xref_get_key(xref, "S")[1] == "/Figure"
        )
        expected_alt = Counter(img["alt"] for img in soup.select("img[alt]") if img["alt"])
        for label in expected_alt - figures:
            fail.append(f"Missing PDF figure or alternative text: {label[:85]}")
    for href in {
        a["href"] for a in soup.select("a[href]") if a["href"].startswith(("http://", "https://"))
    }:
        if href.isascii() and href not in links:
            warn.append(f"PDF link missing or changed: {href}")
    raster_sources = {
        img["src"] for img in soup.select("img[src]") if not img["src"].startswith("data:image/svg")
    }
    if rasters < len(raster_sources):
        fail.append(f"Expected at least {len(raster_sources)} raster images, found {rasters}")
    code_layout(blocks, lines, result)
    # Test each text run, respecting repetitions. Bullets, page furniture and
    # table headers repeated across page breaks are allowed in the PDF.
    text = compact("".join(line[0] for line in lines))
    required = Counter(compact(s) for s in soup.body.strings if compact(s))
    missing = []
    for part, count in required.items():
        if text.count(part) < count:
            missing.append(part[:65])
    if missing:
        fail.append(f"{len(missing)} missing or changed PDF text runs: {', '.join(missing[:4])}")
    expected = Counter(compact(soup.body.get_text()))
    retained = sum((expected & Counter(text)).values())
    result["text_coverage"] = (
        round(100 * retained / sum(expected.values()), 3) if expected else None
    )
    cjk = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
    result["cjk"] = {"html": len(cjk.findall(soup.body.get_text())), "pdf": len(cjk.findall(text))}
    if retained < sum(expected.values()):
        fail.append("PDF character counts are below the HTML source")
    for heading in soup.find_all(re.compile(r"h[1-6]")):
        label = compact(heading.get_text())
        for number, page in enumerate(pages[:-1], start=1):
            if page and label and compact(page[-1]) == label:
                warn.append(f"Heading may be isolated on page {number}: {heading.get_text()[:70]}")
    for table in soup.select("table"):
        rows = [
            compact(row.get_text()) for row in table.select("tbody tr") if compact(row.get_text())
        ]
        indices = {
            i + 1 for i, p in enumerate(pages) if any(r in compact("".join(p)) for r in rows)
        }
        if len(indices) > 1:
            warn.append(f"Table spans pages {sorted(indices)}")


def inspect_build(build):
    result = {
        "file": str(build.source),
        "engine": build.meta["engine"],
        "failures": [],
        "warnings": [],
        "structure": {},
        "pages": 0,
    }
    source = build.assets.files[build.source.name]
    soup = BeautifulSoup(build.html.decode(), "html.parser")
    identity = soup.select_one('meta[name="mdprint-source"]')
    if not identity or identity.get("content") != digest(source):
        result["failures"].append("HTML does not match the Markdown source")
    blocks = check_html(soup, source.decode("utf-8-sig"), result)
    if build.pdf is not None:
        with pymupdf.open(stream=build.pdf, filetype="pdf") as doc:
            marker = doc.metadata.get("keywords", "")
            if marker != f"mdprint:{result['engine']}:{digest(build.html)}":
                result["failures"].append("PDF does not belong to this HTML build")
            if MANIFEST in doc.embfile_names() or build.meta.get("embedded"):
                meta, files = read_bundle(doc)
                if files[meta["source"]] != source or meta["html_sha256"] != digest(build.html):
                    result["failures"].append("Embedded source bundle does not match this build")
            check_pdf(soup, doc, blocks, result)
    return result


def ink_difference(a: Image.Image, b: Image.Image) -> float:
    """Normalize absolute differences by ink on either page. White margins add zero."""
    if a.size != b.size:
        return 1.0
    a, b = a.convert("RGB"), b.convert("RGB")

    def mass(im):
        return sum((i % 256) * count for i, count in enumerate(im.histogram()))

    delta = mass(ImageChops.difference(a, b))
    ink = mass(ImageOps.invert(ImageChops.darker(a, b)))
    return delta / max(ink, 1)


def compare_reference(pdf, reference, result, tolerance, dpi):
    with pymupdf.open(stream=pdf, filetype="pdf") as doc, pymupdf.open(reference) as approved:
        if len(approved) != len(doc):
            result["failures"].append(f"Page count changed from {len(approved)} to {len(doc)}")
        changes = []
        for n in range(min(len(doc), len(approved))):
            a, b = doc[n], approved[n]
            change = (
                ink_difference(a.get_pixmap(dpi=dpi).pil_image(), b.get_pixmap(dpi=dpi).pil_image())
                if a.rect == b.rect
                else 1.0
            )
            changes.append(change)
            if change > tolerance:
                result["failures"].append(
                    f"Page {n + 1} differs from reference ({change:.2%} ink change)"
                )
        result["ink_change"] = changes
