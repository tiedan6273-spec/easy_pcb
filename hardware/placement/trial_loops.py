"""Independent single-face trial on the six board connections of the two selected loops."""
import argparse
from itertools import permutations
import hashlib
import heapq
import json
import math
from pathlib import Path
import numpy as np
from shapely import Point, LineString, box, contains_xy, union_all
from shapely.affinity import rotate, translate

def coordinates(pt, xs, ys):
    i,j=pt
    return float(xs[j]),float(ys[i])

def trial(start, end, barrier, grid):
    xs, ys, xx, yy, pitch = grid
    # Expand half a diagonal so any adjacent grid edge outside the mask is also clear.
    mask = contains_xy(barrier.buffer(pitch/math.sqrt(2)+1e-6),xx,yy)
    def visible_neighbours(point):
        sq = (xx-point[0])**2 + (yy-point[1])**2
        values = np.argwhere((~mask) & (sq < 0.9**2))
        return {tuple(v): math.dist(point,coordinates(v, xs, ys)) for v in values
                if LineString([point,coordinates(v, xs, ys)]).disjoint(barrier)}
    if LineString([start,end]).disjoint(barrier):
        return [start,end]
    first, last = visible_neighbours(start), visible_neighbours(end)
    queue = [(v+math.dist(coordinates(n, xs, ys),end),v,n) for n,v in first.items()]
    heapq.heapify(queue)
    costs,parents=first.copy(),{}
    while queue:
        _, cost, node = heapq.heappop(queue)
        if cost > costs[node]+1e-8:
            continue
        if node in last:
            reverse = [end,coordinates(node, xs, ys)]
            while node in parents:
                node=parents[node]
                reverse.append(coordinates(node, xs, ys))
            pts=[start,*reversed(reverse)]
            # Shortcut only when the exact finite-width corridor still fits.
            short=[pts[0]]
            i=0
            while i<len(pts)-1:
                j=len(pts)-1
                while j>i+1 and not LineString([pts[i],pts[j]]).disjoint(barrier):
                    j-=1
                short.append(pts[j])
                i=j
            assert LineString(short).disjoint(barrier)
            return short
        i,j=node
        for di,dj in ((0,1),(0,-1),(1,0),(-1,0),(1,1),(-1,1),(1,-1),(-1,-1)):
            u,v=i+di,j+dj
            if not (0<=u<len(ys) and 0<=v<len(xs)) or mask[u,v]:
                continue
            new=cost+pitch*math.hypot(di,dj)
            if new+1e-8<costs.get((u,v),math.inf):
                costs[u,v]=new
                parents[u,v]=node
                heapq.heappush(queue,(new+math.dist(coordinates((u,v), xs, ys),end),new,(u,v)))
    return None

def solve(data, poses, width, gap, pitch):
    xmin, ymin, xmax, ymax = data["region"]
    xs = np.arange(xmin + width/2, xmax - width/2, pitch)
    ys = np.arange(ymin + width/2, ymax - width/2, pitch)
    if not len(xs) or not len(ys):
        raise ValueError("No room for the requested track width")
    xx, yy = np.meshgrid(xs, ys)
    grid = xs, ys, xx, yy, pitch
    pads, shapes = {}, []
    boxes = [box(*r) for r in data['obstacles']]
    envelopes=[]
    for ref,(x,y,t) in poses.items():
        part=data['parts'][ref]
        def transform(g):
            return translate(rotate(g,t*90,origin=(0,0)),x,y)
        envelope=transform(box(*part['bounds']))
        if not box(*data["region"]).covers(envelope):
            raise ValueError(f"Outside placement region: {ref}")
        if any(envelope.overlaps(other) or envelope.intersection(other).area>1e-10 or envelope.distance(other)<data["gap_mm"]-1e-8 for other in boxes+envelopes):
            raise ValueError(f"Footprint clearance violation: {ref}")
        envelopes.append(envelope)
        shapes_for_part = part["pad_shapes"]
        if {str(row[0]) for row in shapes_for_part} != set(part["pads"]):
            raise ValueError(f"Incomplete trial pad geometry for {ref}")
        for num,dx,dy,w,h,a,net in shapes_for_part:
            pin = part["pads"][str(num)]
            if min(w,h) <= 0 or not np.isfinite([dx,dy,w,h,a]).all() or not np.allclose(pin[:2],[dx,dy]) or pin[2]!=net:
                raise ValueError(f"Inconsistent trial pad {ref}.{num}")
            g=rotate(box(dx-w/2,dy-h/2,dx+w/2,dy+h/2),a,origin=(dx,dy))
            pt=transform(Point(dx,dy))
            pads[ref+"."+num] = (pt.x,pt.y),net
            shapes.append((transform(g),net))
    loops=[p for p in data['paths'] if p.get('loop')]
    if not loops:
        raise ValueError("Specify at least one closed path")
    for loop in loops:
        refs = [n.rsplit(".", 1)[0] for n in loop["pins"]]
        if len(refs) != 6 or any((refs[j] == refs[(j+1)%6]) != bool(j%2) for j in range(6)):
            raise ValueError("This trial supports three-component loops starting with an external connection")
        if any(n not in pads for n in loop["pins"]):
            raise ValueError("Provide pad shapes for every loop endpoint")
    # Try component orders in each direction. Choose completion first, then total external length.
    best=None
    for order, perm in ((o,perm) for o in (loops,list(reversed(loops))) for perm in permutations(range(3))):
        tracks=[]
        results={}
        for p in order:
            names=p["pins"]
            edges=list(zip(names,names[1:]+names[:1]))
            segments=[None]*len(edges)
            for j in [i for k in perm for i in (2*k,2*k+1)]:
                a,b=edges[j]
                pa,na=pads[a]
                pb,nb=pads[b]
                internal=a.rsplit('.', 1)[0]==b.rsplit('.', 1)[0]
                geometry=[pa,pb]
                if not internal:
                    assert na==nb,(a,b)
                    foreign=boxes+[g for g,net in shapes+tracks if net!=na]
                    barrier=union_all(foreign).buffer(width/2+gap+0.001,quad_segs=12)
                    geometry=trial(pa,pb,barrier,grid)
                    if geometry:
                        trace=LineString(geometry).buffer(width/2,quad_segs=16)
                        if not box(*data["region"]).covers(trace) or any(trace.distance(g)<gap-1e-5 for g in foreign):
                            raise ValueError("Trial copper failed continuous geometry verification")
                        tracks.append((trace,na))
                segments[j]=dict(a=a,b=b,internal=internal,points=geometry)
            results[p["name"]]=segments
        missing=sum(not s["points"] for segs in results.values() for s in segs)
        length=sum(LineString(s["points"]).length for segs in results.values() for s in segs if s["points"] and not s["internal"])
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
        (missing,length), paths = solve(data,plan["poses"],args.width,args.gap,args.pitch)
        complete &= missing == 0
        output[name] = paths
        print(f"{name}: {missing} missing, {length:.2f} mm of external trial copper")
    args.output.write_text(json.dumps(output,indent=2,allow_nan=False),encoding="utf8")
    return 0 if complete else 2


if __name__ == "__main__":
    raise SystemExit(main())
