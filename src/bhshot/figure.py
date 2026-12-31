from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from importlib.resources import files
from xml.sax.saxutils import escape, quoteattr

from .graph import Graph, Node, kind_name
from .layout import Box, Layout, arrange
from .theme import REGULAR, STRONG, Font, Theme, points

ICONS = json.loads((files("bhshot") / "icons.json").read_text())
LINE = 1.22
NAME_WRAP = 104
ACCEPTABLE = 0.85  # minimum horizontal scale before trying vertical layout


@dataclass
class Options:
    start: set[str] = field(default_factory=set)
    target: set[str] = field(default_factory=set)
    highlight: list[str] = field(default_factory=list)
    direction: str = "auto"
    max_width: float | None = None
    show_domain: bool = False
    list_names: bool = False


@dataclass
class Figure:
    width: float
    height: float
    scale: float
    direction: str
    body: list[str]
    outlined: list[str]
    description: str
    theme: Theme

    @property
    def text_size(self) -> float:
        return self.theme.text["edge"] * self.scale

    def svg(self, outline: bool = False) -> str:
        w, h = self.width, self.height
        body = self.outlined if outline else self.body
        return "\n".join([
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w * self.scale:.2f}pt" '
            f'height="{h * self.scale:.2f}pt" viewBox="0 0 {w:.2f} {h:.2f}" role="img" '
            f'aria-label={quoteattr(self.description)}>',
            f"<desc>{escape(self.description)}</desc>",
            *body, "</svg>", "",
        ])


@dataclass
class Label:
    name: list[str]
    details: list[str]
    width: float
    height: float
    columns: list[tuple[float, list[str]]] = field(default_factory=list)


def draw(graph: Graph, theme: Theme, options: Options) -> Figure:
    limit_w = options.max_width or points(theme.figure["max_width"])
    limit_h = points(theme.figure["max_height"])
    if not graph.edges:
        modes = ["grid"]
    else:
        # With nothing in the middle, labels beside the nodes make a shorter figure.
        middle = {e.source for e in graph.edges} & {e.target for e in graph.edges}
        beside = options.list_names or (len(graph.nodes) > 3 and not middle)
        across = ["right-wide"] if beside else ["right", "right-wide"]
        modes = {"auto": [*across, "down"], "right": across, "down": ["down"]}[options.direction]
    best = None
    for mode in modes:
        painter = _Painter(graph, theme, options, mode, limit_w)
        w, h = painter.size()
        scale = min(1.0, limit_w / w, limit_h / h)
        if best is None or scale > best[0] + 0.04:
            best = (scale, painter)
        if scale >= ACCEPTABLE:
            break
    scale, painter = best
    body, outlined = painter.paint()
    w, h = painter.size()
    return Figure(w, h, scale, painter.mode, body, outlined, describe(graph), theme)


def describe(graph: Graph, limit: int = 12) -> str:
    if not graph.edges:
        names = [title(n) for n in graph.nodes.values()]
        listed = ", ".join(names[:limit])
        return f"{listed} and {len(names) - limit} more." if len(names) > limit else f"{listed}."
    said = [f"{title(graph.nodes[e.source])} {', '.join(e.shown)} {title(graph.nodes[e.target])}"
            for e in graph.edges]
    more = f"; and {len(said) - limit} more relationships" if len(said) > limit else ""
    return "BloodHound graph: " + "; ".join(said[:limit]) + more + "."


def title(n: Node) -> str:
    if n.redacted:
        return f"Redacted {kind_name(n.kind).lower() if n.kind not in ('OU', 'GPO') else n.kind}"
    if n.members:
        tier = "Tier Zero " if n.tier_zero else ""
        return f"{len(n.members)} {tier}{kind_name(n.kind, len(n.members))}"
    return n.name


