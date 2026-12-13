"""One Markdown parse per document. The token stream is also the validation input."""

from __future__ import annotations

import html
import io
import json
import re
from dataclasses import dataclass
from functools import lru_cache

from bs4 import BeautifulSoup
from markdown_it import MarkdownIt
from markdown_it.token import Token
from mdit_py_plugins.dollarmath import dollarmath_plugin
from mdit_py_plugins.dollarmath.index import math_inline_dollar
from mdit_py_plugins.footnote import footnote_plugin
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import get_lexer_by_name
from pygments.util import ClassNotFound

from .assets import Assets, data_uri, digest
from .themes import stylesheet


@dataclass(frozen=True)
class Options:
    theme: str = "classic"
    paper: str = "A4"
    lang: str = "en"
    title: str = ""
    toc: bool = False
    self_contained: bool = False
    allow_html: bool = False


@lru_cache(maxsize=128)
def equation(expr: str, display: bool, raster: bool) -> str:
    import matplotlib as mpl
    from matplotlib.font_manager import FontProperties
    from matplotlib.mathtext import math_to_image

    output = io.BytesIO()
    size = 14 if display else 11
    # Mathtext works offline and never invokes an external TeX interpreter.
    try:
        with mpl.rc_context(
            {
                "text.usetex": False,
                "svg.hashsalt": "mdprint",
                "mathtext.fontset": "stix",
                "svg.fonttype": "path",
            }
        ):
            math_to_image(
                "$" + expr + "$",
                output,
                prop=FontProperties(size=size),
                dpi=288,
                format="png" if raster else "svg",
            )
    except (ValueError, RuntimeError) as exc:
        raise ValueError(f"unsupported equation {expr!r}: {exc}") from exc
    data = output.getvalue()
    if raster:
        from PIL import Image

        with Image.open(output) as image:
            width = image.width / 4
        uri = data_uri("image/png", data)
    else:
        data = re.sub(
            rb"<metadata>.*?</metadata>|<style[^>]*>.*?</style>", b"", data, flags=re.DOTALL
        )
        width = float(re.search(rb'width="([\d.]+)pt"', data)[1])
        uri = data_uri("image/svg+xml", data)
    return (
        f'<img class="equation" src="{uri}" style="width:{width:.2f}pt" alt="{html.escape(expr)}">'
    )


class PrintMarkdown(MarkdownIt):
    def validateLink(self, url: str) -> bool:
        if not super().validateLink(url):
            raise ValueError(f"unsupported Markdown URL: {url[:80]}")
        return True


def parser(raw: bool, raster: bool = False) -> MarkdownIt:
    def math(content, options):
        return equation(content, options["display_mode"], raster)

    md = PrintMarkdown("js-default", {"html": raw})
    md.use(footnote_plugin)
    md.use(
        dollarmath_plugin,
        allow_space=False,
        allow_digits=False,
        allow_labels=False,
        allow_blank_lines=False,
        renderer=math,
    )
    inline_rule = math_inline_dollar(allow_space=False, allow_digits=False)

    def bounded_math(state, silent):
        if state.src[state.pos] != "$":
            return False
        end = state.src.find("$", state.pos + 1)
        if end == -1:
            return False
        candidate = state.src[state.pos + 1 : end]
        # Never consume a code delimiter, a line break, or currency followed by prose.
        if (
            "`" in candidate
            or "\n" in candidate
            or re.match(r"[0-9][0-9.,]*\s+[a-zA-Z]{2}", candidate)
        ):
            return False
        return inline_rule(state, silent)

    md.inline.ruler.at("math_inline", bounded_math)
    return md


def code_html(token: Token) -> str:
    code = token.content
    language = token.info.strip().split(maxsplit=1)[0] if token.info.strip() else ""
    if language:
        try:
            lexer = get_lexer_by_name(language, stripnl=False, ensurenl=False)
            highlighted = highlight(code, lexer, HtmlFormatter(nowrap=True))
            # Some lexers trim or add whitespace. Keep the original in that case.
            if BeautifulSoup("<pre>" + highlighted + "</pre>", "html.parser").get_text() == code:
                return highlighted
        except ClassNotFound:
            pass
    return html.escape(code)


