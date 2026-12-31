from __future__ import annotations

import os
import re
import shutil
import subprocess
import tomllib
from dataclasses import dataclass
from functools import cached_property
from importlib.resources import files
from pathlib import Path

from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.ttLib import TTCollection, TTFont

BUILTIN = Path(str(files("bhshot") / "themes"))
FONTS = Path(str(files("bhshot") / "fonts"))
REGULAR, STRONG = 400, 500


class ThemeError(ValueError):
    pass


def config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "bhshot"


class Font:
    def __init__(self, path: Path, family: str | None = None):
        self.path = path
        if path.suffix.lower() == ".ttc":
            faces = TTCollection(str(path)).fonts
            named = [f for f in faces if f["name"].getBestFamilyName() == family]
            self.tt = (named or faces)[0]
        else:
            self.tt = TTFont(str(path), lazy=True)
        self.units = self.tt["head"].unitsPerEm
        self.cmap = self.tt.getBestCmap()
        self.glyphs = self.tt.getGlyphSet()
        self.family = self.tt["name"].getBestFamilyName()

    def _names(self, text: str) -> list[str]:
        return [self.cmap.get(ord(c), ".notdef") for c in text]

    def width(self, text: str, size: float) -> float:
        return sum(self.glyphs[g].width for g in self._names(text)) * size / self.units

    def outline(self, text: str, size: float, x: float, y: float) -> list[tuple[str, str]]:
        """Convert text glyphs to SVG path data so SVGs render without installed fonts."""
        scale, out = size / self.units, []
        for g in self._names(text):
            pen = SVGPathPen(self.glyphs, ntos=lambda v: f"{v:g}")
            self.glyphs[g].draw(pen)
            if pen.getCommands():
                out.append((f"translate({x:.2f} {y:.2f}) scale({scale:.5f} {-scale:.5f})",
                            pen.getCommands()))
            x += self.glyphs[g].width * scale
        return out


@dataclass
class Theme:
    name: str
    data: dict

    def __getattr__(self, section: str) -> dict:
        try:
            return self.__dict__["data"][section]
        except KeyError:
            raise AttributeError(section) from None

    @cached_property
    def regular(self) -> Font:
        return self._font(self.text["font"], REGULAR)

    @cached_property
    def strong(self) -> Font:
        wanted = self.text.get("font_strong") or self.text["font"]
        return self._font(wanted, STRONG)

    def _font(self, wanted: str, weight: int) -> Font:
        if wanted.lower().endswith((".ttf", ".otf", ".ttc")):
            path = Path(wanted)
            if not path.exists():
                raise ThemeError(f"font not found: {path}")
            return Font(path)
        if wanted == "IBM Plex Sans":
            return Font(FONTS / f"IBMPlexSans-{'Medium' if weight == STRONG else 'Regular'}.ttf")
        if shutil.which("fc-match"):
            pattern = f"{wanted}:weight={100 if weight == STRONG else 80}:slant=0:width=100"
            found = subprocess.run(["fc-match", "-f", "%{family}\n%{file}", pattern],
                                   capture_output=True, text=True).stdout.split("\n")
            if len(found) == 2 and wanted.lower() in found[0].lower().split(","):
                return Font(Path(found[1]), wanted)
        raise ThemeError(f"font {wanted!r} is not installed. Give the path to its .ttf instead")

    def kind_colour(self, kind: str) -> str:
        return self.data.get("kinds", {}).get(kind) or self.colors["node"]


def points(value: str | float) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    m = re.fullmatch(r"\s*([\d.]+)\s*(in|cm|mm|pt)?\s*", value)
    if not m or not float(m[1]):
        raise ThemeError(f"not a length: {value!r} (try 6.5in, 16cm or 468pt)")
    return float(m[1]) * {"in": 72, "cm": 72 / 2.54, "mm": 72 / 25.4, "pt": 1}[m[2] or "pt"]


def available() -> dict[str, Path]:
    found = {p.stem: p for p in sorted(BUILTIN.glob("*.toml"))}
    found |= {p.stem: p for p in sorted((config_dir() / "themes").glob("*.toml"))}
    return found


def load(name: str) -> Theme:
    return Theme(Path(name).stem, _read(name, ()))


def _read(name: str, chain: tuple[Path, ...], folder: Path | None = None) -> dict:
    if name.endswith(".toml"):
        path = Path(name).expanduser()
        path = path if path.is_absolute() or not folder else folder / path
    else:
        # Resolve parent themes against built-ins first so a user's report.toml doesn't shadow inheritance.
        own = BUILTIN / f"{name}.toml"
        path = own if chain and own.exists() else available().get(name)
    if path is None or not path.exists():
        raise ThemeError(f"no theme called {name!r}. Available: {', '.join(available())}")
    path = path.resolve()
    if path in chain:
        raise ThemeError(f"{path} extends itself")
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise ThemeError(f"{path}: {e}") from None

    parent = data.pop("extends", None)
    if parent is None and path != (BUILTIN / "report.toml").resolve():
        parent = "report"
    if parent is None:
        return data
    base = _read(parent, (*chain, path), path.parent)
    _check(data, base, path)
    fonts = data.get("text", {})
    if "font" in fonts:
        base["text"].pop("font_strong", None)
    for key in ("font", "font_strong"):
        if str(fonts.get(key, "")).lower().endswith((".ttf", ".otf", ".ttc")):
            fonts[key] = str(path.parent / Path(fonts[key]).expanduser())
    for section, values in data.items():
        base.setdefault(section, {}).update(values)
    return base


def _check(data: dict, base: dict, path: Path) -> None:
    for section, values in data.items():
        if section == "kinds":
            known, values = None, values
        elif section in base and isinstance(values, dict):
            known = set(base[section]) | ({"font_strong"} if section == "text" else set())
        else:
            raise ThemeError(f"{path}: unknown section [{section}]")
        for key, value in values.items():
            if known is not None and key not in known:
                raise ThemeError(f"{path}: unknown setting {section}.{key}. "
                                 f"Known: {', '.join(sorted(known))}")
            colour = section in ("colors", "kinds") or key == "border"
            optional = key in ("background", "border")
            if colour and not (optional and value == "none") and not re.fullmatch(
                    r"#[0-9a-fA-F]{6}", str(value)):
                raise ThemeError(f"{path}: {section}.{key} must be a colour like #1d5f99")
            if section == "node" and key == "shape" and value not in ("circle", "square", "ring"):
                raise ThemeError(f"{path}: node.shape must be circle, square or ring")
            if section == "node" and key == "detail" and value not in ("kind", "none"):
                raise ThemeError(f"{path}: node.detail must be kind or none")
            if known is not None and isinstance(base[section].get(key), (int, float)) and not (
                    isinstance(value, (int, float)) and value > 0):
                raise ThemeError(f"{path}: {section}.{key} must be a number above 0")
