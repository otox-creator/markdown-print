#!/usr/bin/env python3
"""validate.py — check mdprint's HTML/PDF outputs: fidelity, design, similarity.

Comparisons performed (all reported as percentages):
  * HTML text  vs PDF text        -> content fidelity: did every character and
                                     word survive the HTML -> PDF step?
  * HTML in WebKit vs PDF pages   -> visual/design fidelity (pixel-level)

Plus integrity/design heuristics: heading/list structure, raw-markdown leakage,
link & fragment integrity, embedded fonts (incl. CJK fonts and "LastResort"
glyph-fallback = tofu indicator), and CJK character accounting.

The HTML is rendered with Playwright's bundled headless WebKit (Safari's
engine), installed by validate.sh. (A 'gecko' engine is still supported for
machines with a working Playwright Firefox, but is off by default.)

Usage:
    python validate.py                      # every .md in examples/ (the default)
    python validate.py FILE.md [FILE2.md]   # validate specific files
    python validate.py --engine webkit --width 1240 --dpi 96
    python validate.py --json report.json --min-score 85

Dependencies (requirements-validate.txt): pymupdf, pillow, beautifulsoup4, playwright.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

MDSCRIPT = Path(__file__).resolve().with_name("mdprint.py")
EXAMPLES = Path(__file__).resolve().parent / "examples"

WEIGHTS = {"fidelity": 0.40, "html_pdf": 0.30, "browser": 0.30}
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
FONT_CJK_RE = re.compile(
    r"(heiti|songti|pingfang|hiragino|noto|kaiti|fangsong|ming|gothic|mincho|"
    r"yahei|simsun|simhei|cjk|ukai|uming)",
    re.IGNORECASE,
)

LEAKAGE_PATTERNS = [
    ("bold (**)", re.compile(r"\*\*")),
    ("heading (##)", re.compile(r"^#{1,6}\s", re.MULTILINE)),
    ("link ([text](url))", re.compile(r"\[[^\]\n]+\]\([^)\n]*\)")),
    ("list (-/*)", re.compile(r"^\s*[-*+]\s", re.MULTILINE)),
]

# Tokenizer robust to renderer whitespace artifacts: latin/digit runs stay
# whole, every other character (CJK, punctuation, superscripts/subscripts)
# becomes its own token, so "（ 1 ）" and "（1）" compare equal.
TOKEN_RE = re.compile(r"[A-Za-z]+|[0-9]+|[^\sA-Za-z0-9]")


# ---------------------------------------------------------------------------
# text helpers
# ---------------------------------------------------------------------------

def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def char_trigrams(text: str) -> Counter:
    text = normalize_text(text)
    return Counter(text[i : i + 3] for i in range(len(text) - 2))


def dice(counter_a: Counter, counter_b: Counter) -> float:
    inter = sum((counter_a & counter_b).values())
    total = sum(counter_a.values()) + sum(counter_b.values())
    return 2.0 * inter / total if total else 1.0


def count_cjk(text: str) -> int:
    return len(CJK_RE.findall(text))


def token_recall(html_text: str, pdf_text: str, top: int = 8):
    """Fraction of HTML tokens present in the PDF text, plus missing samples."""
    html_tokens = Counter(TOKEN_RE.findall(html_text))
    pdf_tokens = Counter(TOKEN_RE.findall(pdf_text))
    total = sum(html_tokens.values())
    if not total:
        return 1.0, 0, [], 0
    deficit = {tok: cnt - pdf_tokens[tok] for tok, cnt in html_tokens.items()
               if cnt > pdf_tokens[tok]}
    missing_count = sum(deficit.values())
    recall = (total - missing_count) / total
    samples = sorted(deficit.items(), key=lambda kv: (-kv[1], kv[0]))[:top]
    extra = sum(c for t, c in pdf_tokens.items() if t not in html_tokens)
    return recall, missing_count, samples, extra


# ---------------------------------------------------------------------------
# extraction
# ---------------------------------------------------------------------------

def extract_html_text(html_path: Path) -> str:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html_path.read_text(encoding="utf-8"), "html.parser")
    body = soup.body or soup
    return body.get_text(" ")


def extract_pdf_text(pdf_path: Path) -> str:
    import pymupdf

    doc = pymupdf.open(str(pdf_path))
    return "\n".join(page.get_text("text") for page in doc)


def html_structure(html_path: Path) -> dict:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html_path.read_text(encoding="utf-8"), "html.parser")
    counts = {f"h{i}": len(soup.find_all(f"h{i}")) for i in range(1, 7)}
    counts.update({
        "p": len(soup.find_all("p")),
        "li": len(soup.find_all("li")),
        "table": len(soup.find_all("table")),
        "pre": len(soup.find_all("pre")),
        "blockquote": len(soup.find_all("blockquote")),
        "img": len(soup.find_all("img")),
        "a": len(soup.find_all("a")),
    })
    return counts


def design_checks(html_path: Path, pdf_path: Path, pdf_text: str,
                  md_source: str) -> dict:
    from bs4 import BeautifulSoup

    html_text = html_path.read_text(encoding="utf-8")
    soup = BeautifulSoup(html_text, "html.parser")
    body_text = soup.get_text(" ")

    # raw-markdown leakage OUTSIDE code blocks (code content is literal by design)
    soup_no_code = BeautifulSoup(html_text, "html.parser")
    for tag in soup_no_code.find_all(["pre", "code"]):
        tag.decompose()
    body_no_code = soup_no_code.get_text(" ")
    leakage = [(name, len(rx.findall(body_no_code)))
               for name, rx in LEAKAGE_PATTERNS]
    leakage = [(name, n) for name, n in leakage if n]

    # links & fragment targets
    links = soup.find_all("a", href=True)
    ids = {tag.get("id") for tag in soup.find_all(attrs={"id": True})}
    ids |= {a.get("name") for a in soup.find_all("a", attrs={"name": True})
            if a.get("name")}
    fragments = [a["href"] for a in links if a["href"].startswith("#")]
    broken = sorted({f[1:] for f in fragments if f[1:] not in ids})[:6]

    # pdf fonts / tofu signals
    import pymupdf

    doc = pymupdf.open(str(pdf_path))
    fonts: set[str] = set()
    lastresort_pages = 0
    lastresort_chars: Counter = Counter()
    for page in doc:
        page_fonts = [f[3] for f in page.get_fonts()]
        for name in page_fonts:
            fonts.add(re.sub(r"^[A-Z0-9]{6}\+", "", name))  # strip subset prefix
        if any("LastResort" in f for f in page_fonts):
            lastresort_pages += 1
            for block in page.get_text("rawdict")["blocks"]:
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        if "LastResort" in span["font"]:
                            for ch in span.get("chars", []):
                                lastresort_chars[ch["c"]] += 1
    cjk_fonts = sorted(f for f in fonts if FONT_CJK_RE.search(f))
    non_cjk = sorted(fonts - set(cjk_fonts))

    # do source lists render as <li>? (sane_lists requires a blank line before)
    md_lists = count_md_list_lines(md_source)
    li_count = len(soup.find_all("li"))
    lists_unrendered = md_lists > 0 and li_count == 0

    # fenced code blocks: python-markdown can't parse info strings with spaces
    # (e.g. "```ts config-catalog"), so those fences fall through to inline
    # code and get mangled. Count openings in source vs <pre> blocks rendered.
    md_fences = count_open_fences(md_source)
    pre_count = len(soup.find_all("pre"))
    fences_lost = max(0, md_fences - pre_count)

    # system CJK font availability (informational; nothing is installed)
    sys_cjk = None
    try:
        out = subprocess.run(["fc-list", ":lang=zh"], capture_output=True, text=True, timeout=10)
        sys_cjk = len([l for l in out.stdout.splitlines() if l.strip()])
    except (FileNotFoundError, subprocess.SubprocessError):
        pass

    return {
        "structure": html_structure(html_path),
        "leakage": leakage,
        "links": len(links),
        "broken_fragments": broken,
        "fonts_used": sorted(fonts),
        "cjk_fonts_embedded": cjk_fonts,
        "non_cjk_fonts": non_cjk,
        "cjk_in_pdf": count_cjk(pdf_text),
        "lastresort_pages": lastresort_pages,
        "lastresort_chars": lastresort_chars.most_common(12),
        "md_list_lines": md_lists,
        "lists_unrendered": lists_unrendered,
        "md_fences": md_fences,
        "pre_rendered": pre_count,
        "fences_lost": fences_lost,
        "system_cjk_fonts": sys_cjk,
    }


def count_md_list_lines(md_text: str) -> int:
    """Approximate count of bullet/ordered list lines outside fenced code."""
    count = 0
    in_fence = False
    for line in md_text.splitlines():
        if re.match(r"^\s*(```|~~~)", line):
            in_fence = not in_fence
            continue
        if not in_fence and re.match(r"^\s*(?:[-*+]|\d+[.)])\s", line):
            count += 1
    return count


def count_open_fences(md_text: str) -> int:
    """Count opening fenced-code lines (backticks/tildes followed by content)."""
    return len(re.findall(r"^ {0,3}(?:`{3,}|~{3,})\S.*$", md_text, re.MULTILINE))


# ---------------------------------------------------------------------------
# rendering support (mdprint) & screenshots
# ---------------------------------------------------------------------------

def ensure_outputs(md_path: Path, no_render: bool) -> tuple[Path, Path, float | None]:
    html_path = md_path.with_suffix(".html")
    pdf_path = md_path.with_suffix(".pdf")
    render_time = None

    stale = (not html_path.is_file() or not pdf_path.is_file()
             or html_path.stat().st_mtime < md_path.stat().st_mtime
             or pdf_path.stat().st_mtime < md_path.stat().st_mtime)
    if stale and not no_render:
        t0 = time.monotonic()
        proc = subprocess.run(
            [sys.executable, str(MDSCRIPT), str(md_path)],
            capture_output=True, text=True,
        )
        render_time = time.monotonic() - t0
        if proc.returncode != 0:
            raise RuntimeError(f"mdprint failed:\n{proc.stderr[-2000:]}")
    return html_path, pdf_path, render_time


def capture_screenshots(html_path: Path, engines: list[str], work_dir: Path,
                        width: int) -> dict[str, Path]:
    """Full-page screenshots of the HTML in each engine (Playwright)."""
    from playwright.sync_api import sync_playwright

    shots: dict[str, Path] = {}
    with sync_playwright() as p:
        for engine in engines:
            launcher = p.firefox if engine == "gecko" else p.webkit
            browser = launcher.launch(timeout=40_000)
            try:
                page = browser.new_page(viewport={"width": width, "height": 900})
                page.goto(html_path.resolve().as_uri(), wait_until="load", timeout=20_000)
                page.wait_for_timeout(300)  # settle fonts/layout
                out = work_dir / f"{html_path.stem}.{engine}.png"
                page.screenshot(path=str(out), full_page=True, timeout=30_000)
                shots[engine] = out
            finally:
                browser.close()
    return shots


def probe_engines(wanted: list[str]) -> list[str]:
    """Return the subset of engines that actually launch (fast, no hanging)."""
    from playwright.sync_api import sync_playwright

    available: list[str] = []
    with sync_playwright() as p:
        for engine in wanted:
            launcher = p.firefox if engine == "gecko" else p.webkit
            try:
                browser = launcher.launch(timeout=40_000)
                browser.close()
                available.append(engine)
            except Exception as exc:  # noqa: BLE001
                print(f"  ⚠ engine '{engine}' unavailable: {type(exc).__name__}: {str(exc)[:110]}")
    return available


def pdf_page_images(pdf_path: Path, work_dir: Path, dpi: int) -> list[Path]:
    import pymupdf

    doc = pymupdf.open(str(pdf_path))
    zoom = dpi / 72.0
    out: list[Path] = []
    for i, page in enumerate(doc):
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        path = work_dir / f"{pdf_path.stem}.page{i + 1:03d}.png"
        pix.save(str(path))
        out.append(path)
    return out


def stack_images(paths: list[Path], out_path: Path) -> Path:
    from PIL import Image

    imgs = [Image.open(p).convert("RGB") for p in paths]
    width = max(i.width for i in imgs)
    height = sum(i.height for i in imgs)
    canvas = Image.new("RGB", (width, height), (255, 255, 255))
    y = 0
    for im in imgs:
        canvas.paste(im, (0, y))
        y += im.height
    canvas.save(out_path)
    return out_path


def pixel_similarity(a: Path, b: Path, width: int = 600) -> float:
    """Mean-abs-diff similarity of two images, scaled to a common canvas."""
    from PIL import Image, ImageChops, ImageStat

    im_a = Image.open(a).convert("RGB").resize(
        (width, max(1, int(Image.open(a).height * width / Image.open(a).width))),
        Image.LANCZOS,
    )
    im_b = Image.open(b).convert("RGB").resize(
        (width, max(1, int(Image.open(b).height * width / Image.open(b).width))),
        Image.LANCZOS,
    )
    height = max(im_a.height, im_b.height)
    canvas_a = Image.new("RGB", (width, height), (255, 255, 255))
    canvas_b = Image.new("RGB", (width, height), (255, 255, 255))
    canvas_a.paste(im_a, (0, 0))
    canvas_b.paste(im_b, (0, 0))
    diff = ImageChops.difference(canvas_a, canvas_b)
    stat = ImageStat.Stat(diff)
    mean = sum(stat.mean) / 3.0
    return max(0.0, 1.0 - mean / 255.0) * 100.0


# ---------------------------------------------------------------------------
# scoring
# ---------------------------------------------------------------------------

def overall_score(fidelity: float | None, html_pdf: float | None,
                  browser: float | None) -> tuple[float, dict]:
    parts = [("fidelity", fidelity, WEIGHTS["fidelity"]),
             ("html_pdf", html_pdf, WEIGHTS["html_pdf"]),
             ("browser", browser, WEIGHTS["browser"])]
    avail = [(name, val, w) for name, val, w in parts if val is not None]
    total_w = sum(w for _, _, w in avail)
    score = sum(val * w for _, val, w in avail) / total_w if avail else 0.0
    used = {name: val for name, val, w in avail}
    return score, used


# ---------------------------------------------------------------------------
# report formatting
# ---------------------------------------------------------------------------

def fmt_pct(value: float | None, width: int = 6) -> str:
    return f"{value:5.1f}%" if value is not None else "   n/a "


def format_report(res: dict) -> str:
    f = res["fidelity"]
    vis = res["visual"]
    d = res["design"]
    cjk = res["cjk"]
    lines = []
    lines.append("=" * 78)
    lines.append(f"file: {res['file']}")
    lines.append(
        f"  sources      : md {res['sizes']['md']:>8,} B · html {res['sizes']['html']:>8,} B"
        f" · pdf {res['sizes']['pdf']:>8,} B ({res['pages']} pages)"
    )
    if res["render_time"] is not None:
        lines.append(f"  rendered in  : {res['render_time']:.2f} s (mdprint/weasyprint)")
    else:
        lines.append(f"  rendered in  : n/a (outputs already fresh)")

    lines.append(f"  ── TEXT FIDELITY ─{'─' * 44}")
    lines.append(
        f"  html text     : {res['html_chars']:>8,} chars · {cjk['html']:>5,} CJK"
        f"   | pdf text: {res['pdf_chars']:>8,} chars · {cjk['pdf']:>5,} CJK"
    )
    if cjk["md"]:
        lines.append(f"  cjk in source : {cjk['md']:,}  -> html {cjk['html']:,}  -> pdf {cjk['pdf']:,}")
    lines.append(f"  char similarity (3-gram): {fmt_pct(f['char_dice'])}")
    lines.append(f"  token recall            : {fmt_pct(f['token_recall'])}"
                 f"   ({f['missing_count']} tokens missing"
                 f"{f', {f['extra_count']} extra in pdf' if f['extra_count'] else ''})")
    for tok, cnt in f["missing_samples"]:
        shown = tok if len(tok) <= 40 else tok[:37] + "..."
        lines.append(f"      - missing ×{cnt}: {shown}")

    lines.append(f"  ── VISUAL ─{'─' * 56}")
    for eng in ("gecko", "webkit"):
        if eng in vis:
            lines.append(f"  {eng:>6} vs pdf : {fmt_pct(vis[eng])}")
    if vis.get("browser") is not None:
        pairs = vis.get("browser_pairs", {})
        detail = "  ".join(f"{a}↔{b} {v:.1f}%" for (a, b), v in pairs.items())
        lines.append(f"  browser consistency    : {fmt_pct(vis['browser'])}   ({detail})")
    lines.append(f"  html↔pdf (visual)      : {fmt_pct(vis['html_pdf'])}"
                 f"   (mean over engines used: {', '.join(vis['engines']) or 'none'})")

    lines.append(f"  ── DESIGN / INTEGRITY ─{'─' * 44}")
    st = d["structure"]
    lines.append(f"  structure     : h1={st['h1']} h2={st['h2']} h3={st['h3']} h4={st['h4']} "
                 f"p={st['p']} li={st['li']} pre={st['pre']} table={st['table']}")
    lines.append(f"  links         : {d['links']} total"
                 + (f" · broken fragments: {', '.join('#' + b for b in d['broken_fragments']) or 'none'}"
                    if d["links"] else ""))
    if d["leakage"]:
        leak = "  ".join(f"{name} ×{n}" for name, n in d["leakage"])
        lines.append(f"  ⚠ raw markdown leaking (outside code blocks): {leak}")
    else:
        lines.append("  markdown      : no raw syntax leakage")
    if d["lists_unrendered"]:
        lines.append(f"  ⚠ {d['md_list_lines']} list line(s) in source but 0 rendered <li> —"
                     f" lists not parsed (blank line before list required by sane_lists)")
    if d["fences_lost"]:
        lines.append(f"  ⚠ {d['fences_lost']} of {d['md_fences']} fenced code blocks not rendered"
                     f" as <pre> — info strings with spaces (e.g. '```ts config-catalog')"
                     f" aren't supported by python-markdown (GFM renders them fine)")
    lines.append(f"  pdf fonts     : {len(d['fonts_used'])} embedded")
    if d["cjk_fonts_embedded"]:
        lines.append(f"    cjk-capable : {', '.join(d['cjk_fonts_embedded'])}")
    elif d["cjk_in_pdf"]:
        lines.append(f"    ⚠ {d['cjk_in_pdf']} CJK chars in text but no CJK-capable font embedded!")
    if d["system_cjk_fonts"] is not None:
        lines.append(f"  system cjk    : {d['system_cjk_fonts']} fonts available (fc-list :lang=zh)")
    if d["lastresort_pages"]:
        chars = "  ".join(f"{c}×{n}" for c, n in d["lastresort_chars"][:8])
        lines.append(f"  ⚠ LastResort (tofu) glyphs on {d['lastresort_pages']} page(s): {chars}")

    lines.append(f"  ── OVERALL ─{'─' * 56}")
    used = res["overall_used"]
    weights_note = "  ".join(f"{k}={v:.0f}%" for k, v in used.items())
    lines.append(f"  similarity score: {res['overall']:5.1f}%   (components: {weights_note})")
    for w in res["warnings"]:
        lines.append(f"  ⚠ {w}")
    lines.append("=" * 78)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# per-file validation
# ---------------------------------------------------------------------------

def validate_one(md_path: Path, args: argparse.Namespace) -> dict:
    work = args.work_dir / md_path.stem
    work.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []

    html_path, pdf_path, render_time = ensure_outputs(md_path, args.no_render)

    sizes = {
        "md": md_path.stat().st_size,
        "html": html_path.stat().st_size,
        "pdf": pdf_path.stat().st_size,
    }

    # --- text fidelity -----------------------------------------------------
    html_text = extract_html_text(html_path)
    pdf_text = extract_pdf_text(pdf_path)
    md_source = md_path.read_text(encoding="utf-8")

    char_dice = dice(char_trigrams(html_text), char_trigrams(pdf_text)) * 100.0
    recall, missing_count, missing_samples, extra_count = token_recall(html_text, pdf_text)
    fidelity = 0.6 * char_dice + 0.4 * recall * 100.0

    # --- screenshots -------------------------------------------------------
    engines = []
    shots: dict[str, Path] = {}
    for engine in args.engine:
        try:
            shot = capture_screenshots(html_path, [engine], work, args.width)
            shots[engine] = shot[engine]
            engines.append(engine)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"engine '{engine}' unavailable ({exc.__class__.__name__}: {str(exc)[:120]})")

    pdf_pages = pdf_page_images(pdf_path, work, args.dpi)
    pdf_stack = stack_images(pdf_pages, work / f"{pdf_path.stem}.stacked.png")

    visual: dict = {"engines": engines}
    html_pdf_scores = []
    for engine in engines:
        score = pixel_similarity(shots[engine], pdf_stack)
        visual[engine] = score
        html_pdf_scores.append(score)
    visual["html_pdf"] = statistics.mean(html_pdf_scores) if html_pdf_scores else None

    browser = None
    pairs: dict = {}
    if len(engines) >= 2:
        pair_scores = []
        for i in range(len(engines)):
            for j in range(i + 1, len(engines)):
                a, b = engines[i], engines[j]
                v = pixel_similarity(shots[a], shots[b])
                pairs[(a, b)] = v
                pair_scores.append(v)
        browser = statistics.mean(pair_scores)
    visual["browser"] = browser
    visual["browser_pairs"] = pairs

    # --- design / integrity -------------------------------------------------
    design = design_checks(html_path, pdf_path, pdf_text, md_source)

    overall, used = overall_score(fidelity, visual["html_pdf"], browser)

    return {
        "file": str(md_path),
        "pages": len(pdf_pages),
        "render_time": render_time,
        "sizes": sizes,
        "html_chars": len(html_text),
        "pdf_chars": len(pdf_text),
        "cjk": {"md": count_cjk(md_source), "html": count_cjk(html_text),
                "pdf": count_cjk(pdf_text)},
        "fidelity": {
            "char_dice": char_dice,
            "token_recall": recall * 100.0,
            "missing_count": missing_count,
            "missing_samples": missing_samples,
            "extra_count": extra_count,
            "fidelity": fidelity,
        },
        "visual": visual,
        "design": design,
        "overall": overall,
        "overall_used": used,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="validate",
        description="Validate mdprint outputs: fidelity, design, and similarity.",
    )
    p.add_argument("inputs", nargs="*", type=Path, help="markdown files to validate")
    p.add_argument("--all", action="store_true",
                   help="validate every .md in ./examples/ (default when no inputs given)")
    p.add_argument("--engine", nargs="+", default=["webkit"],
                   choices=["webkit", "gecko"], help="rendering engines to use "
                   "(default: webkit; 'gecko' needs a working Playwright Firefox)")
    p.add_argument("--no-render", action="store_true",
                   help="fail if html/pdf outputs are missing or stale (no mdprint run)")
    p.add_argument("--json", type=Path, default=None, help="write machine-readable report")
    p.add_argument("--min-score", type=float, default=0.0,
                   help="exit non-zero if any file's similarity score is below this %%")
    p.add_argument("--width", type=int, default=1240, help="screenshot width in CSS px")
    p.add_argument("--dpi", type=int, default=96, help="PDF page raster DPI")
    p.add_argument("--work-dir", type=Path, default=Path(".validate-cache"),
                   help="cache dir for screenshots (gitignored)")
    p.add_argument("--browsers-dir", type=Path, default=None,
                   help="Playwright engines dir (default: repo .pw-browsers if present, "
                        "else $PLAYWRIGHT_BROWSERS_PATH)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    # point Playwright at the in-repo engines unless told otherwise
    if args.browsers_dir:
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(args.browsers_dir)
    elif not os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        in_repo = Path(__file__).resolve().parent / ".pw-browsers"
        if in_repo.is_dir():
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(in_repo)

    inputs: list[Path] = []
    if args.inputs:
        inputs = [Path(i) for i in args.inputs]
    else:
        inputs = sorted(EXAMPLES.glob("*.md")) if EXAMPLES.is_dir() else []

    # probe engines once so a broken engine fails fast instead of per file
    try:
        args.engine = probe_engines(args.engine)
    except Exception as exc:  # noqa: BLE001
        print(f"  ⚠ engine probing failed: {type(exc).__name__}: {exc}")
        args.engine = []
    if not args.engine:
        print("  ⚠ no rendering engine available — visual comparison skipped")
    if not inputs:
        print("no markdown files to validate — put .md files in examples/ or pass paths")
        return 2

    results = []
    failures = 0
    for md in inputs:
        if not md.is_file():
            print(f"skip: no such file: {md}")
            continue
        try:
            res = validate_one(md, args)
        except Exception as exc:  # noqa: BLE001
            print(f"file: {md}\n  ⚠ validation failed: {type(exc).__name__}: {exc}")
            failures += 1
            continue
        results.append(res)
        print(format_report(res))
        if args.min_score and res["overall"] < args.min_score:
            failures += 1

    if results:
        avg = statistics.mean(r["overall"] for r in results)
        print(f"\nSUMMARY: {len(results)} file(s) · average similarity score "
              f"{avg:5.1f}% · min {min(r['overall'] for r in results):5.1f}% "
              f"· max {max(r['overall'] for r in results):5.1f}%")

    if args.json:
        args.json.write_text(json.dumps(
            {"results": results, "average": avg if results else None,
             "warnings": [w for r in results for w in r["warnings"]]},
            ensure_ascii=False, indent=2,
        ), encoding="utf-8")
        print(f"json report -> {args.json}")

    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
