"""Validate the exact pair on disk or a fresh build. Browser checks are opt-in."""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from bs4 import BeautifulSoup
from pypdf import PdfReader

from .assets import Assets, digest
from .checks import compare_reference, inspect_build
from .pdf import build_marker
from .pipeline import Build, destinations, generate, publish

ROOT = Path(__file__).resolve().parents[1]


def report(result):
    st = result.get("structure")
    lines = [f"{result['file']}  ({result.get('engine', 'unavailable')})"]
    if st:
        lines.append(
            f"  {sum(st[f'h{i}'] for i in range(1, 7))} headings, {st['pre']} code blocks, "
            f"{st['table']} tables, {st['img']} images"
        )
    if result.get("pages"):
        fonts = result["fonts"]
        coverage = result["text_coverage"]
        text_info = (
            f"{coverage:.2f}% character coverage" if coverage is not None else "no text to compare"
        )
        lines.append(
            f"  {result['pages']} pages, {sum(fonts.values())}/{len(fonts)} embedded fonts, "
            f"{text_info}"
        )
    for item in result["warnings"]:
        lines.append(f"  WARN  {item}")
    for item in result["failures"]:
        lines.append(f"  FAIL  {item}")
    status = "FAIL" if result["failures"] else "PASS"
    lines.append(
        f"  {status}  {len(result['failures'])} failures, {len(result['warnings'])} warnings"
    )
    return "\n".join(lines)


def existing(source, paths):
    for path in paths.values():
        if not path.is_file():
            raise ValueError(f"missing output: {path}")
        if path.stat().st_mtime_ns < source.stat().st_mtime_ns:
            raise ValueError(f"stale output: {path}")
    pdf = paths["pdf"].read_bytes()
    with PdfReader(io.BytesIO(pdf)) as doc:
        parts = build_marker(doc).split(":")
        if len(parts) != 3 or parts[0] != "mdprint":
            raise ValueError("unverified legacy PDF. Render again to create a matched pair.")
    assets = Assets(source.parent)
    assets.record(source)
    html = paths["html"].read_bytes()
    if digest(html) != parts[2]:
        raise ValueError("PDF does not belong to this HTML build")
    header = BeautifulSoup(html.decode().split("<style>", 1)[0], "html.parser")
    local = header.select_one('meta[name="mdprint-assets"]')
    if local:
        for name, expected in json.loads(local["content"]).items():
            path = (source.parent / name).resolve()
            if (
                not path.is_relative_to(source.parent)
                or not path.is_file()
                or digest(assets.record(path)) != expected
            ):
                raise ValueError(f"stale output, asset changed or missing: {name}")
    return Build(source, html, pdf, {"engine": parts[1]}, assets)


def browsers(build, args, result):
    from playwright.sync_api import Error as BrowserError
    from playwright.sync_api import sync_playwright

    work = args.work_dir / f"{build.source.stem}-{digest(str(build.source).encode())[:8]}"
    work.mkdir(parents=True, exist_ok=True)
    with (
        sync_playwright() as pw,
        TemporaryDirectory(dir=work.resolve(), ignore_cleanup_errors=True) as home,
    ):
        for name in args.engine:
            # Give headless Firefox its own macOS app-data directory as well as a fresh profile.
            env = dict(os.environ)
            if name == "gecko" and sys.platform == "darwin":
                env.update(CFFIXED_USER_HOME=home)
            browser = None
            try:
                browser = (pw.webkit if name == "webkit" else pw.firefox).launch(
                    timeout=30_000, env=env
                )
                page = browser.new_page(
                    viewport={"width": args.width, "height": 900},
                    offline=True,
                    service_workers="block",
                )

                # Block document scripts with a policy before any input. The automation
                # driver still needs JS for Firefox's font and screenshot promises.
                page.route("**/*", lambda route: route.abort())
                policy = (
                    '<meta http-equiv="Content-Security-Policy" content="'
                    "default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; "
                    "img-src data:; font-src data:; base-uri 'none'"
                    '">'
                )
                source = build.html.decode().removeprefix("<!doctype html>")
                page.set_content(
                    "<!doctype html>" + policy + source, wait_until="load", timeout=20000
                )
                page.wait_for_function(
                    "document.fonts.status === 'loaded'", timeout=10000, polling=100
                )
                broken = page.evaluate(
                    "Array.from(document.images).filter(i=>!i.naturalWidth).length"
                )
                if broken:
                    result["failures"].append(f"{name}: {broken} broken images")
                if page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1"):
                    result["failures"].append(f"{name}: horizontal overflow at {args.width}px")
                shot = work / f"{name}.png"
                page.screenshot(path=str(shot), full_page=True)
                result.setdefault("screenshots", {})[name] = str(shot)
            except BrowserError as exc:
                result["failures"].append(f"{name} browser check failed: {str(exc)[:280]}")
            finally:
                if browser:
                    browser.close()


