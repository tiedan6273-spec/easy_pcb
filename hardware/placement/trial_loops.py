"""Independent single-face trial on the six board connections of the two selected loops."""
import argparse
from itertools import permutations
import hashlib
import json
import math
from pathlib import Path
import numpy as np
from shapely import Point, LineString, box, union_all
from shapely.affinity import rotate, scale, translate

from place import faces, obstacle_items, tool_bounds

from octilinear import route


def trial(start, end, barrier, grid):
    xs, ys, _, _, pitch = grid
    return route(start, end, barrier, (xs[0], ys[0], xs[-1], ys[-1]), pitch)


def solve(data, poses, width, gap, pitch, sides=None):
    sides = sides or {ref: part.get("side", "top") for ref, part in data["parts"].items()}
    if set(sides) != set(poses) or any(side not in ("top", "bottom") for side in sides.values()):
        raise ValueError("候选器件与板面记录不一致")
    xmin, ymin, xmax, ymax = data["region"]
    xs = np.arange(xmin + width/2, xmax - width/2, pitch)
    ys = np.arange(ymin + width/2, ymax - width/2, pitch)
    if not len(xs) or not len(ys):
        raise ValueError("No room for the requested track width")
    xx, yy = np.meshgrid(xs, ys)
    grid = xs, ys, xx, yy, pitch
    pads, shapes = {}, []
    boxes = [(box(*r), layers) for r, layers in obstacle_items(data)]
    envelopes = list((g, g, layers) for g, layers in boxes)
    for ref,(x,y,t) in poses.items():
        part=data['parts'][ref]
        side = sides[ref]
        occupied = faces("both" if part.get("through") else side)
        def transform(g):
            if side == "bottom":
                g = scale(g, 1, -1, origin=(0,0))
            return translate(rotate(g,t*90,origin=(0,0)),x,y)
        envelope=transform(box(*part['bounds']))
        access = transform(box(*tool_bounds(part)))
        if not box(*data["region"]).covers(access):
            raise ValueError(f"Outside placement region: {ref}")
        for other, other_access, layers in envelopes:
            if occupied.intersection(layers) and (envelope.distance(other)<data["gap_mm"]-1e-8
                    or access.intersection(other).area>1e-10 or envelope.intersection(other_access).area>1e-10):
                raise ValueError(f"Footprint clearance violation: {ref}")
        envelopes.append((envelope, access, occupied))
        shapes_for_part = part["pad_shapes"]
        if {str(row[0]) for row in shapes_for_part} != set(part["pads"]):
            raise ValueError(f"Incomplete trial pad geometry for {ref}")
        for num,dx,dy,w,h,a,net in shapes_for_part:
            pin = part["pads"][str(num)]
            if min(w,h) <= 0 or not np.isfinite([dx,dy,w,h,a]).all() or not np.allclose(pin[:2],[dx,dy]) or pin[2]!=net:
                raise ValueError(f"Inconsistent trial pad {ref}.{num}")
            g=rotate(box(dx-w/2,dy-h/2,dx+w/2,dy+h/2),a,origin=(dx,dy))
            pt=transform(Point(dx,dy))
            pads[ref+"."+str(num)] = (pt.x,pt.y),net
            shapes.append((transform(g), net, occupied if part.get("through") else {side}))
    loops=[p for p in data['paths'] if p.get('loop')]
    if not loops:
        raise ValueError("Specify at least one closed path")
    for loop in loops:
        refs = [n.rsplit(".", 1)[0] for n in loop["pins"]]
        if len(refs) < 3:
            raise ValueError("闭合回路至少需要三个端点")
        if any(n not in pads for n in loop["pins"]):
            raise ValueError("Provide pad shapes for every loop endpoint")
    region = box(*data["region"])
    transitions = data.get("transitions", [])
    for via in transitions:
        annulus = Point(via["xy"]).buffer(via["diameter_mm"]/2)
        if not region.covers(annulus) or any(annulus.distance(g) < gap for g, _ in boxes):
            raise ValueError(f"跨面过孔越界或碰禁区 {via['id']}")
        if any(annulus.distance(g) < gap for g, net, _ in shapes if net != via["net"]):
            raise ValueError(f"跨面过孔与异网铜冲突 {via['id']}")
        shapes.append((annulus, via["net"], faces("both")))

    def layer_leg(start, end, face, net, tracks):
        foreign = [g for g, layers in boxes if face in layers]
        foreign += [g for g, n, layers in shapes+tracks if n != net and face in layers]
        barrier = union_all(foreign).buffer(width/2+gap+0.001, quad_segs=12)
        if start == end:
            if barrier.intersects(Point(start)):
                return None
            return [start], Point(start).buffer(width/2)
        path = trial(start, end, barrier, grid)
        if not path:
            return None
        trace = LineString(path).buffer(width/2, quad_segs=16)
        if not region.covers(trace) or any(trace.distance(g) < gap-1e-5 for g in foreign):
            raise ValueError("Trial copper failed continuous geometry verification")
        return path, trace

    # Try component orders in each direction. Choose completion first, then total external length.
    best=None
    for order, perm in ((o,perm) for o in (loops,list(reversed(loops))) for perm in permutations(range(3))):
        tracks=[]
        results={}
        for p in order:
            names=p["pins"]
            edges=list(zip(names,names[1:]+names[:1]))
            segments=[None]*len(edges)
            indices = [i for k in perm for i in (2*k, 2*k+1)] if len(edges) == 6 else range(len(edges))
            for j in indices:
                a,b=edges[j]
                pa,na=pads[a]
                pb,nb=pads[b]
                internal=a.rsplit('.', 1)[0]==b.rsplit('.', 1)[0]
                geometry=[pa,pb]
                if not internal:
                    if na != nb:
                        raise ValueError(f"端点异网 {a}, {b}")
                    sa, sb = sides[a.rsplit(".",1)[0]], sides[b.rsplit(".",1)[0]]
                    options = [None] if sa == sb else [v for v in transitions if v["net"] == na]
                    best_route = None
                    for via in options:
                        mid = tuple(via["xy"]) if via else None
                        legs = [(pa,mid,sa), (mid,pb,sb)] if via else [(pa,pb,sa)]
                        traces, pieces, length = [], [], 0.
                        for start, end, face in legs:
                            leg = layer_leg(start, end, face, na, tracks)
                            if leg is None:
                                break
                            pts, trace = leg
                            pieces.append({"side": face, "points": pts})
                            traces.append((trace, na, {face}))
                            length += sum(math.dist(u,v) for u,v in zip(pts, pts[1:]))
                        else:
                            if best_route is None or length < best_route[0]:
                                best_route = (length, traces, pieces, via)
                    if best_route is None:
                        segments[j] = dict(a=a,b=b,internal=False,points=None,reason="同网分面路径未走通")
                        continue
                    _, traces, pieces, via = best_route
                    tracks.extend(traces)
                    geometry = list(pieces[0]["points"])
                    if via:
                        geometry.extend(pieces[1]["points"][1:])
                    segments[j] = dict(a=a,b=b,internal=False,points=geometry,pieces=pieces,
                                       via=via["id"] if via else None, barrel_mm=data["board_thickness_mm"] if via else 0)
                else:
                    segments[j] = dict(a=a,b=b,internal=True,points=geometry)
            results[p["name"]]=segments
        missing=sum(not s["points"] for segs in results.values() for s in segs)
        length = sum(sum(math.dist(a,b) for a,b in zip(s["points"], s["points"][1:])) + s.get("barrel_mm",0)
                     for segs in results.values() for s in segs if s["points"] and not s["internal"])
        key=(missing,length)
        if best is None or key<best[0]:
            best=key,results
    return best

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("candidates", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--width", type=float, required=True)
    parser.add_argument("--gap", type=float, required=True)
    parser.add_argument("--pitch", type=float, default=0.15)
    args = parser.parse_args()
    if min(args.width,args.gap,args.pitch) <= 0 or not np.isfinite([args.width,args.gap,args.pitch]).all():
        parser.error("Width, clearance and mesh pitch must be finite positive millimetres")
    if args.output.resolve() in (args.project.resolve(),args.candidates.resolve()):
        parser.error("Choose a separate output path")
    data = json.loads(args.project.read_text(encoding="utf-8-sig"))
    plans = json.loads(args.candidates.read_text(encoding="utf-8-sig"))
    if plans["project_sha256"] != hashlib.sha256(args.project.read_bytes()).hexdigest():
        raise ValueError("Candidate project mismatch")
    output = {}
    complete = True
    for name, plan in plans["candidates"].items():
        (missing,length), paths = solve(data,plan["poses"],args.width,args.gap,args.pitch,plan.get("sides"))
        complete &= missing == 0
        output[name] = paths
        print(f"{name}: {missing} missing, {length:.2f} mm of external trial copper")
    args.output.write_text(json.dumps(output,indent=2,allow_nan=False),encoding="utf8")
    return 0 if complete else 2


if __name__ == "__main__":
    raise SystemExit(main())
