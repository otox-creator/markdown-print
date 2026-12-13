"""Structural and visual checks. Missing content cannot be averaged away."""

from __future__ import annotations

import io
import re
import unicodedata
from collections import Counter
from contextlib import closing
from urllib.parse import unquote

import pypdfium2 as pdfium
from bs4 import BeautifulSoup
from PIL import Image, ImageChops, ImageOps
from pypdf import PdfReader

from .assets import digest
from .document import parser
from .pdf import MANIFEST, build_marker, read_bundle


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
                indents.append((x - spaces * unit, unit))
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


def figure_labels(doc):
    """Read only reachable structure children. Parent links point back up the tree."""
    pending = [doc.root_object["/StructTreeRoot"]]
    seen = set()
    while pending:
        node = pending.pop()
        if hasattr(node, "get_object"):
            node = node.get_object()
        if not isinstance(node, (list, dict)) or id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, list):
            pending.extend(node)
        else:
            if node.get("/S") == "/Figure":
                yield str(node.get("/Alt", ""))
            if "/K" in node:
                pending.append(node["/K"])


def line_origin(textpage, obj, text):
    """Find the first printed character even when PDFium collapses leading spaces."""
    matrix = obj.get_matrix()
    # Monospace fallback if the font has no usable character boxes.
    unit = 0.6 * obj.get_font_size() * abs(matrix.a)
    padding = len(text) - len(text.lstrip())
    origin = matrix.e + padding * unit
    if padding:
        start = textpage.get_index(matrix.e + unit / 2, matrix.f, 0.5, 0.5)
        if start is not None and start + padding < textpage.count_chars():
            idx = start + padding
            if textpage.get_text_range(idx, 1) == text[padding]:
                left, _, right, _ = textpage.get_charbox(idx, loose=True)
                if right > left:
                    origin, unit = left, right - left
    return origin, unit


def page_content(page, number, result):
    width, height = page.get_size()
    margin = 44 if result["engine"] == "weasyprint" else 0
    fail = result["failures"]
    with closing(page.render(scale=0.7, crop=(0, margin, 0, margin), grayscale=True)) as bitmap:
        if bitmap.to_pil().getextrema()[0] > 246:
            fail.append(f"Blank page {number}")
    rasters = 0
    overflow = False
    baseline = None
    lines = []
    kinds = [pdfium.raw.FPDF_PAGEOBJ_IMAGE, pdfium.raw.FPDF_PAGEOBJ_TEXT]
    with closing(page.get_textpage()) as textpage:
        for obj in page.get_objects(filter=kinds, textpage=textpage):
            x, y, right, top = obj.get_bounds()
            if x < -1 or right > width + 1 or y < -1 or top > height + 1:
                overflow = True
            if obj.type == pdfium.raw.FPDF_PAGEOBJ_IMAGE:
                rasters += 1
                continue
            font = obj.get_font()
            name = font.get_base_name()
            result["fonts"][name] = font.is_embedded
            text = obj.extract()
            if "\ufffd" in text or "LastResort" in name:
                fail.append(f"Possible missing glyphs on page {number}: {text[:50]!r}")
            if not text.strip() or not margin <= (y + top) / 2 <= height - margin:
                continue
            # Syntax highlighting splits a single code line into many coloured objects.
            current = obj.get_matrix().f
            if baseline is not None and abs(current - baseline) < 0.5:
                previous, origin, unit, _ = lines[-1]
                lines[-1] = (previous + text, origin, unit, number)
            else:
                baseline = current
                origin, unit = line_origin(textpage, obj, text)
                lines.append((text.lstrip(), origin, unit, number))
    if overflow:
        fail.append(f"Content exceeds page {number} bounds")
    return lines, rasters


def check_pdf(soup, doc, pdf, blocks, result):
    fail, warn = result["failures"], result["warnings"]
    fonts = result["fonts"] = {}
    lines, pages, links = [], [], set()
    rasters = 0
    with pdfium.PdfDocument(pdf) as rendered:
        result["pages"] = len(rendered)
        for number, page in enumerate(rendered, start=1):
            with closing(page):
                page_lines, count = page_content(page, number, result)
            lines.extend(page_lines)
            pages.append([line[0] for line in page_lines])
            rasters += count
    for page in doc.pages:
        for ref in page.annotations or []:
            link = ref.get_object()
            if "/A" in link and "/URI" in link["/A"]:
                links.add(link["/A"]["/URI"])
    unembedded = sorted(name for name, embedded in fonts.items() if not embedded)
    if unembedded:
        warn.append("Unembedded fonts: " + ", ".join(unembedded))
    if "/StructTreeRoot" not in doc.root_object:
        warn.append("PDF has no structure tags")
    else:
        # SVGs are vector paths, so raster counts alone miss lost diagrams.
        figures = Counter(figure_labels(doc))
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
    # Only use unambiguous anchors. Running titles, repeated paragraphs and
    # multi-column layouts make general reading order inference unreliable.
    previous = -1
    for paragraph in soup.select("p"):
        label = compact(paragraph.get_text())
        if len(label) < 8 or text.count(label) != 1:
            continue
        position = text.find(label)
        if position < previous:
            warn.append(f"PDF paragraph order may have changed near {paragraph.get_text()[:70]!r}")
            break
        previous = position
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
        with PdfReader(io.BytesIO(build.pdf)) as doc:
            marker = build_marker(doc)
            if marker != f"mdprint:{result['engine']}:{digest(build.html)}":
                result["failures"].append("PDF does not belong to this HTML build")
            if build.meta.get("embedded") or any(a.name == MANIFEST for a in doc.attachment_list):
                meta, files = read_bundle(doc)
                if files[meta["source"]] != source or meta["html_sha256"] != digest(build.html):
                    result["failures"].append("Embedded source bundle does not match this build")
            check_pdf(soup, doc, build.pdf, blocks, result)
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


def render_page(doc, index, dpi):
    with closing(doc[index]) as page, closing(page.render(scale=dpi / 72)) as bitmap:
        return page.get_size(), bitmap.to_pil().copy()


def compare_reference(pdf, reference, result, tolerance, dpi):
    with pdfium.PdfDocument(pdf) as doc, pdfium.PdfDocument(reference) as approved:
        if len(approved) != len(doc):
            result["failures"].append(f"Page count changed from {len(approved)} to {len(doc)}")
        changes = []
        for n in range(min(len(doc), len(approved))):
            size_a, a = render_page(doc, n, dpi)
            size_b, b = render_page(approved, n, dpi)
            change = ink_difference(a, b) if size_a == size_b else 1.0
            changes.append(change)
            if change > tolerance:
                result["failures"].append(
                    f"Page {n + 1} differs from reference ({change:.2%} ink change)"
                )
        result["ink_change"] = changes