def wrap(text: str, font: Font, size: float, width: float) -> list[str]:
    if font.width(text, size) <= width:
        return [text]
    lines, line = [], ""
    for piece in re.findall(r"[^\s\-_.\\/]*[\s\-_.\\/]*", text):
        if line and font.width((line + piece).rstrip(), size) > width:
            lines.append(line)
            line = ""
        while font.width(piece.rstrip(), size) > width:
            cut = next(i for i in range(len(piece), 0, -1)
                       if i == 1 or font.width(piece[:i], size) <= width)
            lines.append(piece[:cut])
            piece = piece[cut:]
        line += piece
    lines = [s.rstrip() for s in (*lines, line) if s.strip()]
    if len(lines) == 2:
        # Balance two-line wraps to avoid short trailing stubs.
        breaks = [m.end() for m in re.finditer(r"[\s\-_.\\/]+", text)]
        pairs = [(text[:b].rstrip(), text[b:].strip()) for b in breaks if text[b:].strip()]
        pairs = [p for p in pairs if max(font.width(s, size) for s in p) <= width]
        if pairs:
            return list(min(pairs, key=lambda p: max(font.width(s, size) for s in p)))
    return lines


def mix(a: str, b: str, amount: float) -> str:
    pair = zip(*(bytes.fromhex(c[1:]) for c in (a, b)))
    return "#" + "".join(f"{round(x + (y - x) * amount):02x}" for x, y in pair)


