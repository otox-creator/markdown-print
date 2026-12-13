"""Themes share print layout and screen defaults. User CSS is applied last."""

from functools import lru_cache
from pathlib import Path

from pygments.formatters import HtmlFormatter

from .assets import data_uri

THEMES = {
    # accent, rule, background tint, body family, size, additional styles
    "classic": (
        "#173f60",
        "#c5d3df",
        "#f2f6f9",
        "serif",
        "11pt",
        "h1 { border-bottom: 1.5pt solid #173f60; padding-bottom: .32em; }",
    ),
    "technical": (
        "#095a60",
        "#c5d9d9",
        "#f0f7f6",
        "sans",
        "10pt",
        (
            "h2 { border-bottom: 1px solid #aac8c7; padding-bottom: .24em; }"
            "pre { border-left: 2.5pt solid #095a60; }"
        ),
    ),
    "report": (
        "#153b59",
        "#c9d6db",
        "#eef3f6",
        "sans",
        "10.5pt",
        (
            "h1 { border-top: 4pt solid #ae5835; padding-top: .48em; font-size: 2.65em; }"
            "h3 { color: #954529; } th { color: white; background: #153b59; }"
        ),
    ),
    "minimal": (
        "#222222",
        "#dddddd",
        "#f7f7f7",
        "sans",
        "11pt",
        (
            "h1 { font-weight: 400; font-size: 2.65em; }"
            "blockquote { background: transparent; border-left: 1px solid #999; }"
        ),
    ),
    "print": (
        "#000000",
        "#999999",
        "#ffffff",
        "serif",
        "10pt",
        (
            "body { line-height: 1.35; } * { color: black !important; background: none !important; }"
            "th { border-top: 1px solid black; border-bottom: 1px solid black; }"
        ),
    ),
}
PAPERS = ("A4", "A5", "Letter", "Legal")


@lru_cache(maxsize=1)
def embedded_fonts() -> str:
    # Licensed fonts included with Matplotlib. Carry their notices in the document.
    import matplotlib

    root = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
    rules = ["/*" + (root / "LICENSE_DEJAVU").read_text(encoding="utf-8") + "*/"]
    for family, basename in (
        ("Serif", "DejaVuSerif"),
        ("Sans", "DejaVuSans"),
        ("Mono", "DejaVuSansMono"),
    ):
        for bold in (False, True):
            for italic in (False, True):
                suffix = "Bold" if bold else ""
                if italic:
                    suffix += "Italic" if family == "Serif" else "Oblique"
                filename = basename + ("-" + suffix if suffix else "") + ".ttf"
                url = data_uri("font/ttf", (root / filename).read_bytes())
                rules.append(
                    f'@font-face {{ font-family: "MP {family}"; src: url("{url}"); '
                    f"font-weight: {700 if bold else 400}; "
                    f"font-style: {'italic' if italic else 'normal'}; }}"
                )
    return "\n".join(rules)


def stylesheet(theme: str, paper: str, portable: bool, fallback: bool) -> str:
    accent, line, wash, family, size, extra = THEMES[theme]
    serif = 'Georgia, "Times New Roman", "Songti SC", serif'
    sans = '"Helvetica Neue", Arial, "PingFang SC", sans-serif'
    mono = "Menlo, Consolas, monospace"
    fonts = ""
    if portable and not fallback:
        fonts = embedded_fonts()
        serif, sans, mono = '"MP Serif", serif', '"MP Sans", sans-serif', '"MP Mono", monospace'
    if fallback:
        # xhtml2pdf collapses indentation with pre-wrap, and has no margin box support.
        return f"""
        @page {{ size: {paper}; margin: 20mm 18mm; }}
        body {{ font-family: {"Times-Roman" if family == "serif" else "Helvetica"};
                font-size: {size}; line-height: 1.45; }}
        h1,h2,h3,h4,a {{ color: {accent}; font-family: Helvetica; }}
        pre, code {{ font-family: Courier; background-color: {wash}; font-size: 9pt; }}
        pre {{ white-space: pre; padding: 8px; }}
        th,td {{ border: 1px solid {line}; padding: 4pt; text-align: left; }}
        th {{ background-color: {wash}; }}
        .math.block {{ text-align: center; }}
        """
    base = Path(__file__).with_name("page.css").read_text(encoding="utf-8")
    values = {
        "PAPER": paper,
        "ACCENT": accent,
        "LINE": line,
        "WASH": wash,
        "INK": "#232a30",
        "BODY": serif if family == "serif" else sans,
        "MONO": mono,
        "SANS": sans,
        "SIZE": size,
    }
    for key, value in values.items():
        base = base.replace(key, value)
    return "\n".join(
        (fonts, base, HtmlFormatter(style="friendly").get_style_defs("pre.code"), extra)
    )
