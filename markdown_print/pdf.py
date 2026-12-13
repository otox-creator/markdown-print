"""PDF rendering, build identity and opt-in source attachments."""

from __future__ import annotations

import io
import json
import os
import sys
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from pypdf import PdfReader, PdfWriter
from pypdf.generic import NumberObject, TextStringObject

from .assets import Assets, digest
from .document import Document

MANIFEST = "manifest.json"
FORMAT = "markdown-print/1"
MAX_MANIFEST = 2_000_000
MAX_BUNDLE = 128 * 1024 * 1024


def choose_engine(requested: str) -> str:
    if requested != "xhtml2pdf":
        if sys.platform == "darwin":
            # uv-managed CPython may not search Homebrew library directories.
            os.environ.setdefault(
                "DYLD_FALLBACK_LIBRARY_PATH", "/opt/homebrew/lib:/usr/local/lib:/usr/lib"
            )
        try:
            import weasyprint  # noqa: F401

            return "weasyprint"
        except (ImportError, OSError) as exc:
            if requested == "weasyprint":
                raise RuntimeError(
                    f"WeasyPrint unavailable. Check Pango installation: {exc}"
                ) from exc
    try:
        from xhtml2pdf import pisa  # noqa: F401
    except ImportError as exc:
        raise RuntimeError("Install Pango for WeasyPrint or install the fallback extra.") from exc
    print("warning: xhtml2pdf uses reduced typography and lacks PDF tagging", file=sys.stderr)
    return "xhtml2pdf"


def render(document: Document, engine: str, root: Path, html: str) -> bytes:
    if engine == "weasyprint":
        from weasyprint import HTML, URLFetcher
        from weasyprint.urls import FatalURLFetchingError

        # No implicit filesystem or network reads during layout.
        fetcher = URLFetcher(allowed_protocols={"data"}, fail_on_errors=True)
        try:
            return HTML(string=html, base_url=root.as_uri() + "/", url_fetcher=fetcher).write_pdf(
                pdf_tags=True
            )
        except FatalURLFetchingError as exc:
            raise ValueError(f"asset load failed: {exc}") from exc

    from xhtml2pdf import pisa

    def embedded_only(uri, _):
        if not uri.startswith("data:"):
            raise ValueError("fallback expects embedded resources")
        return uri

    out = io.BytesIO()
    status = pisa.CreatePDF(document.html(fallback=True), dest=out, link_callback=embedded_only)
    if status.err:
        raise RuntimeError(f"xhtml2pdf reported {status.err} errors")
    return out.getvalue()


def manifest(
    source: Path,
    css: Path | None,
    assets: Assets,
    document: Document,
    engine: str,
    html: bytes,
    embed: bool,
) -> dict:
    versions = {
        name: version(name)
        for name in (
            "markdown-print",
            "markdown-it-py",
            "mdit-py-plugins",
            "pygments",
            "matplotlib",
            "pypdf",
            "pypdfium2",
            "beautifulsoup4",
            "pillow",
            "tinycss2",
        )
    }
    if engine != "html":
        versions[engine] = version(engine)
    return {
        "format": FORMAT,
        "source": source.name,
        "engine": engine,
        "css": assets.key(css) if css else None,
        "html_sha256": digest(html),
        "embedded": embed,
        "options": asdict(document.options),
        "versions": versions,
        "python": sys.version.split()[0],
        "sha256": {name: digest(data) for name, data in assets.files.items()},
        # Keep the original format's ASCII keys. The manifest retains Unicode paths.
        "attachments": {name: quote(name) for name in assets.files} if embed else {},
    }


def stamp(pdf: bytes, meta: dict, assets: Assets) -> bytes:
    # Clone the whole document so tags, named destinations and outlines survive.
    writer = PdfWriter(clone_from=io.BytesIO(pdf))
    writer.add_metadata({"/Keywords": f"mdprint:{meta['engine']}:{meta['html_sha256']}"})
    if meta["embedded"]:
        if MANIFEST in assets.files:
            raise ValueError("manifest.json is reserved for source attachments")
        raw_manifest = json.dumps(meta, indent=2, ensure_ascii=False).encode()
        if len(raw_manifest) > MAX_MANIFEST or sum(map(len, assets.files.values())) > MAX_BUNDLE:
            raise ValueError("source bundle too large to recover")
        for name, contents in {**assets.files, MANIFEST: raw_manifest}.items():
            key = meta["attachments"].get(name, MANIFEST)
            attachment = writer.add_attachment(key, contents)
            attachment.alternative_name = TextStringObject(PurePosixPath(name).name)
            attachment.size = NumberObject(len(contents))
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def build_marker(doc: PdfReader) -> str:
    return str((doc.metadata or {}).get("/Keywords", ""))


def read_bundle(doc: PdfReader) -> tuple[dict, dict[str, bytes]]:
    attachments = {}
    for attachment in doc.attachment_list:
        if attachment.name in attachments:
            raise ValueError("duplicate attachment name")
        attachments[attachment.name] = attachment
    if MANIFEST not in attachments:
        raise ValueError("no embedded mdprint source. Render with --embed-source first.")
    manifest_file = attachments[MANIFEST]
    if (manifest_file.size or 0) > MAX_MANIFEST:
        raise ValueError("oversized manifest")
    raw = manifest_file.content
    if len(raw) > MAX_MANIFEST:
        raise ValueError("oversized manifest")
    meta = json.loads(raw)
    if not isinstance(meta, dict) or meta.get("format") != FORMAT:
        raise ValueError("unknown source bundle format")
    hashes = meta.get("sha256")
    mapping = meta.get("attachments")
    if mapping is None and isinstance(hashes, dict):
        mapping = {name: name for name in hashes}
    if (
        not isinstance(hashes, dict)
        or not isinstance(mapping, dict)
        or not isinstance(meta.get("source"), str)
        or meta["source"] not in hashes
        or MANIFEST in hashes
        or set(hashes) != set(mapping)
        or not all(isinstance(key, str) for key in mapping.values())
        or set(mapping.values()) != set(attachments) - {MANIFEST}
        or len(attachments) != len(hashes) + 1
    ):
        raise ValueError("invalid or incomplete source bundle")
    files = {MANIFEST: raw}
    total = 0
    for name, expected in hashes.items():
        path = PurePosixPath(name)
        if (
            not path.parts
            or path.is_absolute()
            or ".." in path.parts
            or "\\" in name
            or ":" in name
            or path.as_posix() != name
            or "\x00" in name
        ):
            raise ValueError(f"unsafe attachment path: {name!r}")
        attachment = attachments[mapping[name]]
        if (attachment.size or 0) > MAX_BUNDLE - total:
            raise ValueError("source bundle exceeds 128 MiB")
        data = attachment.content
        total += len(data)
        if total > MAX_BUNDLE:
            raise ValueError("source bundle exceeds 128 MiB")
        if digest(data) != expected:
            raise ValueError(f"checksum mismatch for {name}")
        files[name] = data
    return meta, files


def extract(pdf: Path, directory: Path) -> Path:
    with PdfReader(pdf) as doc:
        meta, files = read_bundle(doc)
    # A new empty root prevents following pre-existing symlinks or replacing user files.
    directory.mkdir(parents=True, exist_ok=False)
    for name, data in files.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as output:
            output.write(data)
    return directory / meta["source"]