class _Painter:
    def __init__(self, graph: Graph, theme: Theme, options: Options, mode: str, limit: float):
        self.graph, self.theme, self.options, self.mode = graph, theme, options, mode
        self.limit = limit
        self.r = theme.node["size"] / 2
        self.vertical = mode == "down"
        self.paper = theme.colors["background"]
        self.under: list[str] = []
        self.body: list[str] = []
        self.outlined: list[str] = []
        self.has_in = {e.target for e in graph.edges}
        self.has_out = {e.source for e in graph.edges}
        self.path = set(zip(options.highlight, options.highlight[1:]))

        self.labels = {i: self._label(n) for i, n in graph.nodes.items()}
        self.sides = {i: self._side(i) for i in graph.nodes}
        boxes = {i: self._node_box(i) for i in graph.nodes}
        if mode == "grid":
            self.at = self._grid(boxes, limit)
            self.layout = Layout({}, {}, [], boxes)
        else:
            self.edge_text = [e.shown for e in graph.edges]
            edges = [(e.source, e.target, self._edge_box(lines))
                     for e, lines in zip(graph.edges, self.edge_text)]
            spine = options.highlight or self._spine()
            converging = sum(e.target in spine[-1:] for e in graph.edges) > 2
            if len(spine) < 3 or (converging and not options.highlight):
                spine = []
            self.layout = arrange(boxes, edges, first=options.start, last=options.target,
                                  spine=spine, gap_rank=8 if self.vertical else 14,
                                  gap_cross=16 if self.vertical else 13)
            self.at = {
                n: (self.layout.cross[n], v) if self.vertical else (v, self.layout.cross[n])
                for n, v in self.layout.rank.items()
            }
        self._bounds()

    def _spine(self) -> list[str]:
        start = self.options.start or {i for i in self.graph.nodes if i not in self.has_in}
        end = self.options.target or {i for i in self.graph.nodes if i not in self.has_out}
        return self.graph.shortest_path(start, end)

    # Measuring

    def _label(self, n: Node) -> Label:
        text, strong, regular = self.theme.text, self.theme.strong, self.theme.regular
        width = NAME_WRAP if self.mode == "right" else 150
        name = [""] if n.redacted and not n.members else wrap(title(n), strong, text["name"], width)
        details, columns = [], []
        if n.members and self.options.list_names:
            columns = self._columns(n.members)
        elif n.members:
            details.append(self._sample(n.members, NAME_WRAP))
        elif self.theme.node["detail"] == "kind":
            kind = kind_name(n.kind)
            if n.tier_zero:
                proper = kind[1:2].isupper() or n.kind.startswith("AZ")
                kind = f"Tier Zero {kind if proper else kind.lower()}"
            details.append(kind)
        # Show domain only on targets unless multiple domains are present.
        stated = self.options.show_domain or n.id in self.options.target
        if stated and n.domain and not n.domain_redacted and n.kind != "Domain" and not (
                self._any_redacted(n)):
            if details and self.mode not in ("right", "grid"):
                details[-1] += f", {n.domain}"
            else:
                details.append(n.domain)
        details = [s for s in details if s]
        widths = [strong.width(s, text["name"]) for s in name]
        widths += [regular.width(s, text["detail"]) for s in details]
        if n.redacted and not n.members:
            widths.append(54)
        height = len(name) * text["name"] * LINE + len(details) * text["detail"] * LINE
        if columns:
            widths.append(columns[-1][0] + max(
                regular.width(s, text["detail"]) for s in columns[-1][1]))
            height += 2 + max(len(c) for _, c in columns) * text["detail"] * LINE
        return Label(name, details, max(widths), height, columns)

    def _any_redacted(self, n: Node) -> bool:
        return any(m.redacted for m in n.members or [n])

    def _columns(self, members: list[Node]) -> list[tuple[float, list[str]]]:
        """Arrange member names into columns targeting a landscape aspect ratio."""
        size, font = self.theme.text["detail"], self.theme.regular
        names = [m.name for m in members if not m.redacted]
        if hidden := len(members) - len(names):
            names.append(f"{hidden} redacted")
        for count in range(1, len(names) + 1):
            rows = -(-len(names) // count)
            split = [names[k:k + rows] for k in range(0, len(names), rows)]
            widths = [max(font.width(s, size) for s in c) + 10 for c in split]
            if sum(widths) >= rows * size * LINE * 1.6 or sum(widths) + widths[0] > self.limit * 0.62:
                break
        return [(sum(widths[:k]), c) for k, c in enumerate(split)]

    def _sample(self, members: list[Node], width: float) -> str:
        """Format a single-line preview of member names with a remainder count."""
        size, font = self.theme.text["detail"], self.theme.regular
        names = [m.name for m in members if not m.redacted
                 and font.width(f"{m.name}, +{len(members)}", size) <= width
                 and not re.match(r"[$S]\S*\d{4}", m.name)]
        best = ""
        for k in range(1, min(4, len(names)) + 1):
            left = len(members) - k
            candidate = ", ".join(names[:k]) + (f", +{left}" if left else "")
            if font.width(candidate, size) > width:
                break
            best = candidate
        return best

    def _edge_box(self, lines: list[str]) -> Box:
        size = self.theme.text["edge"]
        w = max(self.theme.regular.width(s, size) for s in lines) / 2 + 3.5
        h = len(lines) * size * LINE / 2 + 0.5
        # Reserve extra space on the target side for the arrowhead.
        return Box(h + 1, h + 5, w, w) if self.vertical else Box(w, w + 5, h, h)

    def _side(self, i: str) -> str:
        if self.vertical:
            return "right"
        if self.mode == "right-wide":
            if i not in self.has_in:
                return "left"
            if i not in self.has_out:
                return "right"
        return "below"

    def _stack(self, n: Node) -> tuple[float, float]:
        if not n.members:
            return 0, 0
        return (-6, 0) if self.vertical else (0, -6)

    def _node_box(self, i: str) -> Box:
        label, r = self.labels[i], self.r + 1.5
        dx, dy = self._stack(self.graph.nodes[i])
        disc = (-r + dx, r, -r + dy, r)
        half = label.height / 2
        text = {
            "below": (-label.width / 2, label.width / 2, r, r + 3 + label.height),
            "right": (r, r + 5 + label.width, -half, half),
            "left": (-r - 5 - label.width, -r, -half, half),
        }[self.sides[i]]
        parts = [disc, text]
        if self.vertical:
            parts = [(y0, y1, x0, x1) for x0, x1, y0, y1 in parts]
        x0, x1 = min(p[0] for p in parts), max(p[1] for p in parts)
        y0, y1 = min(p[2] for p in parts), max(p[3] for p in parts)
        # Edges attach to the node icon, so rank extent excludes the label.
        if self.mode == "grid":
            return Box(-x0, x1, -y0, y1)
        lead = {"below": label.width / 2 - r, "right": half - r}.get(self.sides[i], 0)
        if self.mode == "right-wide" and self.sides[i] != "below":
            lead = 0
        return Box(r, r, -y0, y1, parts, max(0, lead + 3))

    def _grid(self, boxes: dict[str, Box], limit: float) -> dict[str, tuple[float, float]]:
        cell = max(b.before + b.after for b in boxes.values()) + 16
        columns = max(1, min(len(boxes), int((limit - 2 * self.theme.figure["padding"]) // cell)))
        if len(boxes) > columns:
            columns = min(range(max(1, columns - 2), columns + 1),
                          key=lambda c: (-len(boxes) % c, -c))
        height = max(b.above + b.below for b in boxes.values()) + 14
        return {i: ((k % columns) * cell, (k // columns) * height) for k, i in enumerate(boxes)}

    def _bounds(self) -> None:
        x0 = y0 = float("inf")
        x1 = y1 = float("-inf")
        for n, box in self.layout.boxes.items():
            x, y = self.at[n]
            for a, b, c, d in box.rects():
                if self.vertical:
                    a, b, c, d = c, d, a, b
                x0, x1, y0, y1 = min(x0, x + a), max(x1, x + b), min(y0, y + c), max(y1, y + d)
        pad = self.theme.figure["padding"]
        self.w, self.h = x1 - x0 + 2 * pad, y1 - y0 + 2 * pad
        self.at = {n: (x - x0 + pad, y - y0 + pad) for n, (x, y) in self.at.items()}

    def size(self) -> tuple[float, float]:
        return self.w, self.h

    # Painting

    def paint(self) -> tuple[list[str], list[str]]:
        border = self.theme.figure["border"]
        if self.paper != "none" or border != "none":
            stroke = f'stroke="{border}" stroke-width="0.75"' if border != "none" else ""
            inset = 0.375 if border != "none" else 0
            self._both(f'<rect x="{inset}" y="{inset}" width="{self.w - 2 * inset:.2f}" '
                       f'height="{self.h - 2 * inset:.2f}" fill="{self.paper}" {stroke}/>')
        order = sorted(range(len(self.layout.routes)),
                       key=lambda k: (self._on_path(k), not self.graph.edges[k].structural))
        for k in order:
            self._edge(k)
        for i in self.graph.nodes:
            self._node(i)
        return self.body, self.outlined

    def _both(self, element: str) -> None:
        self.body.append(element)
        self.outlined.append(element)

    def _on_path(self, k: int) -> bool:
        e = self.graph.edges[k]
        return (e.source, e.target) in self.path

    def _faded(self, colour: str, active: bool) -> str:
        if active or not self.path:
            return colour
        return mix(colour, self.paper if self.paper != "none" else "#ffffff", 0.5)

    def _text(self, x, y, text, size, weight, colour, anchor) -> None:
        font = self.theme.strong if weight == STRONG else self.theme.regular
        width = font.width(text, size)
        left = x - {"start": 0, "middle": width / 2, "end": width}[anchor]
        self.body.append(
            f'<text x="{x:.2f}" y="{y:.2f}" font-family={quoteattr(font.family)} '
            f'font-size="{size:g}" font-weight="{weight}" text-anchor="{anchor}" '
            f'fill="{colour}">{escape(text)}</text>')
        glyphs = "".join(f'<path transform="{t}" d="{d}"/>'
                         for t, d in font.outline(text, size, left, y))
        self.outlined.append(f'<g fill="{colour}">{glyphs}</g>')

    def _edge(self, k: int) -> None:
        edge, route = self.graph.edges[k], self.layout.routes[k]
        colors, active = self.theme.colors, self._on_path(k)
        colour = self._faded(
            colors["edge_structural"] if edge.structural and not active else colors["edge"], active)
        ink = self._faded(colors["muted"] if edge.structural and not active else colors["text"],
                          active)
        width = self.theme.edge["width"] * (1.5 if active else 1)

        axis = 1 if self.vertical else 0
        sign = -1 if route.reversed else 1
        head = 5.2 + width

        def along(point, offset):
            p = list(point)
            p[axis] += sign * offset
            return tuple(p)

        def reach(i, leading):
            # Account for stack offset on folded nodes.
            back = abs(self._stack(self.graph.nodes[i])[axis])
            return self.r + 2 + (back if leading == (sign > 0) else 0)

        def lead(i, neighbour):
            climb = self.at[neighbour][1 - axis] - self.at[i][1 - axis]
            return self.layout.boxes[i].clearance(climb)

        start = along(self.at[route.source], reach(route.source, False))
        tip = along(self.at[route.target], -reach(route.target, True))
        end = along(tip, -head + 0.4)
        # Split edge path into two strokes around the label box.
        runs, waypoints = [[start]], [0, 0]
        if extra := lead(route.source, route.via[0]):
            runs[0].append(along(start, extra))
        first = len(runs[0])
        for d in route.via:
            if d == route.label:
                half = self.layout.boxes[d].before
                runs[-1].append(along(self.at[d], -half))
                runs.append([along(self.at[d], half)])
            else:
                runs[-1].append(self.at[d])
                waypoints[len(runs) - 1] += 1
        if extra := lead(route.target, route.via[-1]):
            runs[-1].append(along(end, -extra))
        runs[-1].append(end)
        ends = {route.source, route.target, route.label}
        spans = [slice(first, first + waypoints[0]), slice(1, 1 + waypoints[1])]
        d = "".join(self._curve(self._relax(run, span, axis, ends), axis)
                    for run, span in zip(runs, spans))
        self._both(f'<path d="{d}" fill="none" stroke="{colour}" stroke-width="{width:g}"/>')

        wing = 2.3 + width / 2
        base, notch = along(tip, -head), along(tip, -head + 1.4)
        a, b = list(base), list(base)
        a[1 - axis] -= wing
        b[1 - axis] += wing
        self._both('<path d="M{:.2f} {:.2f}L{:.2f} {:.2f}L{:.2f} {:.2f}L{:.2f} {:.2f}Z" '
                   'fill="{}"/>'.format(*tip, *a, *notch, *b, colour))

        x, y = self.at[route.label]
        size, lines = self.theme.text["edge"], self.edge_text[k]
        top = y - len(lines) * size * LINE / 2
        for j, line in enumerate(lines):
            self._text(x, top + (j + 0.5) * size * LINE + size * 0.35, line, size, REGULAR, ink,
                       "middle")

    def _relax(self, points, via: slice, axis: int, ends: set[str]):
        """Remove intermediate waypoints if a direct curve clears all boxes."""
        direct = points[: via.start] + points[via.stop:]
        return direct if len(direct) < len(points) and self._clear(direct, axis, ends) else points

    def _clear(self, points, axis: int, ends: set[str]) -> bool:
        other, trail = 1 - axis, []
        for p, q in zip(points, points[1:]):
            for step in range(33):
                t = step / 32
                ease = 3 * t * t - 2 * t * t * t
                bend = 1.5 * t * (1 - t) ** 2 + 1.5 * t * t * (1 - t) + t ** 3
                spot = [0.0, 0.0]
                spot[axis] = p[axis] + (q[axis] - p[axis]) * bend
                spot[other] = p[other] + (q[other] - p[other]) * ease
                trail.append(spot)
        for n, box in self.layout.boxes.items():
            if n[0] == "\0" and box.parts == [] and box.above <= 2:
                continue
            x, y = self.at[n]
            rects = box.rects()
            if n in ends:
                rects = rects[1:]
            for a, b, c, d in rects:
                if self.vertical:
                    a, b, c, d = c, d, a, b
                if any(a - 3 < px - x < b + 3 and c - 3 < py - y < d + 3 for px, py in trail):
                    return False
        return True

    def _curve(self, points: list[tuple[float, float]], axis: int) -> str:
        """Monotone cubic Bezier path with flat end tangents."""
        other = 1 - axis
        slopes = [(b[other] - a[other]) / (b[axis] - a[axis] or 1e-6)
                  for a, b in zip(points, points[1:])]
        tangents = [0.0]
        for before, after in zip(slopes, slopes[1:]):
            tangents.append(0.0 if before * after <= 0 else 2 * before * after / (before + after))
        tangents.append(0.0)
        d = [f"M{points[0][0]:.2f} {points[0][1]:.2f}"]
        for k, (p, q) in enumerate(zip(points, points[1:])):
            if abs(slopes[k]) < 0.004 and not tangents[k] and not tangents[k + 1]:
                d.append(f"L{q[0]:.2f} {q[1]:.2f}")
                continue
            steep = not tangents[k] and not tangents[k + 1]
            third = (q[axis] - p[axis]) * (0.5 if steep else 1 / 3)
            a, b = list(p), list(q)
            a[axis] += third
            a[other] += third * tangents[k]
            b[axis] -= third
            b[other] -= third * tangents[k + 1]
            d.append("C" + " ".join(f"{v:.2f}" for v in (*a, *b, *q)))
        return "".join(d)

    def _node(self, i: str) -> None:
        n, (x, y), colors = self.graph.nodes[i], self.at[i], self.theme.colors
        active = i in self.options.highlight
        role = "target" if i in self.options.target else (
            "start" if i in self.options.start else "")
        ring = self.theme.node["shape"] == "ring"
        fill = self._faded(self.theme.kind_colour(n.kind) if ring or not role else colors[role],
                           active)
        outline = self._faded(colors[role] if role else colors["text"], active) if ring else None
        paper = self.paper if self.paper != "none" else "#ffffff"

        dx, dy = self._stack(n)
        for step in (2, 1) if n.members else ():
            self._disc(x + dx * step / 2, y + dy * step / 2, mix(fill, paper, 0.28 * step),
                       mix(outline, paper, 0.28 * step) if outline else None, paper)
        self._disc(x, y, fill, outline, paper if n.members else None, 0.24 if role else 0.13)
        self._icon(n.kind, x, y, self.r * 1.02, self._faded(colors["icon"], active)
                   if self.path and ring else colors["icon"])
        if n.tier_zero:
            offset = self.r * 0.74
            bx, by, br = x + offset, y - offset, self.r * 0.36
            badge = self._faded(colors["text"], active)
            self._both(f'<circle cx="{bx:.2f}" cy="{by:.2f}" r="{br:.2f}" fill="{badge}" '
                       f'stroke="{paper}" stroke-width="1"/>')
            self._icon("tier-zero", bx, by, br * 1.15, paper)

        label, side = self.labels[i], self.sides[i]
        text = self.theme.text
        if side == "below":
            tx, top, anchor = x, y + self.r + 4, "middle"
        else:
            tx = x + (self.r + 6 if side == "right" else -self.r - 6)
            top, anchor = y - label.height / 2, "start" if side == "right" else "end"
        ink = self._faded(colors["text"], active)
        for line in label.name:
            if n.redacted and not n.members:
                left = tx - {"start": 0, "middle": 27, "end": 54}[anchor]
                self._both(f'<rect x="{left:.2f}" y="{top + 1.5:.2f}" width="54" '
                           f'height="{text["name"] * LINE - 2.5:.2f}" fill="{ink}"/>')
            else:
                self._text(tx, top + text["name"] * 0.95, line, text["name"], STRONG, ink, anchor)
            top += text["name"] * LINE
        for line in label.details:
            self._text(tx, top + text["detail"] * 0.95, line, text["detail"], REGULAR,
                       self._faded(colors["muted"], active), anchor)
            top += text["detail"] * LINE
        block = tx - {"start": 0, "middle": label.width / 2, "end": label.width}[anchor]
        for offset, names in label.columns:
            for row, name in enumerate(names):
                self._text(block + offset, top + 2 + text["detail"] * (0.95 + row * LINE), name,
                           text["detail"], REGULAR, self._faded(colors["muted"], active), "start")

    def _disc(self, x, y, fill, outline, halo, ring=0.13) -> None:
        r = self.r
        stroke, width = (outline, r * ring) if outline else (halo or "none", 1.0)
        inner = r - width / 2 if outline else r
        attributes = f'fill="{fill}" stroke="{stroke}" stroke-width="{width:g}"'
        if self.theme.node["shape"] == "square":
            self._both(f'<rect x="{x - inner:.2f}" y="{y - inner:.2f}" width="{2 * inner:.2f}" '
                       f'height="{2 * inner:.2f}" rx="{r * 0.22:.2f}" {attributes}/>')
        else:
            self._both(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="{inner:.2f}" {attributes}/>')

    def _icon(self, kind: str, x: float, y: float, extent: float, colour: str) -> None:
        w, h, d = ICONS.get(kind) or ICONS["*"]
        s = extent / max(w, h) * (1.12 if w > h else 1)
        self._both(f'<path transform="translate({x - w * s / 2:.2f} {y - h * s / 2:.2f}) '
                   f'scale({s:.5f})" fill="{colour}" d="{d}"/>')
