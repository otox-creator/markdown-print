#!/usr/bin/env python3
"""mdprint — render a Markdown file to HTML and PDF.

Usage:
    python mdprint.py FILE.md                   # HTML + PDF next to the input
    python mdprint.py FILE.md --html-only       # HTML only
    python mdprint.py FILE.md --pdf-only        # PDF only
    python mdprint.py FILE.md --out-dir out/    # write outputs elsewhere
    python mdprint.py FILE.md --css style.css   # override the default styling

Outputs are never overwritten. If the target file name is already taken, a
4-character random token is appended before the extension, e.g.
    notes.html  ->  notes-k3f9.html   (and notes-k3f9.pdf for the PDF)
Both outputs of a run share the same name, so the pair stays together.

Dependencies (see requirements.txt):
    markdown-it-py — Markdown -> HTML (CommonMark/GFM-compliant)
    weasyprint     — HTML -> PDF (primary engine; needs the 'pango' system library,
                     e.g. `brew install pango` on macOS)
    xhtml2pdf      — optional fallback HTML -> PDF (pure Python, less CSS support)
"""

from __future__ import annotations

import argparse
import html as html_lib
import re
import secrets
import string
import sys
from pathlib import Path

DEFAULT_CSS = """\
@page {
  size: A4;
  margin: 20mm 18mm;
}

body {
  font-family: Georgia, "Times New Roman", "Songti SC", "Hiragino Sans GB",
               "Heiti SC", "PingFang SC", serif;
  font-size: 11pt;
  line-height: 1.55;
  color: #1a1a1a;
}

h1, h2, h3, h4 {
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  color: #123a5c;
  line-height: 1.25;
  margin: 1.2em 0 0.5em;
  page-break-after: avoid;
}

h1 { font-size: 20pt; border-bottom: 2px solid #123a5c; padding-bottom: 6px; }
h2 { font-size: 15pt; border-bottom: 1px solid #c9d6e0; padding-bottom: 4px; }
h3 { font-size: 12.5pt; }

strong { color: #000; }

hr { border: none; border-top: 1px solid #999; margin: 1.5em 0; }

p { margin: 0.5em 0 0.9em; }

ul, ol { margin: 0.4em 0 1em; padding-left: 1.4em; }
li { margin: 0.25em 0; }

blockquote {
  margin: 0.8em 0;
  padding: 4px 14px;
  border-left: 4px solid #bcd;
  color: #333;
  background: #f7f9fb;
}

code, pre {
  font-family: "SF Mono", Menlo, Consolas, monospace;
  font-size: 9.5pt;
  background: #f4f4f4;
  border-radius: 3px;
}

code { padding: 1px 4px; }
pre { padding: 10px; white-space: pre-wrap; word-wrap: break-word; }

table { border-collapse: collapse; width: 100%; margin: 0.8em 0; }
th, td { border: 1px solid #bbb; padding: 6px 10px; font-size: 10pt; text-align: left; }
th { background: #eef2f5; }

.math-inline { font-style: italic; white-space: nowrap; }
.math-block {
  text-align: center;
  margin: 1em 0;
  font-style: italic;
}
"""

# ---------------------------------------------------------------------------
# Minimal LaTeX-ish math handling: $...$ / $$...$$ -> HTML <sup>/<sub>.
# (A full math engine can come later; this covers the common cases.)
# ---------------------------------------------------------------------------

_SUP = re.compile(r"\^\{([^{}]+)\}|\^([A-Za-z0-9+\-])")
_SUB = re.compile(r"_\{([^{}]+)\}|_([A-Za-z0-9+\-])")
_INLINE_MATH = re.compile(r"\$([^$\n]+?)\$")
_BLOCK_MATH = re.compile(r"\$\$([^$]+?)\$\$")


