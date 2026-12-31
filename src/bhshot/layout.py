"""Layered Sugiyama-style graph layout on abstract rank and cross axes.

Edge labels are inserted as dummy nodes so they participate in crossing
reduction and overlap removal.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field


SPINE = 100.0  # edge weight multiplier keeping spine paths straight


@dataclass
class Box:
    """Bounding extents from node centre (before/after along rank, above/below across)."""

    before: float
    after: float
    above: float
    below: float
    parts: list[tuple[float, float, float, float]] = field(default_factory=list)
    lead: float = 0  # initial straight segment before bending, to clear label text

    def clearance(self, climb: float) -> float:
        return self.lead if abs(climb) > self.after * 0.6 else 0

    def rects(self) -> list[tuple[float, float, float, float]]:
        return self.parts or [(-self.before, self.after, -self.above, self.below)]


@dataclass
class Route:
    source: str
    target: str
    label: str
    via: list[str]
    reversed: bool


@dataclass
class Layout:
    rank: dict[str, float]
    cross: dict[str, float]
    routes: list[Route]
    boxes: dict[str, Box]


def arrange(
    nodes: dict[str, Box],
    edges: list[tuple[str, str, Box]],
    *,
    first: set[str] = frozenset(),
    last: set[str] = frozenset(),
    spine: list[str] = (),
    gap_rank: float = 10,
    gap_cross: float = 14,
) -> Layout:
    order = list(nodes)
    flipped = _back_edges(order, edges, first, last)
    directed = [(t, s) if i in flipped else (s, t) for i, (s, t, _) in enumerate(edges)]
    level = _levels(order, directed, first, last)

    boxes = dict(nodes)
    layers: dict[int, list[str]] = defaultdict(list)
    for n in order:
        layers[2 * level[n]].append(n)
    links: list[tuple[str, str, float]] = []
    routes = []
    on_spine = set(zip(spine, spine[1:]))
    leaving, arriving = defaultdict(int), defaultdict(int)
    for a, b in directed:
        leaving[a] += 1
        arriving[b] += 1
    for i, ((a, b), (s, t, box)) in enumerate(zip(directed, edges)):
        lo, hi = 2 * level[a], 2 * level[b]
        middle = lo + 1 if hi - lo == 2 else (lo + hi) // 2 | 1
        via, previous = [], a
        on = (s, t) in on_spine
        straight = SPINE if on else 1.0
        share_out, share_in = (1, 1) if on else (leaving[a], arriving[b])
        for r in range(lo + 1, hi):
            d = f"\0{i}:{r}"
            boxes[d] = box if r == middle else Box(0, 0, 2, 2)
            layers[r].append(d)
            via.append(d)
            links.append((previous, d, straight * (6 if previous != a else 3 / share_out)))
            previous = d
        links.append((previous, b, straight * 3 / share_in))
        routes.append(Route(s, t, f"\0{i}:{middle}", via[::-1] if i in flipped else via,
                            i in flipped))

    rows = [layers[r] for r in sorted(layers)]
    _order(rows, links)
    cross = _place(rows, links, boxes, gap_cross)
    along = _pack(rows, links, cross, boxes, gap_rank)
    return Layout(along, cross, routes, boxes)


def _back_edges(order, edges, first, last) -> set[int]:
    """Return indices of feedback edges to reverse to make the graph acyclic."""
    out, indegree = defaultdict(list), defaultdict(int)
    for s, t, _ in edges:
        out[s].append(t)
        indegree[t] += 1
    starts = sorted(order, key=lambda n: (n in last, n not in first, indegree[n] > 0))
    seen, finished = set(), []
    for root in starts:
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(out[root]))]
        while stack:
            node, successors = stack[-1]
            for m in successors:
                if m not in seen:
                    seen.add(m)
                    stack.append((m, iter(out[m])))
                    break
            else:
                finished.append(node)
                stack.pop()
    position = {n: k for k, n in enumerate(reversed(finished))}
    return {i for i, (s, t, _) in enumerate(edges) if position[s] > position[t]}


def _topological(order, directed) -> list[str]:
    out, indegree = defaultdict(list), dict.fromkeys(order, 0)
    for a, b in directed:
        out[a].append(b)
        indegree[b] += 1
    ready = [n for n in order if not indegree[n]]
    for n in ready:
        for m in out[n]:
            indegree[m] -= 1
            if not indegree[m]:
                ready.append(m)
    return ready


def _levels(order, directed, first, last) -> dict[str, int]:
    before, after = defaultdict(list), defaultdict(list)
    for a, b in directed:
        after[a].append(b)
        before[b].append(a)
    topological = _topological(order, directed)
    level: dict[str, int] = {}
    for n in topological:
        level[n] = max((level[p] + 1 for p in before[n]), default=0)
    depth = max(level.values(), default=0)
    pinned = {n for n in last if not after[n]} | {n for n in first if not before[n]}
    for n in last & pinned:
        level[n] = depth
    # Compact node levels toward neighbours without violating topological order.
    for _ in range(8):
        for n in topological[::-1] + topological:
            if n in pinned:
                continue
            lo = max((level[p] + 1 for p in before[n]), default=None)
            hi = min((level[s] - 1 for s in after[n]), default=None)
            if lo is None and hi is None:
                continue
            if lo is None:
                level[n] = hi
            elif hi is None:
                level[n] = lo
            elif len(after[n]) > len(before[n]):
                level[n] = hi
            elif len(after[n]) < len(before[n]):
                level[n] = lo
    base = min(level.values(), default=0)
    return {n: v - base for n, v in level.items()}


def _order(rows, links) -> None:
    """Minimise edge crossings via alternating barycentre sweeps."""
    up, down = defaultdict(list), defaultdict(list)
    for a, b, _ in links:
        down[a].append(b)
        up[b].append(a)

    def crossings() -> int:
        total = 0
        for i in range(len(rows) - 1):
            position = {n: k for k, n in enumerate(rows[i + 1])}
            total += _inversions(
                [p for n in rows[i] for p in sorted(position[m] for m in down[n])]
            )
        return total

    def sweep(indices, adjacent, step) -> None:
        for i in indices:
            position = {n: k for k, n in enumerate(rows[i + step])}
            here = {n: k for k, n in enumerate(rows[i])}
            scale = len(rows[i + step]) / max(1, len(rows[i]))

            def key(n):
                around = [position[m] for m in adjacent[n]]
                return (sum(around) / len(around) if around else here[n] * scale, here[n])

            rows[i].sort(key=key)

    walk: dict[str, int] = {}
    for row in rows:
        for root in row:
            stack = [root]
            while stack:
                n = stack.pop()
                if n not in walk:
                    walk[n] = len(walk)
                    stack.extend(reversed(up[n] + down[n]))
    for row in rows:
        row.sort(key=walk.__getitem__)

    best, best_rows = crossings(), [list(r) for r in rows]
    for k in range(24):
        if not best:
            break
        if k % 2:
            sweep(range(len(rows) - 2, -1, -1), down, 1)
        else:
            sweep(range(1, len(rows)), up, -1)
        score = crossings()
        if score < best:
            best, best_rows = score, [list(r) for r in rows]
    for row, kept in zip(rows, best_rows):
        row[:] = kept


def _inversions(values: list[int]) -> int:
    if len(values) < 2:
        return 0
    size = max(values) + 1
    tree, total = [0] * (size + 1), 0
    for seen, v in enumerate(values):
        i, not_greater = v + 1, 0
        while i:
            not_greater += tree[i]
            i -= i & -i
        total += seen - not_greater
        i = v + 1
        while i <= size:
            tree[i] += 1
            i += i & -i
    return total


def _place(rows, links, boxes, gap) -> dict[str, float]:
    """Assign cross-axis coordinates using weighted isotonic regression per layer."""
    near = defaultdict(list)
    row_of = {n: i for i, row in enumerate(rows) for n in row}
    for a, b, w in links:
        near[a].append((b, w))
        near[b].append((a, w))
    offsets, cross = [], {}
    for row in rows:
        at, line = 0.0, []
        for k, n in enumerate(row):
            if k:
                previous = row[k - 1]
                both_labels = n[0] == "\0" and previous[0] == "\0"
                at += boxes[previous].below + boxes[n].above + gap * (0.6 if both_labels else 1)
            line.append(at)
        offsets.append(line)
        for n, v in zip(row, line):
            cross[n] = v - at / 2

    def settle(i, side) -> None:
        want, weight = [], []
        for n, offset in zip(rows[i], offsets[i]):
            pulls = [(cross[m], w) for m, w in near[n] if not side or (row_of[m] - i) * side > 0]
            total = sum(w for _, w in pulls)
            goal = sum(v * w for v, w in pulls) / total if total else cross[n]
            want.append(goal - offset)
            weight.append(total or 0.01)
        for n, offset, v in zip(rows[i], offsets[i], _isotonic(want, weight)):
            cross[n] = v + offset

    for _ in range(12):
        for i in range(1, len(rows)):
            settle(i, -1)
        for i in range(len(rows) - 2, -1, -1):
            settle(i, 1)
    for _ in range(max(20, 120_000 // max(1, len(row_of)))):
        before = dict(cross)
        for i in range(len(rows)):
            settle(i, 0)
        if max(abs(cross[n] - v) for n, v in before.items()) < 0.02:
            break
    _level_off(rows, links, near, row_of, boxes, cross, gap)
    return cross


def _level_off(rows, links, near, row_of, boxes, cross, gap) -> None:
    """Snap nearly aligned neighbours to remove slight bends."""
    def move(i, k, goals) -> None:
        row, n = rows[i], rows[i][k]
        space = 2 if n[0] == "\0" else gap - 0.1
        above = cross[row[k - 1]] + boxes[row[k - 1]].below + space if k else float("-inf")
        below = (cross[row[k + 1]] - boxes[row[k + 1]].above - space
                 if k + 1 < len(row) else float("inf"))
        for v in sorted(goals, key=lambda v: abs(v - cross[n])):
            if v - boxes[n].above >= above and v + boxes[n].below <= below:
                cross[n] = v
                return

    spine = {b: a for a, b, w in links if w >= SPINE}
    for i, row in enumerate(rows):
        for k, n in enumerate(row):
            if n in spine:
                move(i, k, [cross[spine[n]]])
    for i, row in enumerate(rows):
        for k, n in enumerate(row):
            if n in spine or n in spine.values() or (n[0] != "\0" and len(near[n]) == 1):
                continue
            move(i, k, [cross[m] for m, _ in near[n]
                        if row_of[m] < i and abs(cross[m] - cross[n]) < 7])
    for i, row in enumerate(rows):
        for k, n in enumerate(row):
            if n[0] == "\0" and n not in spine:
                # Align edge label with a degree-1 endpoint.
                move(i, k, [cross[m] for m, _ in near[n] if sum(
                    (row_of[o] - row_of[m]) * (i - row_of[m]) > 0 for o, _ in near[m]) == 1])


def _isotonic(want, weight) -> list[float]:
    """Closest non-decreasing sequence to `want` (pool adjacent violators)."""
    blocks: list[tuple[float, float, int]] = []
    for v, w in zip(want, weight):
        block = (v, w, 1)
        while blocks and blocks[-1][0] > block[0]:
            v0, w0, n0 = blocks.pop()
            v1, w1, n1 = block
            block = ((v0 * w0 + v1 * w1) / (w0 + w1), w0 + w1, n0 + n1)
        blocks.append(block)
    return [v for v, _, n in blocks for _ in range(n)]


def _pack(rows, links, cross, boxes, gap) -> dict[str, float]:
    """Pack layers along the rank axis while respecting bounding-box clearances."""
    along: dict[str, float] = {}
    placed: list[tuple[float, float, float]] = []
    incoming = defaultdict(list)
    for a, b, _ in links:
        incoming[b].append(a)
    previous = -gap
    furthest = max((-r[0] for box in boxes.values() for r in box.rects()), default=0)
    for row in rows:
        at = previous + gap
        for n in row:
            for x0, _, y0, y1 in boxes[n].rects():
                for right, top, bottom in placed:
                    if top < cross[n] + y1 and bottom > cross[n] + y0:
                        at = max(at, right + gap - x0)
            for m in incoming[n]:
                # Add horizontal run proportional to vertical span for steep edges.
                climb = cross[n] - cross[m]
                run = min(44.0, 0.3 * abs(climb))
                run += boxes[m].clearance(climb) + boxes[n].clearance(-climb)
                at = max(at, along[m] + boxes[m].after + boxes[n].before + max(gap, run))
        for n in row:
            along[n] = at
            for _, x1, y0, y1 in boxes[n].rects():
                placed.append((at + x1, cross[n] + y0, cross[n] + y1))
        previous = at
        # Prune boxes too far left to collide with subsequent layers.
        placed = [p for p in placed if p[0] + gap + furthest > at + gap]
    return along
