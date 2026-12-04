"""Compare the routed copper of named interfaces in one native PCB snapshot."""
from collections import defaultdict
from dataclasses import dataclass
import math

from shapely.geometry import LineString
from shapely.ops import nearest_points

from native_board import MM_PER_MIL
from signal_path import chain


def read_signal(board, name, pins):
    signal = chain(board, {"name": name, "pins": pins})
    lengths = defaultdict(float)
    widths = defaultdict(set)
    for segment in signal["segments"]:
        for step in segment["path"]:
            if step["type"] == "LINE":
                layer = step["layer_id"]
                lengths[layer] += step["length_mm"]
                widths[layer].add(step["width_mm"])
    complete = all(segment["path"] for segment in signal["segments"])
    # Retain the observed centreline sum even when only part of a branched net
    # was followed. The caller can distinguish it from an unambiguous line sum.
    ambiguous = [s["net"] for s in signal["segments"] if not s.get("simple_path")]
    signal.update(complete=complete, planar_mm=sum(lengths.values()) if complete else None,
                  via_count=sum(s["via_count"] for s in signal["segments"]) if complete else None,
                  review_length_nets=ambiguous,
                  layers=[{"id": k, "physical": board.layers[k].get("physical"), "name": board.layers[k]["name"],
                           "observed_mm": length, "widths_mm": sorted(widths[k])} for k, length in lengths.items()])
    return signal


@dataclass
class Trace:
    net: str
    object_id: str
    layer: int
    width: float
    line: LineString


def traces(signal):
    for segment in signal["segments"]:
        for step in segment["path"]:
            if step["type"] == "LINE":
                xy = [tuple(v*MM_PER_MIL for v in step[k]) for k in ("from_mil", "to_mil")]
                yield Trace(segment["net"], step["id"], step["layer_id"], step["width_mm"], LineString(xy))


def parallel_length(first, second):
    """Common axial projection of near-exactly parallel native straight pieces."""
    a, b = first.coords
    c, d = second.coords
    ux, uy = (b[0]-a[0])/first.length, (b[1]-a[1])/first.length
    dx, dy = d[0]-c[0], d[1]-c[1]
    if abs(ux*dy - uy*dx) > 1e-6 * second.length:
        return 0.0
    start, end = sorted((ux*(x-a[0])+uy*(y-a[1]) for x, y in (c, d)))
    return max(0.0, min(first.length, end) - max(0.0, start))


def compare(first, second, window):
    if not math.isfinite(window) or window <= 0:
        raise ValueError("平行走线筛查窗口须为正有限毫米数")
    nets_a = {s["net"] for s in first["segments"]}
    if nets_a.intersection(s["net"] for s in second["segments"]):
        raise ValueError("两条候选路径含共用网络，请另选独立铜段以比较间距")
    nearest, parallel = None, None
    crossings = {}
    second_traces = list(traces(second))
    for a in traces(first):
        for b in second_traces:
            ids = [a.object_id, b.object_id]
            if a.layer != b.layer:
                if a.line.crosses(b.line):
                    p = a.line.intersection(b.line)
                    coordinates = [p.x, p.y]
                    key = (a.layer, b.layer, round(p.x, 6), round(p.y, 6))
                    start_a, end_a = a.line.coords
                    start_b, end_b = b.line.coords
                    dot = sum((u-v)*(x-y) for u,v,x,y in zip(end_a,start_a,end_b,start_b))
                    cosine = min(1.0, abs(dot)/(a.line.length*b.line.length))
                    crossings[key] = {"layers": [a.layer, b.layer], "ids": ids, "xy_mm": coordinates,
                                      "acute_angle_deg": math.degrees(math.acos(cosine))}
                continue
            gap = a.line.distance(b.line) - (a.width+b.width)/2
            if nearest is None or gap < nearest["edge_gap_mm"]:
                pts = nearest_points(a.line, b.line)
                nearest = {"layer": a.layer, "ids": ids, "nets": [a.net, b.net], "edge_gap_mm": gap,
                           "widths_mm": [a.width, b.width], "centre_points_mm": [[p.x,p.y] for p in pts]}
            if gap <= window:
                span = parallel_length(a.line, b.line)
                if span > 0 and (parallel is None or span > parallel["overlap_mm"]):
                    parallel = {"layer": a.layer, "ids": ids, "nets": [a.net, b.net],
                                "overlap_mm": span, "edge_gap_mm": gap}
    return {"both_complete": first["complete"] and second["complete"], "parallel_window_mm": window,
            "nearest_same_layer": nearest, "longest_parallel_primitive": parallel,
            "projected_crossings": list(crossings.values())}


def interface_report(board, config):
    groups = {}
    for bus, spec in config.get("interfaces", {}).items():
        signals = {name: read_signal(board, name, pins) for name, pins in spec["signals"].items()}
        spreads = {}
        for title, members in spec.get("length_groups", {}).items():
            if len(set(members)) < 2 or len(set(members)) != len(members):
                raise ValueError(f"{bus}/{title} 需要两个或更多不同成员")
            values = [signals[s]["planar_mm"] for s in members]
            spreads[title] = {"members": members, "planar_spread_mm": max(values)-min(values)
                              if all(v is not None for v in values) else None,
                              "review_length_members": [s for s in members if signals[s]["review_length_nets"]]}
        groups[bus] = {"signals": signals, "length_groups": spreads}
    proximity = []
    for item in config.get("proximity", []):
        a, b = item["a"], item["b"]
        result = compare(groups[a[0]]["signals"][a[1]], groups[b[0]]["signals"][b[1]],
                         item["parallel_window_mm"])
        for key in ("nearest_same_layer", "longest_parallel_primitive"):
            sample = result[key]
            if sample:
                sample["physical_layer"] = board.layers[sample["layer"]].get("physical")
        for point in result["projected_crossings"]:
            physical = [board.layers[k].get("physical") for k in point["layers"]]
            point["physical_layers"] = physical
            if None not in physical:
                lower, upper = sorted(physical)
                point["intervening_layers"] = [board.layers[k]["name"] for k in board.order[lower:upper-1]]
        proximity.append({"a": a, "b": b, **result})
    return {"interfaces": groups, "proximity": proximity}