def sanitize(soup):
    """Allow structural HTML, never active elements or resource-loading attributes."""
    allowed = {
        "p",
        "div",
        "span",
        "section",
        "article",
        "aside",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "ul",
        "ol",
        "li",
        "dl",
        "dt",
        "dd",
        "table",
        "thead",
        "tbody",
        "tr",
        "th",
        "td",
        "tfoot",
        "caption",
        "blockquote",
        "hr",
        "br",
        "img",
        "a",
        "figure",
        "figcaption",
        "pre",
        "code",
        "strong",
        "b",
        "i",
        "em",
        "s",
        "del",
        "ins",
        "u",
        "mark",
        "sub",
        "sup",
        "small",
        "abbr",
        "cite",
        "details",
        "summary",
        "kbd",
        "samp",
        "bdi",
        "bdo",
        "time",
    }
    for tag in list(soup.find_all(True)):
        if tag.name not in allowed:
            raise ValueError(f"unsupported HTML element: <{tag.name}>")
        for key in list(tag.attrs):
            if key not in {
                "id",
                "class",
                "lang",
                "dir",
                "title",
                "alt",
                "name",
                "colspan",
                "rowspan",
                "start",
                "width",
                "height",
                "scope",
                "role",
                "aria-label",
                "aria-hidden",
                "href",
                "src",
            }:
                del tag[key]
        if tag.has_attr("href"):
            from urllib.parse import urlsplit

            if tag.name != "a" or urlsplit(tag["href"]).scheme.lower() not in {
                "",
                "http",
                "https",
                "mailto",
                "tel",
            }:
                raise ValueError("unsupported link protocol")
        if tag.name != "img":
            tag.attrs.pop("src", None)


def add_navigation(soup, toc: bool):
    headings = soup.find_all(re.compile("^h[1-6]$"))
    used = {t["id"] for t in soup.select("[id]")}
    nav = soup.new_tag("nav", attrs={"class": "contents", "aria-label": "Contents"})
    nav.append(soup.new_tag("strong"))
    nav.strong.string = "Contents"
    items = soup.new_tag("ol")
    nav.append(items)
    for h in headings:
        label = h.get_text(strip=False)
        slug = re.sub(r"[^\w\s-]", "", label.lower()).strip()
        slug = re.sub(r"\s+", "-", slug) or "section"
        if not h.get("id"):
            identifier, count = slug, 0
            while identifier in used:
                count += 1
                identifier = f"{slug}-{count}"
            h["id"] = identifier
            used.add(identifier)
        if (h is headings[0] and h.name == "h1") or h.name in {"h5", "h6"}:
            continue
        li = soup.new_tag("li", attrs={"class": f"level-{h.name[1]}"})
        link = soup.new_tag("a", href="#" + h["id"])
        link.string = label
        li.append(link)
        items.append(li)
    if toc and items.contents:
        if headings[0].name == "h1":
            headings[0].insert_after(nav)
        else:
            soup.insert(0, nav)


@dataclass
class Document:
    title: str
    body: str
    custom: str
    options: Options
    source_hash: str
    local_hashes: dict[str, str]

    def html(self, fallback: bool = False) -> str:
        o = self.options
        css = stylesheet(o.theme, o.paper, o.self_contained, fallback) + "\n" + self.custom
        if "</style" in css.lower():
            raise ValueError("invalid closing style tag in CSS")
        policy = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'"
        return f"""<!doctype html>
<html lang="{html.escape(o.lang)}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{policy}">
<meta name="mdprint-source" content="{self.source_hash}">
<meta name="mdprint-assets" content="{html.escape(json.dumps(self.local_hashes, sort_keys=True))}">
<meta name="mdprint-html" content="{int(o.allow_html)}">
<title>{html.escape(self.title)}</title>
<style>{css}</style>
</head>
<body>{self.body}</body>
</html>
"""


def build(
    source: str,
    name: str,
    options: Options,
    assets: Assets,
    custom: str,
    source_hash: str,
    fallback: bool = False,
) -> Document:
    md = parser(options.allow_html, fallback)
    env = {}
    tokens = md.parse(source, env)
    soup = BeautifulSoup(md.renderer.render(tokens, md.options, env), "html.parser")
    if options.allow_html:
        sanitize(soup)
    for image in soup.find_all("img"):
        image["src"] = assets.resource(image.get("src", ""), assets.root)
        if image.parent.name == "p" and len(image.parent.contents) == 1 and image.get("title"):
            figure = image.parent
            figure.name = "figure"
            caption = soup.new_tag("figcaption")
            caption.string = image["title"]
            figure.append(caption)
    blocks = [t for t in tokens if t.type in {"code_block", "fence"}]
    for pre, token in zip(soup.select("pre > code"), blocks):
        if pre.get_text() != token.content:
            continue
        pre.parent["class"] = ["code"]
        if not fallback:
            pre.clear()
            pre.extend(
                BeautifulSoup(
                    "<pre>" + code_html(token) + "</pre>", "html.parser"
                ).pre.contents.copy()
            )
    title = options.title or (soup.h1.get_text(" ", strip=True) if soup.h1 else name)
    add_navigation(soup, options.toc)
    for backlink in soup.select("a.footnote-backref"):
        backlink.string = "Back"
        backlink["aria-label"] = "Back to footnote reference"
    for th in soup.select("thead th"):
        th["scope"] = "col"
    local = {}
    for path in assets.paths:
        key = assets.key(path)
        checksum = digest(assets.files[key])
        if path.is_relative_to(assets.root) and checksum != source_hash:
            local[key] = checksum
    return Document(title, str(soup), custom, options, source_hash, local)
