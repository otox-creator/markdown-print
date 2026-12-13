"""mdprint command line."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from .assets import digest
from .document import Options
from .pdf import extract
from .pipeline import destinations, generate, publish
from .themes import PAPERS, THEMES


class ChangedOutputError(RuntimeError):
    """Stop watching instead of overwriting changes from another program."""


def open_document(path: Path):
    if sys.platform == "win32":
        os.startfile(path.resolve())
    else:
        subprocess.run(
            ["open" if sys.platform == "darwin" else "xdg-open", str(path.resolve())], check=True
        )


def parse_args(argv):
    p = argparse.ArgumentParser(
        prog="mdprint",
        description="Render Markdown to HTML and PDF.",
        epilog="Recover files with mdprint extract FILE.pdf [--out-dir DIR]",
    )
    p.add_argument("input", type=Path)
    location = p.add_mutually_exclusive_group()
    location.add_argument("--out-dir", type=Path)
    location.add_argument("-o", "--output", type=Path, help="single .pdf or .html destination")
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--pdf-only", action="store_true")
    fmt.add_argument("--html-only", action="store_true")
    policy = p.add_mutually_exclusive_group()
    for flag, value in (
        ("overwrite", "overwrite"),
        ("fail-if-exists", "fail"),
        ("versioned", "versioned"),
    ):
        policy.add_argument("--" + flag, dest="policy", action="store_const", const=value)
    p.set_defaults(policy="versioned")
    p.add_argument("--title", default="")
    p.add_argument("--lang", default="en", help="document language, e.g. en-GB")
    p.add_argument("--theme", choices=THEMES, default="classic")
    p.add_argument("--paper", choices=PAPERS, default="A4")
    p.add_argument("--toc", action="store_true", help="include linked table of contents")
    p.add_argument("--css", type=Path, help="append custom CSS after theme rules")
    p.add_argument("--engine", choices=["auto", "weasyprint", "xhtml2pdf"], default="auto")
    p.add_argument(
        "--embed-source",
        action="store_true",
        help="attach original source, assets and manifest to PDF",
    )
    p.add_argument(
        "--self-contained", action="store_true", help="embed portable fonts as well as images"
    )
    p.add_argument("--manifest", action="store_true", help="write a .manifest.json sidecar")
    p.add_argument(
        "--allow-html", action="store_true", help="allow a subset of structural raw HTML"
    )
    p.add_argument("--allow-remote", action="store_true", help="fetch trusted HTTP(S) resources")
    p.add_argument(
        "--allow-outside", action="store_true", help="allow assets outside input directories"
    )
    p.add_argument("--check", action="store_true", help="check the new build before writing")
    p.add_argument("--open", action="store_true", help="open the result in your default viewer")
    p.add_argument("--watch", action="store_true", help="rebuild the same outputs on changes")
    args = p.parse_args(argv)
    if not re.fullmatch(r"[a-zA-Z]{2,8}(-[a-zA-Z0-9]{1,8})*", args.lang):
        p.error("invalid --lang")
    if args.output:
        ext = args.output.suffix.lower()
        if (
            ext not in (".pdf", ".html")
            or (args.html_only and ext != ".html")
            or (args.pdf_only and ext != ".pdf")
        ):
            p.error("--output must end in .pdf or .html and agree with any format flags")
        args.html_only, args.pdf_only = ext == ".html", ext == ".pdf"
    if args.html_only and args.embed_source:
        p.error("--embed-source requires PDF output")
    return args


def snapshot(paths):
    result = {}
    for path in paths:
        try:
            result[path] = (path.stat().st_mtime_ns, path.stat().st_size)
        except OSError:
            result[path] = None
    return result


def run(args) -> int:
    from .checks import inspect_build
    from .validation import report

    opts = Options(
        args.theme,
        args.paper,
        args.lang,
        args.title,
        args.toc,
        args.self_contained,
        args.allow_html,
    )
    extensions = [
        s
        for s, want in (
            ("html", not args.pdf_only),
            ("pdf", not args.html_only),
            ("manifest.json", args.manifest),
        )
        if want
    ]
    paths = destinations(args.input, extensions, args.policy, args.out_dir, args.output)
    previous = {}
    dependencies = {args.input.resolve()}
    if args.css:
        dependencies.add(args.css.resolve())
    while True:
        before = snapshot(dependencies)
        try:
            build = generate(
                args.input,
                opts,
                css=args.css,
                engine="html" if args.html_only else args.engine,
                embed=args.embed_source,
                remote=args.allow_remote,
                outside=args.allow_outside,
            )
            dependencies = build.assets.paths
            if args.check:
                result = inspect_build(build)
                print(report(result))
                if result["failures"]:
                    raise ValueError("checks failed. Outputs left unchanged")
            if previous and any(
                not p.is_file() or digest(p.read_bytes()) != sha for p, sha in previous.items()
            ):
                raise ChangedOutputError("output changed outside this watch session. Stopping.")
            data = build.files()
            publish(paths, data, args.policy == "overwrite" or bool(previous), dependencies)
            for ext, path in paths.items():
                engine = f" ({build.meta['engine']})" if ext == "pdf" else ""
                print(f"wrote {path}{engine}", flush=True)
            if args.open and not previous:
                open_document(paths.get("pdf") or paths["html"])
            previous = {p: digest(data[ext]) for ext, p in paths.items()}
            if not args.watch:
                return 0
            before = snapshot(dependencies)
        except Exception as exc:
            if not args.watch or not previous or isinstance(exc, ChangedOutputError):
                raise
            print(f"error: {exc}", file=sys.stderr)
        while snapshot(dependencies) == before:
            time.sleep(0.5)
        time.sleep(0.15)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv[:1] == ["extract"]:
            parser = argparse.ArgumentParser(prog="mdprint extract")
            parser.add_argument("pdf", type=Path)
            parser.add_argument(
                "--out-dir", type=Path, help="new directory for verified attachments"
            )
            args = parser.parse_args(argv[1:])
            path = extract(args.pdf, args.out_dir or args.pdf.with_name(args.pdf.stem + "-source"))
            print(f"extracted {path}")
            return 0
        return run(parse_args(argv))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI boundary for external rendering libraries
        print(f"error: {exc}", file=sys.stderr)
        return 1
