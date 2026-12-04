"""Follow actual joined line ends and normal vias on one net, constrained by two named pads."""
from collections import defaultdict, deque
import math

from native_board import MM_PER_MIL


def chain(board, spec):
    pins = spec["pins"]
    if len(pins) < 2 or len(pins) % 2:
        raise ValueError("链路按 [发端, 串件入, 串件出, …, 收端] 填写")
    segments = [route(board, a, b) for a, b in zip(pins[::2], pins[1::2])]
    bridges = []
    for a, b in zip(pins[1:-1:2], pins[2:-1:2]):
        ref = a.rsplit("/", 1)[0]
        if a == b or ref != b.rsplit("/", 1)[0]:
            raise ValueError(f"串件进出脚无效 {a} / {b}")
        bridges.append({"component": ref, "in": board.pin(a), "out": board.pin(b)})
    return {"name": spec["name"], "series_components": bridges, "segments": segments}


def route(board, start, end):
    a, b = board.pin(start), board.pin(end)
    if a["net"] != b["net"]:
        raise ValueError(f"同一段的两端网名不同 {start} / {end}")
    net = a["net"]
    objects = board.objects[net]
    graph, positions = defaultdict(list), defaultdict(set)
    vias, unsupported = [], []
    copper = {}
    def vertex(layer, x, y):
        return layer, round(x, 6), round(y, 6)
    def edge(p, q, key):
        graph[p].append((q, key))
        graph[q].append((p, key))
    for kind, key, v in objects:
        if kind == "VIA" and v.get("viaType") == "NORMAL" and not any(v.get(k) for k in ("unusedInnerLayers", "startLayer", "endLayer")):
            vias.append((key, v))
        elif kind == "LINE":
            layer = v["layerId"]
            p = vertex(layer, v["startX"], v["startY"])
            q = vertex(layer, v["endX"], v["endY"])
            if p == q or v["width"] <= 0:
                unsupported.append([kind, key])
                continue
            edge(p, q, key)
            for node in (p, q):
                positions[node[1:]].add(node)
            copper[key] = {"id": key, "type": kind, "layer_id": layer, "width_mm": v["width"] * MM_PER_MIL,
                           "length_mm": math.dist(p[1:], q[1:]) * MM_PER_MIL}
        else:
            unsupported.append([kind, key])
    # Quantized native endpoints occasionally differ by one last digit. Join only
    # dangling ends on the same face whose physical end caps overlap at that scale.
    leaves = [node for node in graph if len(graph[node]) == 1]
    for j, p in enumerate(leaves):
        for q in leaves[j+1:]:
            if p[0] != q[0] or math.dist(p[1:], q[1:]) > 0.00011:
                continue
            d = math.dist(p[1:], q[1:]) * MM_PER_MIL
            widths = [copper[graph[n][0][1]]["width_mm"] for n in (p, q)]
            if d <= sum(widths)/2:
                key = f"endcap:{p}:{q}"
                copper[key] = {"id": key, "type": "ENDCAP", "centre_gap_mm": d}
                edge(p, q, key)
    for key, via in vias:
        xy = vertex(0, via["centerX"], via["centerY"])[1:]
        nodes = set(positions.get(xy, ()))
        # A track may finish off-centre but inside the annulus. Require its
        # centreline to intersect annular metal on that layer.
        for p in leaves:
            if p in nodes or math.dist(p[1:], xy) > via["viaDiameter"]/2:
                continue
            if any(math.dist(q[1:], xy) >= via["holeDiameter"]/2 for q, _ in graph[p]):
                nodes.add(p)
        nodes = sorted(nodes)
        if len(nodes) < 2:
            unsupported.append(["VIA", key])
            continue
        for i, p in enumerate(nodes):
            for q in nodes[i+1:]:
                edge(p, q, key)
        copper[key] = {"id": key, "type": "VIA", "xy_mil": xy, "contact_layer_ids": [p[0] for p in nodes]}
    out = {"net": net, "endpoints": [a, b], "rule": board.rule(net), "net_pins": sorted(board.net_pins[net]),
           "unmodelled": unsupported, "status": "仅核实网表端点", "path": [], "length_by_layer_mm": {}, "via_count": None}
    def pad_vertices(pin):
        radius = pin.get("inscribed_radius_mil")
        if not radius:
            return []
        hole = pin.get("plated_hole_radius_mil")
        layers = pin.get("contact_layer_ids", [pin.get("layer_id")])
        found = []
        for node in graph:
            if node[0] not in layers:
                continue
            dist = math.dist(node[1:], pin["xy_mil"])
            if dist > radius:
                continue
            # A trace ending at a drill centre must actually enter its plated annulus.
            if hole is not None and (hole >= radius or not any(
                    copper[key]["type"] == "LINE" and max(dist, math.dist(n[1:], pin["xy_mil"])) > hole
                    for n, key in graph[node])):
                continue
            found.append((dist, node))
        if hole is None and found:
            return [min(found)[1]]
        return [node for _, node in sorted(found)]
    sources, targets = pad_vertices(a), set(pad_vertices(b))
    if not sources or not targets or targets.intersection(sources):
        return out
    def search():
        prev = dict.fromkeys(sources)
        queue = deque(sources)
        while queue:
            here = queue.popleft()
            if here in targets:
                return prev, here
            for there, key in graph[here]:
                if there not in prev:
                    prev[there] = here, key
                    queue.append(there)
        return prev, None
    prev, dst = search()
    if dst is None:
        # Quantised centres and off-centre pad escapes can leave two components of
        # the centreline graph inside overlapping round caps. Never shortcut an
        # already connected trace, e.g. the bends of a length-tuned lane.
        groups = {}
        ends = defaultdict(list)
        for node, links in graph.items():
            if node not in groups:
                groups[node] = node
                queue = deque([node])
                while queue:
                    for nxt, _ in graph[queue.popleft()]:
                        if nxt not in groups:
                            groups[nxt] = node
                            queue.append(nxt)
            widths = [copper[k]["width_mm"] for _, k in links if copper[k]["type"] == "LINE"]
            if widths:
                ends[node[0]].append((node, max(widths)/(2*MM_PER_MIL)))
        for items in ends.values():
            items.sort()
            widest = max(r for _, r in items)
            for index, (p, radius) in enumerate(items):
                j = index + 1
                while j < len(items):
                    q, other_radius = items[j]
                    if q[1] - p[1] > radius + widest:
                        break
                    j += 1
                    gap = math.dist(p[1:], q[1:])
                    if groups[p] != groups[q] and gap < radius + other_radius - 1e-6:
                        key = f"cap-overlap:{p}:{q}"
                        copper[key] = {"id": key, "type": "ENDCAP", "contact_basis": "round_copper_overlap",
                                       "centre_gap_mm": gap*MM_PER_MIL}
                        edge(p, q, key)
        prev, dst = search()
    if dst is None:
        return out
    steps, here = [], dst
    while prev[here] is not None:
        last, key = prev[here]
        steps.append(dict(copper[key], from_mil=last[1:], to_mil=here[1:], layers=[last[0], here[0]]))
        here = last
    steps.reverse()
    lengths = defaultdict(float)
    for step in steps:
        if step["type"] == "LINE":
            lengths[step["layer_id"]] += step["length_mm"]
    extras = sorted(set(copper) - {s["id"] for s in steps})
    cap_overlap = any(s.get("contact_basis") == "round_copper_overlap" for s in steps)
    status = "路径含同网同层圆线端搭接" if cap_overlap else "焊盘内接点、直线端点与通孔路径已回读"
    out.update(status=status, path=steps, unused_conductors=extras,
               simple_path=not cap_overlap and not extras and not unsupported and board.net_pins[net] == {start, end},
               length_by_layer_mm=dict(lengths), via_count=sum(s["type"] == "VIA" for s in steps),
               reference_candidates={l: board.neighbours(l) for l in lengths})
    return out
