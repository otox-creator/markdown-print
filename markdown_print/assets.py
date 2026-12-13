"""Resolve document resources up front. Renderers receive only embedded bytes."""

from __future__ import annotations

import base64
import hashlib
import mimetypes
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, unquote_to_bytes, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener
from xml.etree import ElementTree

import tinycss2

MAX_BYTES = 16 * 1024 * 1024
IMAGES = {"image/png", "image/jpeg", "image/webp", "image/gif", "image/svg+xml"}
FONTS = {"font/ttf", "font/otf", "font/woff", "font/woff2"}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def data_uri(mime: str, data: bytes) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def check_image(mime: str, data: bytes) -> None:
    if mime == "image/svg+xml":
        root = ElementTree.fromstring(data)
        if root.tag.split("}")[-1] != "svg":
            raise ValueError("invalid SVG")
        for el in root.iter():
            if el.tag.split("}")[-1].lower() in {"script", "foreignobject", "style"}:
                raise ValueError("SVG with active or external styles is unsupported")
            for key, val in el.attrib.items():
                if key.split("}")[-1].lower() in {"href", "src"} and not val.startswith("#"):
                    raise ValueError("external SVG references are disabled")
                if "url(" in val.lower() and "url(#" not in val.lower():
                    raise ValueError("external SVG styles are disabled")
    else:
        import io

        from PIL import Image

        with Image.open(io.BytesIO(data)) as img:
            if img.width * img.height > 50_000_000:
                raise ValueError("image exceeds 50 megapixels")
            img.verify()


@dataclass
class Assets:
    root: Path
    remote: bool = False
    outside: bool = False
    files: dict[str, bytes] = field(default_factory=dict)
    paths: set[Path] = field(default_factory=set)
    cache: dict[tuple[Path, str, bool], str] = field(default_factory=dict)

    def key(self, path: Path) -> str:
        return (
            path.relative_to(self.root).as_posix()
            if path.is_relative_to(self.root)
            else f"_external/{digest(str(path).encode())[:12]}/{path.name}"
        )

    def record(self, path: Path) -> bytes:
        self.paths.add(path)
        key = self.key(path)
        if key not in self.files:
            self.files[key] = path.read_bytes()
        return self.files[key]

    def resource(self, url: str, base: Path, *, css: bool = False) -> str:
        key = (base, url, css)
        if key in self.cache:
            return self.cache[key]
        parts = urlsplit(url)
        if parts.scheme == "data":
            header, _, payload = url.partition(",")
            mime = header[5:].split(";")[0].lower()
            data = unquote_to_bytes(payload)
            if header.endswith(";base64"):
                data = base64.b64decode(data, validate=True)
        elif parts.scheme in {"http", "https"}:
            if not self.remote:
                raise ValueError(
                    f"remote asset blocked (use --allow-remote for trusted URLs): {url}"
                )
            with build_opener(NoRedirect).open(url, timeout=10) as response:
                mime = response.headers.get_content_type()
                data = response.read(MAX_BYTES + 1)
            ext = mimetypes.guess_extension(mime) or ""
            self.files[f"_remote/{digest(data)}{ext}"] = data
        elif parts.scheme or parts.netloc:
            raise ValueError(f"unsupported resource URL: {url}")
        else:
            path = (base / unquote(parts.path)).resolve()
            if not self.outside and not path.is_relative_to(base.resolve()):
                raise ValueError(
                    f"asset outside {base} (use --allow-outside for trusted files): {url}"
                )
            if not path.is_file():
                raise ValueError(f"missing resource: {path}")
            if path.stat().st_size > MAX_BYTES:
                raise ValueError(f"resource exceeds 16 MiB: {path}")
            mime = mimetypes.guess_type(path.name)[0]
            data = self.record(path)
        if len(data) > MAX_BYTES:
            raise ValueError("resource exceeds 16 MiB")
        if mime in IMAGES:
            check_image(mime, data)
        elif not css or mime not in FONTS:
            raise ValueError(f"unsupported resource type {mime}: {url[:100]}")
        self.cache[key] = data_uri(mime, data)
        return self.cache[key]

    def stylesheet(self, path: Path) -> str:
        from tinycss2.ast import URLToken

        def rewrite(tokens):
            for i, t in enumerate(tokens):
                if t.type == "at-keyword" and t.lower_value == "import":
                    raise ValueError("CSS @import is disabled. Put the rules in the stylesheet.")
                if t.type == "error":
                    raise ValueError(f"CSS: {t.message}")
                if t.type == "url" or (t.type == "function" and t.lower_name == "url"):
                    if t.type == "url":
                        url = t.value
                    else:
                        args = [a for a in t.arguments if a.type not in ("whitespace", "comment")]
                        if len(args) != 1 or args[0].type != "string":
                            raise ValueError("CSS url() requires a literal URL")
                        url = args[0].value
                    if not url.startswith("#"):
                        uri = self.resource(url, path.parent, css=True)
                        tokens[i] = URLToken(t.source_line, t.source_column, uri, f'url("{uri}")')
                elif t.type == "function":
                    rewrite(t.arguments)
                elif hasattr(t, "content"):
                    rewrite(t.content)

        tokens = tinycss2.parse_component_value_list(self.record(path).decode("utf-8"))
        rewrite(tokens)
        return tinycss2.serialize(tokens)
