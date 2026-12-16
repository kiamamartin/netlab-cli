"""Network maps: devices drawn where a network drawing would put them.

Routers are on top, switches below them, and hosts under the device they are
plugged into. A box is as wide as everything that hangs from it, so most
cables are straight lines. The others are

- side by side: a line between two neighbours,
- in the same row but further apart: a line over the top,
- to a second uplink: a line with two bends between the rows.

Where two cables cross, the vertical one is drawn whole.

The result is characters with a role (``"up"``, ``"router"``, ...), so this
module needs no terminal library; colours are up to the caller.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise, permutations

Cell = tuple[str, str]  # a character and its role

_MAX_ORDERED = 6  # siblings up to which every order is tried
_BOXES = {"router": "╭╮╰╯─│", "switch": "┏┓┗┛━┃"}
_HOST_BOX = "┌┐└┘─│"
# Horizontal, vertical, then the corners: right+down, left+down, right+up, left+up.
_SOLID, _DASHED, _PLAIN = "━┃┏┓┗┛", "╌╎┌┐└┘", "─│┌┐└┘"


@dataclass(frozen=True)
class MapDevice:
    name: str
    kind: str  # "router", "switch", or any kind of host


@dataclass(frozen=True)
class MapLink:
    """A cable; ``up`` is ``None`` when its state is not known."""

    source: str
    source_port: str
    destination: str
    destination_port: str
    up: bool | None = None

    @property
    def ends(self) -> tuple[str, str]:
        return self.source, self.destination

    def port(self, device: str) -> str:
        return self.source_port if device == self.source else self.destination_port


@dataclass(frozen=True)
class Drawing:
    """A map, and where things are on it as (column, line)."""

    lines: list[list[Cell]]
    # The cells of a cable from one end to the other, by (device, port) it starts at.
    cables: dict[tuple[str, str], list[tuple[int, int]]]
    devices: dict[str, tuple[int, int]]  # the middle of the top of each box


@dataclass(frozen=True)
class _Sizes:
    gap: int  # between boxes
    side_gap: int  # between boxes with a cable between them
    slot: int  # room for one port on the top or bottom of a box


class _Map:
    def __init__(
        self,
        devices: Sequence[MapDevice],
        links: Sequence[MapLink],
        here: str | None,
        compact: bool,
    ) -> None:
        self.devices = {device.name: device for device in devices}
        self.links = [link for link in links if link.source != link.destination]
        self.here = here
        self.compact = compact
        longest = max((len(p) for k in links for p in (k.source_port, k.destination_port)),
                      default=0)
        self.sizes = _Sizes(1, 3, 3) if compact else _Sizes(2, longest + 1, longest + 3)
        self.cells: dict[tuple[int, int], Cell] = {}
        self.courses: dict[tuple[str, str], list[tuple[int, int]]] = {}

        self.row = self._rows()
        self.children: dict[str, list[str]] = {name: [] for name in self.devices}
        self.tree_links: set[int] = set()
        roots = self._plant()
        self.roots = self._ordered(roots)
        for name, below in self.children.items():
            self.children[name] = self._ordered(below)
        self._classify()
        self._place()

    # --- Who goes where ----------------------------------------------------------

    def _neighbours(self, name: str) -> list[str]:
        return [
            link.destination if link.source == name else link.source
            for link in self.links
            if name in link.ends
        ]

    def _rows(self) -> dict[str, int]:
        fixed = {"router": 0, "switch": 1}
        rows = {d.name: fixed[d.kind] for d in self.devices.values() if d.kind in fixed}
        for device in self.devices.values():
            if device.kind not in fixed:
                above = [rows[n] for n in self._neighbours(device.name)
                         if self.devices[n].kind in fixed]
                rows[device.name] = max(above, default=1) + 1
        used = sorted(set(rows.values()))
        return {name: used.index(row) for name, row in rows.items()}

    def _plant(self) -> list[str]:
        """Hang every device under its first neighbour one row up."""
        roots = []
        for name in self.devices:
            for number, link in enumerate(self.links):
                if name not in link.ends:
                    continue
                other = link.destination if link.source == name else link.source
                if self.row[other] == self.row[name] - 1:
                    self.children[other].append(name)
                    self.tree_links.add(number)
                    break
            else:
                roots.append(name)
        return roots

    def _subtree(self, name: str) -> set[str]:
        return {name}.union(*(self._subtree(child) for child in self.children[name]))

    def _ordered(self, names: list[str]) -> list[str]:
        """Linked devices next to each other, otherwise as the lab lists them."""
        if not 2 < len(names) <= _MAX_ORDERED:
            return names
        trees = [self._subtree(name) for name in names]
        pairs = [
            (a, b)
            for link in self.links
            for a, tree in enumerate(trees)
            for b, other in enumerate(trees)
            if a != b and link.source in tree and link.destination in other
        ]
        if not pairs:
            return names

        def cost(order: tuple[int, ...]) -> tuple[int, int]:
            return (
                sum(abs(order.index(a) - order.index(b)) for a, b in pairs),
                sum(left > right for left, right in pairwise(order)),
            )

        return [names[i] for i in min(permutations(range(len(names))), key=cost)]

    def _classify(self) -> None:
        """Decide how each cable runs and which ports that needs."""
        in_row: dict[int, list[str]] = {}

        def visit(name: str) -> None:
            in_row.setdefault(self.row[name], []).append(name)
            for child in self.children[name]:
                visit(child)

        for root in self.roots:
            visit(root)
        self.in_row = in_row
        self.side: dict[frozenset[str], int] = {}
        self.over: list[int] = []
        self.bent: list[int] = []
        self.top: dict[str, list[int]] = {name: [] for name in self.devices}
        self.bottom: dict[str, list[int]] = {name: [] for name in self.devices}
        for number in sorted(self.tree_links):
            self.top[self._upper_lower(number)[1]].append(number)
        neighbours = {frozenset(p) for names in in_row.values() for p in pairwise(names)}
        for number, link in enumerate(self.links):
            pair = frozenset(link.ends)
            if number in self.tree_links:
                continue
            if self.row[link.source] != self.row[link.destination]:
                upper, lower = self._upper_lower(number)
                self.bent.append(number)
                self.bottom[upper].append(number)
                self.top[lower].append(number)
            elif pair in neighbours and pair not in self.side:
                self.side[pair] = number
            else:
                self.over.append(number)
                for name in link.ends:
                    self.top[name].append(number)

    def _upper_lower(self, number: int) -> tuple[str, str]:
        first, second = sorted(self.links[number].ends, key=self.row.__getitem__)
        return first, second

    # --- Columns -----------------------------------------------------------------

    def _gap(self, left: str, right: str) -> int:
        one, other = self._subtree(left), self._subtree(right)
        linked = any(len(pair & one) == 1 and len(pair & other) == 1 for pair in self.side)
        return self.sizes.side_gap if linked else self.sizes.gap

    def _group_width(self, names: list[str], extra: int) -> int:
        gaps = sum(self._gap(a, b) for a, b in pairwise(names))
        return sum(self.width[name] for name in names) + gaps + extra * self.sizes.slot

    def _measure(self, name: str) -> None:
        for child in self.children[name]:
            self._measure(child)
        device = self.devices[name]
        label = len(name) if self.compact else len(name) + 4
        box = max(label, 0 if self.compact else len(device.kind) + 2) + 2
        # The first port is in the middle and the others on alternating sides.
        ports = (2 * (len(self.top[name]) // 2) + 1) * self.sizes.slot
        below = self._group_width(self.children[name], len(self.bottom[name]))
        self.width[name] = max(box, ports if len(self.top[name]) > 1 else 0, below)

    def _put(self, name: str, left: int) -> None:
        self.left[name] = left
        middle = left + self.width[name] // 2
        for index, number in enumerate(self.top[name]):
            offset = (index + 1) // 2 * (1 if index % 2 else -1)
            self.top_port[name, number] = middle + offset * self.sizes.slot
        below = self._group_width(self.children[name], len(self.bottom[name]))
        x = self._put_row(self.children[name], left + (self.width[name] - below) // 2)
        for number in self.bottom[name]:
            self.bottom_port[number] = x + self.sizes.slot // 2
            x += self.sizes.slot

    def _put_row(self, names: list[str], x: int) -> int:
        for index, name in enumerate(names):
            if index:
                x += self._gap(names[index - 1], name)
            self._put(name, x)
            x += self.width[name]
        return x

    def _place(self) -> None:
        self.width: dict[str, int] = {}
        self.left: dict[str, int] = {}
        self.top_port: dict[tuple[str, int], int] = {}
        self.bottom_port: dict[int, int] = {}
        for root in self.roots:
            self._measure(root)
        self.right = self._put_row(self.roots, 0)
        # Two cables must not share a column between the same two rows.
        for number in self.bent:
            row = self.row[self._upper_lower(number)[0]]
            taken = {x for (name, _n), x in self.top_port.items() if self.row[name] == row + 1}
            taken |= {
                self.bottom_port[n]
                for n in self.bent
                if n != number and self.row[self._upper_lower(n)[0]] == row
            }
            while self.bottom_port[number] in taken:
                self.bottom_port[number] += 1

    # --- Drawing -----------------------------------------------------------------

    def _write(self, x: int, y: int, text: str, role: str) -> None:
        for offset, character in enumerate(text):
            self.cells[x + offset, y] = (character, role)

    @staticmethod
    def _look(link: MapLink) -> tuple[str, str, str]:
        """Line characters, port character and role."""
        if link.up is None:
            return _PLAIN, "", "cable"
        return (_SOLID, "●", "up") if link.up else (_DASHED, "○", "down")

    def _path(self, link: MapLink, start: str, *points: tuple[int, int]) -> None:
        """A cable from ``start`` through ``points``, each straight above or beside the last."""
        line, _port, role = self._look(link)
        course = [points[0]]
        for (x1, y1), (x2, y2) in pairwise(points):
            steps = max(abs(x2 - x1), abs(y2 - y1))
            course += [
                (x1 + (x2 - x1) * n // steps, y1 + (y2 - y1) * n // steps)
                for n in range(1, steps + 1)
            ]
        end = link.destination if start == link.source else link.source
        self.courses[start, link.port(start)] = course
        self.courses[end, link.port(end)] = course[::-1]
        for (x1, y1), (x2, y2) in pairwise(points):
            if y1 == y2:
                for x in range(min(x1, x2), max(x1, x2) + 1):
                    self.cells.setdefault((x, y1), (line[0], role))
            else:
                for y in range(min(y1, y2), max(y1, y2) + 1):
                    self.cells[x1, y] = (line[1], role)
        for before, (x, y), after in zip(points, points[1:], points[2:], strict=False):
            right = max(before[0], after[0]) > x
            down = max(before[1], after[1]) > y
            self.cells[x, y] = (line[2 + (not right) + 2 * (not down)], role)

    def _end(self, link: MapLink, device: str, x: int, y: int) -> None:
        _line, port, role = self._look(link)
        if port:
            self._write(x, y, port, role)
        if not self.compact:
            self._write(x + 2, y, link.port(device), "label")

    def draw(self) -> Drawing:
        rows = len(self.in_row)
        box_height = 3 if self.compact else 4
        ends = 1 if self.compact else 2
        tracks: dict[int, list[int]] = {row: [] for row in range(rows + 1)}
        for number in self.over:
            tracks[self.row[self.links[number].source]].append(number)
        for number in self.bent:
            upper, lower = (self.row[name] for name in self._upper_lower(number))
            tracks[upper + 1].append(number)
            if lower > upper + 1:
                tracks[lower].append(number)
        box_top: dict[int, int] = {}
        track_row: dict[tuple[int, int], int] = {}
        y = 0
        for row in range(rows):
            y += ends if row else 0
            for number in tracks[row]:
                track_row[row, number] = y
                y += 1
            y += 1 if row or tracks[row] else 0
            box_top[row] = y
            y += box_height

        gutter = self.right + 1 + (0 if self.compact else self.sizes.slot)
        # Straight cables last, so that they stay whole.
        for number in self.over:
            link = self.links[number]
            row = self.row[link.source]
            track, port = track_row[row, number], box_top[row] - 1
            x1, x2 = (self.top_port[name, number] for name in link.ends)
            self._path(link, link.source, (x1, port), (x1, track), (x2, track), (x2, port))
        for number in self.bent:
            link = self.links[number]
            upper, lower = self._upper_lower(number)
            start = (self.bottom_port[number], box_top[self.row[upper]] + box_height)
            end = (self.top_port[lower, number], box_top[self.row[lower]] - 1)
            first = track_row[self.row[upper] + 1, number]
            last = track_row[self.row[lower], number]
            if first == last:
                self._path(link, upper, start, (start[0], first), (end[0], first), end)
            else:
                self._path(
                    link, upper, start, (start[0], first), (gutter, first), (gutter, last),
                    (end[0], last), end,
                )
                gutter += 2
        for number in self.tree_links:
            upper, lower = self._upper_lower(number)
            x = self.top_port[lower, number]
            self._path(
                self.links[number],
                upper,
                (x, box_top[self.row[upper]] + box_height),
                (x, box_top[self.row[lower]] - 1),
            )

        for (name, number), x in self.top_port.items():
            self._end(self.links[number], name, x, box_top[self.row[name]] - 1)
            if number in self.over:
                continue
            upper = self._upper_lower(number)[0]
            start = self.bottom_port.get(number, x)
            self._end(self.links[number], upper, start, box_top[self.row[upper]] + box_height)
        for name in self.devices:
            self._box(name, box_top[self.row[name]], box_height)
        for pair, number in self.side.items():
            self._side_cable(pair, self.links[number], box_top)
        lines = self._lines()
        first = min((x for x, _y in self.cells), default=0)
        return Drawing(
            lines,
            {end: [(x - first, y) for x, y in way] for end, way in self.courses.items()},
            {
                name: (self.left[name] + self.width[name] // 2 - first, box_top[self.row[name]])
                for name in self.devices
            },
        )

    def _box(self, name: str, top: int, height: int) -> None:
        device = self.devices[name]
        here = name == self.here
        role = device.kind if device.kind in _BOXES else "host"
        frame = "here" if here else role
        tl, tr, bl, br, across, down = _BOXES.get(device.kind, _HOST_BOX)
        left, inner = self.left[name], self.width[name] - 2
        self._write(left, top, tl + across * inner + tr, frame)
        for y in range(top + 1, top + height - 1):
            self._write(left, y, down + " " * inner + down, frame)
        self._write(left, top + height - 1, bl + across * inner + br, frame)
        title = f"▶ {name}" if here and not self.compact else name
        self._write(left + 1 + (inner - len(title)) // 2, top + 1, title, f"{frame} name")
        if not self.compact:
            kind_left = left + 1 + (inner - len(device.kind)) // 2
            self._write(kind_left, top + 2, device.kind, "label")

    def _side_cable(
        self, pair: frozenset[str], link: MapLink, box_top: dict[int, int]
    ) -> None:
        left, right = sorted(pair, key=self.left.__getitem__)
        top = box_top[self.row[left]]
        start, stop = self.left[left] + self.width[left], self.left[right] - 1
        self._path(link, left, (start, top + 1), (stop, top + 1))
        _line, port, role = self._look(link)
        if port:
            self._write(start, top + 1, port, role)
            self._write(stop, top + 1, port, role)
        if not self.compact:
            # The near port above the line and the far one below it.
            self._write(start, top, link.port(left), "label")
            far = link.port(right)
            self._write(stop + 1 - len(far), top + 2, far, "label")

    def _lines(self) -> list[list[Cell]]:
        if not self.cells:
            return []
        first = min(x for x, _y in self.cells)
        lines = []
        for y in range(max(y for _x, y in self.cells) + 1):
            last = max((x for x, row in self.cells if row == y), default=first - 1)
            lines.append([self.cells.get((x, y), (" ", "")) for x in range(first, last + 1)])
        return lines


def draw_map(
    devices: Sequence[MapDevice],
    links: Sequence[MapLink],
    *,
    here: str | None = None,
    compact: bool = False,
) -> Drawing:
    """Draw the network.

    ``here`` marks the device in use. ``compact`` leaves out device kinds and
    port names, for places with little room.
    """
    return _Map(devices, links, here, compact).draw()


__all__ = ["Cell", "Drawing", "MapDevice", "MapLink", "draw_map"]
