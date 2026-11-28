"""Search one PCB face for component positions and orientations from pad-level constraints."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np


def rotate(x, y, turn):
    return ((x, y), (-y, x), (-x, -y), (y, -x))[turn]


def rotated_bounds(bounds, turn):
    x0, y0, x1, y1 = bounds
    a, b = rotate(x0, y0, turn)
    c, d = rotate(x1, y1, turn)
    return np.array([min(a, c), min(b, d), max(a, c), max(b, d)])


def overlaps(boxes, box, gap):
    return ((boxes[:, 0] < box[2] + gap) & (boxes[:, 2] > box[0] - gap)
            & (boxes[:, 1] < box[3] + gap) & (boxes[:, 3] > box[1] - gap))


def box4(values):
    bounds = np.array(values, dtype=float)
    if bounds.shape != (4,) or not np.isfinite(bounds).all() or np.any(bounds[:2] >= bounds[2:]):
        raise ValueError(f"Invalid rectangular envelope: {values}")
    return bounds


class Search:
    def __init__(self, data):
        self.data = data
        self.parts = data["parts"]
        self.refs = list(self.parts)
        self.poses = {}
        self.boxes = {}
        self.pool = {}
        self.paths = data["paths"]
        region = box4(data["region"])
        step, gap = data["grid_mm"], data["gap_mm"]
        if not np.isfinite([step, gap]).all() or step <= 0 or gap < 0:
            raise ValueError("Invalid grid or clearance")
        obstacles = [box4(b) for b in data["obstacles"]]
        xs, ys = np.meshgrid(np.arange(region[0], region[2], step), np.arange(region[1], region[3], step))
        grid = np.column_stack((xs.ravel(), ys.ravel()))
        for ref, part in self.parts.items():
            bounds = box4(part["bounds"])
            choices = []
            for turn in part.get("turns", [0, 1, 2, 3]):
                if turn not in (0, 1, 2, 3):
                    raise ValueError(f"Invalid quarter turn: {ref}")
                points = grid
                if part.get("start") and turn == part["start"][2]:
                    points = np.vstack((grid, part["start"][:2]))
                boxes = np.tile(points, (1, 2)) + rotated_bounds(bounds, turn)
                legal = (boxes[:, :2] >= region[:2]).all(axis=1) & (boxes[:, 2:] <= region[2:]).all(axis=1)
                for obstacle in obstacles:
                    legal &= ~overlaps(boxes, obstacle, gap)
                choices.append(np.column_stack((points, np.full(len(points), turn), boxes))[legal])
            self.pool[ref] = np.vstack(choices)
            if not len(self.pool[ref]):
                raise ValueError(f"No legal slot for {ref}")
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
            if other != ref:
                mask &= ~overlaps(pool[:, 3:], box, self.data["gap_mm"])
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
            offsets = np.array([rotate(dx, dy, t) for t in range(4)])
            moved = rows[:, :2] + offsets[rows[:, 2].astype(int)]
            return moved[:, 0], moved[:, 1]
        x, y, t = self.poses[owner]
        dx, dy = rotate(dx, dy, t)
        return x + dx, y + dy

    def measure(self, path, ref=None, rows=None):
        points = [self.pad(n, ref, rows) for n in path["pins"]]
        legs = list(zip(points, points[1:]))
        if path.get("loop"):
            legs.append((points[-1], points[0]))
        length = sum(np.hypot(x - u, y - v) for (x, y), (u, v) in legs)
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
        rng = np.random.default_rng(seed)
        best = None
        for attempt in range(restarts):
            self.poses, self.boxes = {}, {}
            # Place the largest parts first during initialization. Later passes optimize every part.
            def size(ref):
                x0, y0, x1, y1 = self.parts[ref]["bounds"]
                return (x1 - x0) * (y1 - y0)
            order = sorted(self.refs, key=size, reverse=True)
            for ref in order:
                choices = self.feasible(ref)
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
                best = {"cost": float(score), "poses": dict(self.poses), "metrics": metrics}
        if best is None:
            raise ValueError("No complete legal placement found with these starts and grid")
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