def _render_math_expr(expr: str) -> str:
    """Escape then convert ^{...} / _{...} into <sup>/<sub> tags."""
    out = html_lib.escape(expr)
    out = _SUP.sub(lambda m: f"<sup>{m.group(1) or m.group(2)}</sup>", out)
    out = _SUB.sub(lambda m: f"<sub>{m.group(1) or m.group(2)}</sub>", out)
    return out


def preprocess_math(text: str) -> str:
    """Replace $$...$$ and $...$ spans with styled HTML."""
    text = _BLOCK_MATH.sub(
        lambda m: f'<div class="math-block">{_render_math_expr(m.group(1).strip())}</div>',
        text,
    )
    text = _INLINE_MATH.sub(
        lambda m: f'<span class="math-inline">{_render_math_expr(m.group(1).strip())}</span>',
        text,
    )
    return text


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def build_html(md_text: str, title: str, css_text: str) -> str:
    # markdown-it-py: CommonMark/GFM-compliant (tables, list-interruption,
    # spaced fence info strings like "```ts config-catalog", raw HTML anchors).
    from markdown_it import MarkdownIt

    md = MarkdownIt("js-default", {"html": True})
    body = md.render(preprocess_math(md_text))
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{html_lib.escape(title)}</title>
<style>{css_text}</style>
</head>
<body>
{body}
</body>
</html>
"""


def render_pdf(html_doc: str, out_pdf: Path, css_text: str) -> str:
    """Render HTML to PDF; returns the name of the engine used."""
    # Primary: WeasyPrint (best fidelity). Requires the pango system library.
    try:
        from weasyprint import CSS, HTML

        HTML(string=html_doc).write_pdf(str(out_pdf), stylesheets=[CSS(string=css_text)])
        return "weasyprint"
    except Exception as weasy_err:  # noqa: BLE001 - fall back for any failure
        sys.stderr.write(f"note: WeasyPrint failed ({weasy_err}); trying xhtml2pdf...\n")

    # Fallback: xhtml2pdf (pure Python; degraded CSS support).
    try:
        from xhtml2pdf import pisa

        with open(out_pdf, "wb") as fh:
            status = pisa.CreatePDF(html_doc, dest=fh)
        if status.err:
            raise RuntimeError(f"xhtml2pdf reported errors (status={status.err})")
        return "xhtml2pdf"
    except ImportError:
        raise RuntimeError(
            "No PDF engine available. Install pango (`brew install pango` on macOS) "
            "for WeasyPrint, or run `pip install xhtml2pdf` for the fallback engine."
        ) from None


# ---------------------------------------------------------------------------
# Non-destructive output naming
# ---------------------------------------------------------------------------

# Lowercase letters + digits only: macOS's default filesystem is
# case-insensitive, so mixing case would only invite confusion.
_TOKEN_ALPHABET = string.ascii_lowercase + string.digits
TOKEN_LENGTH = 4
_MAX_RENAME_ATTEMPTS = 100


def random_token() -> str:
    """A 4-character alphanumeric token, e.g. 'k3f9'."""
    return "".join(secrets.choice(_TOKEN_ALPHABET) for _ in range(TOKEN_LENGTH))


def allocate_output_stem(out_dir: Path, stem: str, suffixes: list[str]) -> tuple[str, list[str]]:
    """Pick a base name that collides with nothing in `out_dir`.

    Returns (stem_to_use, list_of_clashing_names). When none of
    `out_dir / stem+suffix` exists the stem is returned unchanged, so a fresh
    render keeps its plain name. Otherwise a random token is appended to the
    stem and shared by every requested suffix, keeping the .html/.pdf pair
    under one name.
    """

    def clashes(candidate: str) -> list[str]:
        return [f"{candidate}{sfx}" for sfx in suffixes if (out_dir / f"{candidate}{sfx}").exists()]

    taken = clashes(stem)
    if not taken:
        return stem, []

    for _ in range(_MAX_RENAME_ATTEMPTS):
        candidate = f"{stem}-{random_token()}"
        if not clashes(candidate):
            return candidate, taken

    raise RuntimeError(
        f"could not find a free output name for '{stem}' in '{out_dir}' "
        f"after {_MAX_RENAME_ATTEMPTS} attempts"
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="mdprint",
        description="Render a Markdown file to HTML and/or PDF.",
    )
    p.add_argument("input", type=Path, help="path to the Markdown file")
    p.add_argument("--out-dir", type=Path, default=None,
                   help="directory for the outputs (default: same directory as the input)")
    p.add_argument("--css", type=Path, default=None,
                   help="custom CSS file (defaults to the built-in style)")
    p.add_argument("--title", default=None,
                   help="document title (default: first heading, else the file name)")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--html-only", action="store_true", help="render HTML only")
    group.add_argument("--pdf-only", action="store_true", help="render PDF only")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    src: Path = args.input

    if not src.is_file():
        sys.stderr.write(f"error: no such file: {src}\n")
        return 2

    try:
        md_text = src.read_text(encoding="utf-8")
    except PermissionError:
        sys.stderr.write(
            f"error: cannot read '{src}' (Operation not permitted)\n"
            "  macOS is blocking access to this folder (typically Desktop, Documents or\n"
            "  Downloads). Grant the terminal app access under\n"
            "    System Settings > Privacy & Security > Files and Folders\n"
            "  or copy the markdown file into a folder this terminal may read and run again.\n"
        )
        return 1

    css_text = args.css.read_text(encoding="utf-8") if args.css else DEFAULT_CSS

    title = args.title
    if not title:
        first_heading = re.search(r"^#\s+(.+)$", md_text, flags=re.MULTILINE)
        title = first_heading.group(1).strip() if first_heading else src.stem

    out_dir = args.out_dir if args.out_dir else src.parent
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except PermissionError:
        sys.stderr.write(
            f"error: cannot create output directory '{out_dir}' (Operation not permitted)\n"
            "  macOS is blocking writes to this folder. Pick a writable output folder\n"
            "  with --out-dir, or move the markdown file elsewhere.\n"
        )
        return 1
    # Never overwrite: if a target name is taken, append a random token to a
    # shared stem so both outputs move together.
    suffixes = [sfx for sfx, wanted in ((".html", not args.pdf_only),
                                        (".pdf", not args.html_only)) if wanted]
    try:
        out_stem, clashing = allocate_output_stem(out_dir, src.stem, suffixes)
    except RuntimeError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1
    if clashing:
        new_names = ", ".join(f"{out_stem}{sfx}" for sfx in suffixes)
        verb = "exist" if len(clashing) > 1 else "exists"
        print(f"note: {', '.join(clashing)} already {verb} -> writing {new_names}")

    html_path = out_dir / f"{out_stem}.html"
    pdf_path = out_dir / f"{out_stem}.pdf"

    html_doc = build_html(md_text, title, css_text)

    if not args.pdf_only:
        try:
            html_path.write_text(html_doc, encoding="utf-8")
        except PermissionError:
            sys.stderr.write(
                f"error: cannot write '{html_path}' (Operation not permitted)\n"
                "  macOS is blocking writes to this folder — move the markdown file into\n"
                "  the project (e.g. the examples/ folder) or use --out-dir.\n"
            )
            return 1
        print(f"wrote {html_path}")

    if not args.html_only:
        try:
            engine = render_pdf(html_doc, pdf_path, css_text)
        except PermissionError:
            sys.stderr.write(
                f"error: cannot write '{pdf_path}' (Operation not permitted)\n"
                "  macOS is blocking writes to this folder — move the markdown file into\n"
                "  the project (e.g. the examples/ folder) or use --out-dir.\n"
            )
            return 1
        except RuntimeError as exc:
            sys.stderr.write(f"error: {exc}\n")
            return 1
        print(f"wrote {pdf_path} (via {engine})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
