"""Search positions and orientations using pad, face, access and transition constraints."""
import argparse
import hashlib
import json
from itertools import product
from pathlib import Path

import numpy as np


class NoPlacement(ValueError):
    pass


def faces(side):
    if side not in ("top", "bottom", "both"):
        raise ValueError(f"无效板面 {side}")
    return {"top", "bottom"} if side == "both" else {side}


def obstacle_items(data):
    for row in data["obstacles"]:
        if isinstance(row, dict):
            yield box4(row["bounds"]), faces(row.get("side", "both"))
        else:
            yield box4(row), faces("both")


def rotate(x, y, turn, side="top"):
    if side == "bottom":
        y = -y
    return ((x, y), (-y, x), (-x, -y), (y, -x))[turn]


def rotated_bounds(bounds, turn, side="top"):
    x0, y0, x1, y1 = bounds
    a, b = rotate(x0, y0, turn, side)
    c, d = rotate(x1, y1, turn, side)
    return np.array([min(a, c), min(b, d), max(a, c), max(b, d)])


def overlaps(boxes, box, gap):
    return ((boxes[:, 0] < box[2] + gap) & (boxes[:, 2] > box[0] - gap)
            & (boxes[:, 1] < box[3] + gap) & (boxes[:, 3] > box[1] - gap))


def box4(values):
    bounds = np.array(values, dtype=float)
    if bounds.shape != (4,) or not np.isfinite(bounds).all() or np.any(bounds[:2] >= bounds[2:]):
        raise ValueError(f"Invalid rectangular envelope: {values}")
    return bounds


def tool_bounds(part):
    """Local left/bottom/right/top access beyond the footprint, before rotation."""
    margin = np.asarray(part.get("access_mm", [0, 0, 0, 0]), dtype=float)
    if margin.shape != (4,) or not np.isfinite(margin).all() or np.any(margin < 0):
        raise ValueError("access_mm must contain four non-negative finite distances")
    return box4(part["bounds"]) + margin * [-1, -1, 1, 1]


