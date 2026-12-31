from __future__ import annotations

import struct
import tempfile
import zlib
from pathlib import Path

import typst

from .figure import Figure

FORMATS = {".png", ".svg", ".pdf"}


def write(figure: Figure, path: Path) -> None:
    kind = path.suffix.lower()
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == ".svg":
        path.write_text(figure.svg(outline=True), encoding="utf-8")
    elif kind in FORMATS:
        path.write_bytes(_typeset(figure, kind[1:]))
    else:
        raise ValueError(f"{path}: use one of {', '.join(sorted(FORMATS))}")


def _typeset(figure: Figure, kind: str) -> bytes:
    w, h = figure.width * figure.scale, figure.height * figure.scale
    paper = figure.theme.colors["background"]
    fill = "none" if paper == "none" else f'rgb("{paper}")'
    dpi = float(figure.theme.figure["dpi"])
    fonts = sorted({str(f.path.parent) for f in (figure.theme.regular, figure.theme.strong)})
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "figure.svg").write_text(figure.svg(), encoding="utf-8")
        (root / "alt.txt").write_text(figure.description, encoding="utf-8")
        (root / "main.typ").write_text(
            '#set document(title: "BloodHound graph", description: read("alt.txt"))\n'
            f"#set page(width: {w:.3f}pt, height: {h:.3f}pt, margin: 0pt, fill: {fill})\n"
            f'#image("figure.svg", width: {w:.3f}pt, height: {h:.3f}pt, alt: read("alt.txt"))\n'
        )
        extra = {"ppi": dpi} if kind == "png" else {}
        data = typst.compile(str(root / "main.typ"), format=kind, font_paths=fonts,
                             ignore_system_fonts=True, **extra)
    return _describe_png(data, figure.description, dpi) if kind == "png" else data


def _describe_png(png: bytes, text: str, dpi: float) -> bytes:
    """Embed DPI (pHYs) and alt text (iTXt) chunks in PNG data."""
    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))

    chunks, at = [], 8
    while at < len(png):
        size = struct.unpack(">I", png[at:at + 4])[0] + 12
        if png[at + 4:at + 8] != b"pHYs":
            chunks.append(png[at:at + size])
        at += size
    per_metre = round(dpi / 0.0254)
    extra = [chunk(b"pHYs", struct.pack(">IIB", per_metre, per_metre, 1)),
             chunk(b"iTXt", b"Description\0\0\0\0\0" + text.encode())]
    return png[:8] + chunks[0] + b"".join(extra) + b"".join(chunks[1:])
