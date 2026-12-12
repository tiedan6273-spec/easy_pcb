"""只读计算同一对网上各插接方向的中心线路径，含圆弧和实际换层高度。"""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path

from native_board import Board, MM_PER_MIL as MM

# Only join centreline coordinates at native round-off scale (mm).
EPS = 0.000001


def heights(board):
    """Copper midplanes relative to the upper face of the top conductor."""
    first, last = board.order[0], board.order[-1]
    z0, z1 = [board.layers[k]["order"] for k in (first, last)]
    layers = sorted((v["zIndex"], k, v.get("thickness")) for k, v in board.physical.items()
                    if z0 <= v.get("zIndex", -1) <= z1)
    if ([k for _, k, _ in layers[::2]] != board.order or len(layers) != 2*len(board.order)-1
            or len({i for i, _, _ in layers}) != len(layers)):
        raise ValueError("无法确认完整铜层及介质层顺序，请核实叠层")
    z, result = 0.0, {}
    for _, k, thick in layers:
        if not thick or not math.isfinite(thick) or thick <= 0:
            raise ValueError(f"缺少有效厚度，层 {k}")
        if k in board.layers:
            result[k] = z + thick*MM/2
        z += thick*MM
    return result


def span(a, b, angle):
    chord = math.dist(a, b)
    if not math.isfinite(chord) or chord <= EPS or not math.isfinite(angle) or abs(angle) >= 360:
        raise ValueError("退化或不支持的圆弧、线段")
    half = abs(math.radians(angle))/2
    return chord * half / math.sin(half) if half else chord


def lane(board, names, via_heights, protect):
    pins = [board.pin(pin) for pin in names + ([protect] if protect else [])]
    net = pins[0]["net"]
    if any(p["net"] != net for p in pins):
        raise ValueError(f"{names} 不在同一网，串联器件前后请分段")
    nodes, edges, holes = {}, [], []
    graph = defaultdict(dict)

    def node(layer, xy):
        if layer not in board.layers:
            raise ValueError(f"{net} 无效信号层 {layer}")
        for key, point in nodes.items():
            if key[0] == layer and math.dist(point, xy) <= EPS:
                return key
        key = (layer, len(nodes))
        nodes[key] = xy
        return key

    def connect(u, v, length, label, kind):
        if u == v or v in graph[u]:
            raise ValueError(f"{net} 重叠或零长度图元 {label}")
        graph[u][v] = graph[v][u] = (length, label, kind)

    for kind, uid, s in board.objects[net]:
        if kind in ("LINE", "ARC") and s["width"] > 0:
            xy = [(s[side+"X"]*MM, s[side+"Y"]*MM) for side in ("start", "end")]
            a, b = (node(s["layerId"], p) for p in xy)
            angle = s.get("angle") if kind == "ARC" else 0
            if kind == "ARC" and (not angle or s.get("arcType") != "DOT"):
                raise ValueError(f"未识别圆弧 {uid}")
            edges.append((a, b, span(*xy, angle), uid, kind))
        elif (kind == "VIA" and s.get("viaType") == "NORMAL"
              and not any(s.get(k) for k in ("unusedInnerLayers", "startLayer", "endLayer"))):
            holes.append((uid, (s["centerX"]*MM, s["centerY"]*MM)))
        else:
            raise ValueError(f"{net} 需另核 {kind} {uid}，不推测跨层连接")

    def projection(a, b, pt):
        x, y = nodes[a]
        dx, dy = nodes[b][0]-x, nodes[b][1]-y
        if dx == 0 and dy == 0:
            raise ValueError(f"{net} 存在缩并到同一坐标的边")
        u = min(1., max(0., ((pt[0]-x)*dx+(pt[1]-y)*dy)/(dx*dx+dy*dy)))
        xy = x+dx*u, y+dy*u
        return math.dist(xy, pt), xy

    # A via may sit part-way along a straight. Never infer contacts across a gap.
    for uid, centre in holes:
        for a, b, _, _, kind in edges:
            if kind == "LINE" and projection(a, b, centre)[0] <= EPS:
                node(a[0], centre)

    def pad(p):
        if "layer_id" not in p or not p.get("inscribed_radius_mil"):
            raise ValueError(f"{p['pin']} 只支持单一、可确认中心的贴装焊盘")
        xy = [x*MM for x in p["xy_mil"]]
        ly = p['layer_id']
        hits = [(math.dist(xy, pos), pos) for u, pos in nodes.items() if u[0] == ly]
        hits.extend(projection(a, b, xy) for a, b, _, _, kind in edges
                    if a[0] == ly and kind == "LINE")
        close = min(.001, p['inscribed_radius_mil']*MM)
        if not hits or min(hits)[0] > close:
            raise ValueError(f"{p['pin']} 未找到焊盘中心附近接线，需核实偏心或断线")
        d, contact = min(hits)
        if any(abs(gap-d) <= 1e-10 and math.dist(pt, contact) > 2*EPS for gap, pt in hits):
            raise ValueError(f"{p['pin']} 接线端不唯一")
        return node(ly, contact)

    root, *dest = map(pad, pins)

    # Split a straight at a T junction. Arc joins require explicit endpoints.
    for a, b, length, uid, kind in edges:
        if kind == "ARC":
            connect(a, b, length, uid, kind)
            continue
        u, v = nodes[a], nodes[b]
        dx, dy = v[0]-u[0], v[1]-u[1]
        l = math.hypot(dx, dy)
        if l <= EPS:
            raise ValueError(f"退化线段 {uid}")
        parts = [(0., a), (l, b)]
        for n, pt in nodes.items():
            if n[0] != a[0] or n in (a, b):
                continue
            x, y = pt[0]-u[0], pt[1]-u[1]
            t = (x*dx+y*dy)/l
            if EPS < t < l-EPS and abs(x*dy-y*dx)/l <= EPS:
                parts.append((t, n))
        parts.sort()
        for (s, p), (t, q) in zip(parts, parts[1:]):
            connect(p, q, length*(t-s)/l, uid, kind)
    for uid, centre in holes:
        meet = [u for u, x in nodes.items() if math.dist(x, centre) <= EPS]
        if len(meet) != 2 or meet[0][0] == meet[1][0] or not via_heights:
            raise ValueError(f"{net} 孔 {uid} 需核对两层中心接线和叠层")
        a, b = meet
        connect(a, b, abs(via_heights[a[0]]-via_heights[b[0]]), uid, "VIA")

    tvs = dest.pop() if protect else None
    if len({root, *dest}) != len(names) or tvs in {root, *dest}:
        raise ValueError("起点、保护焊盘和各触点须为不同节点")
    parent, todo = {root: None}, [root]
    for here in todo:
        for nxt in graph[here]:
            if nxt == parent[here]:
                continue
            if nxt in parent:
                raise ValueError(f"{net} 存在多个中心线路径，请按实铜核对")
            parent[nxt] = here
            todo.append(nxt)
    if len(parent) != len(nodes):
        raise ValueError(f"{net} 中心线存在分岛、偏心接点或未支持的分支")
    records = []
    for name, tip in zip(names[1:], dest):
        path = [tip]
        while path[-1] != root:
            path.append(parent[path[-1]])
        path.reverse()
        pieces, via, by_layer = [], 0., defaultdict(float)
        for a, b in zip(path, path[1:]):
            length, uid, kind = graph[a][b]
            if kind == "VIA":
                via += length
            else:
                by_layer[a[0]] += length
            pieces.append(dict(id=uid, kind=kind, mm=length, layers=[a[0], b[0]]))
        row = dict(start=names[0], end=name, length_mm=sum(by_layer.values())+via,
                   lateral_mm=sum(by_layer.values()), via_mm=via, by_layer_mm=dict(by_layer),
                   transitions=sum(p['kind']=='VIA' for p in pieces), pieces=pieces)
        if protect:
            row["esd_on_path"] = tvs in path
            row["esd_degree"] = len(graph[tvs])
        records.append(row)
    return dict(net=net, via_count=len(holes), pins=sorted(board.net_pins[net]), routes=records)