class Search:
    def __init__(self, data):
        self.data = data
        self.parts = data["parts"]
        self.refs = list(self.parts)
        self.options, self.sides = {}, {}
        for ref, part in self.parts.items():
            allowed = part.get("sides", [part.get("side", "top")])
            if not allowed or len(set(allowed)) != len(allowed) or not set(allowed) <= {"top", "bottom"}:
                raise ValueError(f"无效候选板面 {ref}")
            self.sides[ref] = allowed[0]
            if len(allowed) > 1:
                self.options[ref] = allowed
        if self.options:
            return
        self.transitions = {}
        for via in data.get("transitions", []):
            if (not via.get("id") or not via.get("net") or len(via["xy"]) != 2
                    or not np.isfinite(via["xy"]).all() or not np.isfinite(via["diameter_mm"]) or via["diameter_mm"] <= 0):
                raise ValueError("需给出贯穿两面的同网过孔、孔盘直径和坐标")
            self.transitions.setdefault(via["net"], []).append(via["xy"])
        self.poses = {}
        self.boxes = {}
        self.pool = {}
        self.paths = data["paths"]
        region = box4(data["region"])
        step, gap = data["grid_mm"], data["gap_mm"]
        if not np.isfinite([step, gap]).all() or step <= 0 or gap < 0:
            raise ValueError("Invalid grid or clearance")
        obstacles = list(obstacle_items(data))
        xs, ys = np.meshgrid(np.arange(region[0], region[2], step), np.arange(region[1], region[3], step))
        grid = np.column_stack((xs.ravel(), ys.ravel()))
        for ref, part in self.parts.items():
            bounds = box4(part["bounds"])
            side = self.sides[ref]
            occupied = faces("both" if part.get("through") else side)
            choices = []
            for turn in part.get("turns", [0, 1, 2, 3]):
                if turn not in (0, 1, 2, 3):
                    raise ValueError(f"Invalid quarter turn: {ref}")
                points = grid
                if part.get("start") and turn == part["start"][2]:
                    points = np.vstack((grid, part["start"][:2]))
                boxes = np.tile(points, (1, 2)) + rotated_bounds(bounds, turn, side)
                access = np.tile(points, (1, 2)) + rotated_bounds(tool_bounds(part), turn, side)
                legal = (access[:, :2] >= region[:2]).all(axis=1) & (access[:, 2:] <= region[2:]).all(axis=1)
                if "max_shift_mm" in part:
                    radius = float(part["max_shift_mm"])
                    if not np.isfinite(radius) or radius < 0 or not part.get("start"):
                        raise ValueError(f"Invalid displacement limit for {ref}")
                    legal &= np.linalg.norm(points - part["start"][:2], axis=1) <= radius
                for obstacle, layers in obstacles:
                    if not occupied.intersection(layers):
                        continue
                    legal &= ~overlaps(boxes, obstacle, gap)
                    legal &= ~overlaps(access, obstacle, 0)
                choices.append(np.column_stack((points, np.full(len(points), turn), boxes, access))[legal])
            self.pool[ref] = np.vstack(choices)
            if not len(self.pool[ref]):
                raise NoPlacement(f"No legal slot for {ref}")
        if not data["profiles"] or len({p["name"] for p in self.paths}) != len(self.paths):
            raise ValueError("Supply distinct path names and at least one objective profile")
        if not self.refs or not self.paths:
            raise ValueError("Supply movable components and electrical objectives")
        for path in self.paths:
            pins = path["pins"]
            if len(pins) < (3 if path.get("loop") else 2):
                raise ValueError(f"Too few pads in {path['name']}")
            for name in pins:
                ref, pin = name.rsplit(".", 1)
                record = self.parts[ref]["pads"][pin] if ref in self.parts else data["anchors"][name]
                if not np.isfinite(record[:2]).all() or not record[2]:
                    raise ValueError(f"Missing pad geometry or net: {name}")
            edges = list(zip(pins, pins[1:]))
            if path.get("loop"):
                edges.append((pins[-1], pins[0]))
            for a, b in edges:
                ra, pa = a.rsplit(".", 1)
                rb, pb = b.rsplit(".", 1)
                def net(ref, pin, name):
                    return self.parts[ref]["pads"][pin][2] if ref in self.parts else data["anchors"][name][2]
                if ra != rb and net(ra, pa, a) != net(rb, pb, b):
                    raise ValueError(f"Different nets across components: {a}, {b}")
        groups = {p["group"] for p in self.paths}
        for name, weights in data["profiles"].items():
            if set(weights) != groups or not all(np.isfinite(w) and w > 0 for w in weights.values()):
                raise ValueError(f"Invalid objective weights in {name}")

    def feasible(self, ref):
        pool = self.pool[ref]
        mask = np.ones(len(pool), dtype=bool)
        for other, box in self.boxes.items():
            same_face = self.sides[ref] == self.sides[other] or self.parts[ref].get("through") or self.parts[other].get("through")
            if other != ref and same_face:
                mask &= ~overlaps(pool[:, 3:7], box[:4], self.data["gap_mm"])
                mask &= ~overlaps(pool[:, 7:], box[:4], 0)
                mask &= ~overlaps(pool[:, 3:7], box[4:], 0)
        return pool[mask]

    def assign(self, ref, row):
        self.poses[ref] = (float(row[0]), float(row[1]), int(row[2]))
        self.boxes[ref] = row[3:]

    def pad(self, name, ref, rows):
        owner, pin = name.rsplit(".", 1)
        if owner not in self.parts:
            return self.data["anchors"][name][:2]
        dx, dy = self.parts[owner]["pads"][pin][:2]
        if owner == ref:
            offsets = np.array([rotate(dx, dy, t, self.sides[owner]) for t in range(4)])
            moved = rows[:, :2] + offsets[rows[:, 2].astype(int)]
            return moved[:, 0], moved[:, 1]
        x, y, t = self.poses[owner]
        dx, dy = rotate(dx, dy, t, self.sides[owner])
        return x + dx, y + dy

    def measure(self, path, ref=None, rows=None):
        points = [self.pad(n, ref, rows) for n in path["pins"]]
        legs = list(zip(points, points[1:]))
        if path.get("loop"):
            legs.append((points[-1], points[0]))
        pins = path["pins"]
        names = pins + (pins[:1] if path.get("loop") else [])
        length = 0.
        for ((x, y), (u, v)), a, b in zip(legs, names, names[1:]):
            ra, pa = a.rsplit(".", 1)
            rb = b.rsplit(".", 1)[0]
            sa = self.sides.get(ra, self.data.get("anchor_sides", {}).get(a, "top"))
            sb = self.sides.get(rb, self.data.get("anchor_sides", {}).get(b, "top"))
            if sa == sb:
                length += np.hypot(x-u, y-v)
                continue
            net = self.parts[ra]["pads"][pa][2] if ra in self.parts else self.data["anchors"][a][2]
            sites = self.transitions.get(net, [])
            if not sites:
                raise NoPlacement(f"跨面连接 {a} → {b} 缺少 {net} 的贯穿过孔")
            z = self.data.get("board_thickness_mm")
            if z is None or not np.isfinite(z) or z <= 0:
                raise ValueError("跨面路径需要正的 board_thickness_mm")
            length += np.minimum.reduce([np.hypot(x-i,y-j) + np.hypot(u-i,v-j) + z for i,j in sites])
        area = 0.
        if path.get("loop"):
            x = np.broadcast_arrays(*[p[0] for p in points])
            y = np.broadcast_arrays(*[p[1] for p in points])
            area = np.ptp(x, axis=0) * np.ptp(y, axis=0)
        return length, area

    def cost(self, path, weights, ref=None, choices=None):
        length, area = self.measure(path, ref, choices)
        return weights[path["group"]] * (length + np.sqrt(area))

    def solve(self, weights, seed, restarts):
        if self.options:
            best = None
            failures = []
            for sides in product(*self.options.values()):
                parts = dict(self.parts)
                for ref, side in zip(self.options, sides):
                    parts[ref] = dict(parts[ref], sides=[side])
                try:
                    plan = Search(dict(self.data, parts=parts)).solve(weights, seed, restarts)
                except NoPlacement as exc:
                    failures.append(str(exc))
                    continue
                if best is None or plan["cost"] < best["cost"]:
                    best = plan
            if best is None:
                raise NoPlacement(f"没有可行的板面组合 {failures[:3]}")
            return best
        rng = np.random.default_rng(seed)
        best = None
        for attempt in range(restarts):
            self.poses, self.boxes = {}, {}
            # Place the largest parts first during initialization. Later passes optimize every part.
            def size(ref):
                x0, y0, x1, y1 = self.parts[ref]["bounds"]
                return (x1 - x0) * (y1 - y0)
            order = sorted(self.refs, key=size, reverse=True)
            while order:
                if any("access_mm" in p for p in self.parts.values()):
                    # In dense assemblies a smaller part can have the last available slot.
                    slots = {ref: self.feasible(ref) for ref in order}
                    ref = min(order, key=lambda name: len(slots[name]))
                    choices = slots[ref]
                else:
                    ref = order[0]
                    choices = self.feasible(ref)
                order.remove(ref)
                if not len(choices):
                    break
                index = int(rng.integers(len(choices)))
                start = self.parts[ref].get("start")
                if attempt == 0 and start is not None:
                    match = np.flatnonzero(np.all(np.isclose(choices[:, :3], start, atol=1e-8, rtol=0), axis=1))
                    if len(match):
                        index = match[0]
                self.assign(ref, choices[index])
            if len(self.poses) != len(self.refs):
                continue
            for sweep in range(18):
                changed = False
                for ref in rng.permutation(self.refs):
                    choices = self.feasible(ref)
                    paths = [p for p in self.paths if any(n.rsplit(".", 1)[0] == ref for n in p["pins"])]
                    if not paths:
                        continue
                    scores = sum(self.cost(p, weights, ref, choices) for p in paths)
                    current = sum(self.cost(p, weights) for p in paths)
                    idx = int(np.argmin(scores))
                    if scores[idx] < current - 1e-7:
                        self.assign(ref, choices[idx])
                        changed = True
                if not changed:
                    break
            score = sum(self.cost(p, weights) for p in self.paths)
            if best is None or score < best["cost"]:
                metrics = {}
                for p in self.paths:
                    length, area = self.measure(p)
                    metrics[p["name"]] = {"span_mm": float(length), "envelope_mm2": float(area),
                                          "points": [list(self.pad(n, None, None)) for n in p["pins"]]}
                best = {"cost": float(score), "poses": dict(self.poses), "sides": dict(self.sides), "metrics": metrics}
        if best is None:
            raise NoPlacement("No complete legal placement found with these starts and grid")
        return best


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--seed", type=int, default=26)
    parser.add_argument("--restarts", type=int, default=6)
    args = parser.parse_args()
    if args.output.resolve() == args.project.resolve():
        parser.error("Choose a separate output file")
    data = json.loads(args.project.read_text(encoding="utf-8-sig"))
    search = Search(data)
    result = {name: search.solve(weights, args.seed, args.restarts) for name, weights in data["profiles"].items()}
    payload = {"project_sha256": hashlib.sha256(args.project.read_bytes()).hexdigest(), "unit": "mm", "frame": data["frame"], "seed": args.seed,
               "restarts": args.restarts, "candidates": result}
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    main()
