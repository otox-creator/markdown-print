"""Generate one in-memory build, then publish the exact bytes that were checked."""

from __future__ import annotations

import json
import os
import secrets
import string
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import pdf
from .assets import Assets, digest
from .document import Options, build


@dataclass
class Build:
    source: Path
    html: bytes
    pdf: bytes | None
    meta: dict
    assets: Assets

    def files(self) -> dict[str, bytes]:
        data = {
            "html": self.html,
            "manifest.json": json.dumps(self.meta, indent=2, ensure_ascii=False).encode(),
        }
        if self.pdf is not None:
            data["pdf"] = self.pdf
        return data


def generate(
    src: Path,
    options: Options | None = None,
    *,
    css: Path | None = None,
    engine: str = "auto",
    embed: bool = False,
    remote: bool = False,
    outside: bool = False,
) -> Build:
    options = options or Options()
    src = src.resolve(strict=True)
    if not src.is_file():
        raise ValueError(f"expected a Markdown file: {src}")
    if engine == "html" and embed:
        raise ValueError("--embed-source requires a PDF")
    assets = Assets(src.parent, remote, outside)
    raw = assets.record(src)
    if css:
        css = css.resolve(strict=True)
    custom = assets.stylesheet(css) if css else ""
    if engine != "html":
        engine = pdf.choose_engine(engine)
    document = build(
        raw.decode("utf-8-sig"),
        src.stem,
        options,
        assets,
        custom,
        digest(raw),
        fallback=engine == "xhtml2pdf",
    )
    html = document.html()
    meta = pdf.manifest(src, css, assets, document, engine, html.encode(), embed)
    output = None
    if engine != "html":
        output = pdf.stamp(pdf.render(document, engine, src.parent, html), meta, assets)
    return Build(src, html.encode(), output, meta, assets)


def destinations(
    source: Path,
    suffixes: list[str],
    policy: str,
    folder: Path | None = None,
    output: Path | None = None,
) -> dict[str, Path]:
    directory = output.parent if output else (folder or source.parent)
    base = output.stem if output else source.stem
    for attempt in range(101):
        stem = base
        if attempt:
            stem += "-" + "".join(
                secrets.choice(string.ascii_lowercase + string.digits) for _ in range(4)
            )
        paths = {s: directory / f"{stem}.{s}" for s in suffixes}
        if output and not attempt:
            paths[output.suffix[1:].lower()] = output
        conflicts = [p for p in paths.values() if os.path.lexists(p)]
        if policy == "overwrite" or not conflicts:
            return paths
        if policy == "fail":
            raise FileExistsError(f"output exists: {conflicts[0]}")
    raise FileExistsError(f"cannot allocate outputs for {source}")


def publish(
    paths: dict[str, Path], contents: dict[str, bytes], overwrite: bool, protected: set[Path]
) -> None:
    staged = {}
    try:
        for key, path in paths.items():
            if path.resolve() in protected or path.is_symlink() or path.is_dir():
                raise ValueError(f"refusing to replace input, symlink or directory: {path}")
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=path.parent, delete=False) as stage:
                staged[path] = Path(stage.name)
                stage.write(contents[key])
        for path, stage in staged.items():
            if overwrite:
                stage.replace(path)
            else:
                os.link(stage, path)  # Atomic no-clobber, even with concurrent invocations.
    finally:
        for stage in staged.values():
            stage.unlink(missing_ok=True)