def validate_one(source, args):
    source = source.resolve(strict=True)
    base = args.stem or (args.out_dir or source.parent) / source.stem
    if args.no_render:
        paths = {s: base.parent / (base.name + "." + s) for s in ("html", "pdf")}
        build = existing(source, paths)
    else:
        build = generate(source)
        paths = destinations(source, ["html", "pdf"], "versioned", args.out_dir)
        publish(paths, build.files(), False, build.assets.paths)
    result = inspect_build(build)
    result["outputs"] = {k: str(p) for k, p in paths.items()}
    if args.reference:
        compare_reference(build.pdf, args.reference, result, args.tolerance, args.dpi)
    if args.engine:
        browsers(build, args, result)
    if args.min_score and (
        result["text_coverage"] is None or result["text_coverage"] < args.min_score
    ):
        result["failures"].append(f"Character coverage below {args.min_score}%")
    if args.strict and result["warnings"]:
        result["failures"].append("Strict mode treats warnings as failures")
    return result


def parse_args(argv):
    p = argparse.ArgumentParser(prog="mdprint-validate", description=__doc__)
    p.add_argument("inputs", nargs="*", type=Path)
    p.add_argument(
        "--all", action="store_true", help="all bundled examples (default without inputs)"
    )
    p.add_argument("--json", type=Path, help="write detailed JSON report")
    p.add_argument("--strict", action="store_true", help="fail on warnings")
    p.add_argument(
        "--no-render", action="store_true", help="require a current, matched pair on disk"
    )
    p.add_argument("--out-dir", type=Path)
    p.add_argument("--stem", type=Path, help="exact output path without extension for --no-render")
    p.add_argument("--reference", type=Path, help="approved PDF for page-by-page comparison")
    p.add_argument(
        "--tolerance", type=float, default=0.01, help="allowed changed ink fraction (default 0.01)"
    )
    p.add_argument("--dpi", type=int, default=96)
    p.add_argument(
        "--engine", nargs="+", choices=["webkit", "gecko"], help="optional offline browser checks"
    )
    p.add_argument("--width", type=int, default=1240)
    p.add_argument("--work-dir", type=Path, default=Path(".validate-cache"))
    p.add_argument("--browsers-dir", type=Path)
    p.add_argument(
        "--min-score", type=float, help="legacy flag, minimum PDF character coverage in percent"
    )
    args = p.parse_args(argv)
    if args.inputs and args.all:
        p.error("--all cannot be combined with filenames")
    if not args.inputs:
        examples = Path(__file__).with_name("examples")
        if examples.is_dir():
            # Wheel resources may live in a read-only site-packages directory.
            if not args.out_dir:
                args.out_dir = Path.cwd()
        else:
            examples = ROOT / "examples"
        args.inputs = sorted(examples.glob("*.md"))
    if not args.inputs:
        p.error("supply a Markdown file")
    if (args.stem or args.reference) and len(args.inputs) != 1:
        p.error("--stem and --reference require one input")
    if args.stem and (not args.no_render or args.out_dir):
        p.error("--stem requires --no-render and cannot be combined with --out-dir")
    if not (
        0 <= args.tolerance <= 1
        and 36 <= args.dpi <= 600
        and args.width > 0
        and 0 <= (args.min_score or 0) <= 100
    ):
        p.error("invalid threshold, width or DPI")
    if args.browsers_dir:
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(args.browsers_dir.resolve())
    elif (ROOT / ".pw-browsers").is_dir():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / ".pw-browsers"))
    return args


def main(argv=None):
    args = parse_args(argv)
    results = []
    for source in args.inputs:
        try:
            result = validate_one(source, args)
            print("  ".join(result["outputs"].values()))
        except Exception as exc:  # noqa: BLE001 - keep per-input failures in the JSON report
            result = {"file": str(source), "warnings": [], "failures": [str(exc)]}
        results.append(result)
        print(report(result))
    if args.json:
        try:
            if args.json.suffix.lower() != ".json" or args.json.resolve() in {
                p.resolve() for p in args.inputs
            }:
                raise ValueError("choose a separate .json destination")
            publish(
                {"json": args.json},
                {"json": json.dumps({"results": results}, indent=2, ensure_ascii=False).encode()},
                True,
                set(),
            )
        except (OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    return int(any(r["failures"] for r in results))