def measure(board, source, ends, esd=None, limit=None):
    labels = [e[0] for e in ends]
    if len(labels) != len(set(labels)) or not labels:
        raise ValueError("至少一个方向且标识不得重复")
    if limit is not None and (not math.isfinite(limit) or limit < 0):
        raise ValueError("配长容差必须以非负毫米数提供")
    nets = [board.pin(name)["net"] for name in source]
    if nets[0] == nets[1]:
        raise ValueError("差分两线必须为不同网络")
    z = {}
    if any(k == "VIA" for n in nets for k, _, _ in board.objects[n]):
        if not board.order:
            raise ValueError("存在换层，缺少叠层顺序")
        z = heights(board)
    lines = [lane(board, [start] + [e[i+1] for e in ends], z, esd[i] if esd else None)
             for i, start in enumerate(source)]
    rows = []
    for label, p, n in zip(labels, lines[0]["routes"], lines[1]["routes"]):
        delta = abs(p["length_mm"]-n["length_mm"])
        row = dict(side=label, positive_mm=p["length_mm"], negative_mm=n["length_mm"],
                   delta_mm=delta, equal_transitions=p["transitions"]==n["transitions"])
        if limit is not None:
            row["within_length_limit"] = delta <= limit
        if esd:
            row["esd_inline"] = all(t["esd_on_path"] and t["esd_degree"] == 2 for t in (p, n))
        rows.append(row)
    return dict(board_sha256=board.sha, pcb_uuid=board.uuid, limit_mm=limit, orientations=rows,
                positive=lines[0], negative=lines[1], z_mm=z,
                scope="中心线几何。另查真实铜形、支线、参考地、阻抗、孔尾和时延。")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("board", type=Path)
    cli.add_argument("--uuid")
    cli.add_argument("--source", nargs=2, required=True, metavar=("P", "N"))
    cli.add_argument("--end", action="append", nargs=3, required=True, metavar=("SIDE", "P", "N"))
    cli.add_argument("--esd", nargs=2, metavar=("P", "N"))
    cli.add_argument("--limit-mm", type=float)
    args = cli.parse_args()
    try:
        result = measure(Board(args.board, args.uuid), args.source, args.end, args.esd, args.limit_mm)
    except (KeyError, TypeError, ValueError, OSError, IndexError) as exc:
        cli.exit(2, f"无法自动判定，需复核 {exc}\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return int(any(not r.get("within_length_limit", True) for r in result["orientations"]))


if __name__ == "__main__":
    raise SystemExit(main())
