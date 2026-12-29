"""Read-only native PCB route screening; no geometry edits or pass/fail DRC."""
import argparse
import collections
import json
import math
import sys
import zipfile
from pathlib import Path

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union
from shapely.strtree import STRtree

MM = 0.0254
# Native coordinates are mil; rounding is for endpoint indexing only (1e-6 mm).
def mmxy(x, y):
    return round(x * MM, 6), round(y * MM, 6)


class Index:
    def __init__(self, objects):
        self.items = objects
        self.tree = STRtree([v[0] for v in objects]) if objects else None

    def near(self, geom):
        return [self.items[int(i)] for i in self.tree.query(geom)] if self.tree is not None else []


def solid_polygon(v):
    """Only one explicitly closed, straight, solid ring. Never fill a void/POUR outline."""
    if (v.get("fillStyle") != "SOLID" or v.get("isBridgingCopper")
            or v.get("networkList") or v.get("isNegative") or len(v.get("path", [])) != 1):
        return None
    path = v["path"][0]
    if not isinstance(path, list) or len(path) < 8 or any(isinstance(s,str) and s != "L" for s in path):
        return None
    nums = [k for k in path if k != "L"]
    if len(nums) % 2 or not all(type(n) in (float, int) and math.isfinite(n) for n in nums):
        return None
    xy = [mmxy(x,y) for x,y in zip(nums[::2], nums[1::2])]
    if xy[0] != xy[-1] or len(set(xy)) < 3:
        return None
    p = Polygon(xy)
    return p if p.is_valid and p.area > 0 else None


def screen(lines, fills, pads, vias, width_ratio=1.5):
    # lines: (id, net, layer, a_mm, b_mm, width_mm); supports: (geom,id,net,layer).
    # Pad shapes are conservative inscribed annuli/disks, not full verified pad outlines.
    lookup = collections.defaultdict(list)
    for kind, group in (("fill",fills),("pad",pads)):
        for geom, key, net, layer in group:
            lookup[kind,net,layer].append((geom,key))
    indices = {key:Index(v) for key,v in lookup.items()}
    empty = Index([])
    track_idx = collections.defaultdict(list)
    seen, vertices = {}, collections.defaultdict(list)
    out = []
    def add(kind,net,layer,xy,ids,**attrs):
        out.append(dict(kind=kind,net=net,layer=layer,xy_mm=xy,object_ids=ids,**attrs))
    for lid,net,ly,a,b,w in lines:
        if a == b:
            add("zero_length",net,ly,a,[lid]); continue
        key = net,ly,tuple(sorted((a,b))),w
        if key in seen:
            add("duplicate_line",net,ly,a,[seen[key],lid],other_end_mm=b)
            continue  # preserve raw duplicate evidence, but do not fabricate branch degree
        seen[key] = lid
        vertices[net,ly,a].append((lid,b,w))
        vertices[net,ly,b].append((lid,a,w))
        track_idx[net,ly].append((LineString((a,b)),lid))
    track_idx = {k:Index(v) for k,v in track_idx.items()}
    for (net,ly,xy), edges in vertices.items():
        point=Point(xy)
        onseg = [lid for seg,lid in track_idx[net,ly].near(point.buffer(0.000002))
                 if lid not in {e[0] for e in edges} and seg.distance(point)<=0.000002
                 and 0.000002 < seg.project(point) < seg.length-0.000002]
        if onseg:
            add("midspan_junction",net,ly,xy,[e[0] for e in edges]+onseg)
        degree = len(edges)
        if degree < 2: continue
        low = min(edges,key=lambda e:e[2]); high=max(edges,key=lambda e:e[2])
        ids=[e[0] for e in edges]
        if degree > 2:
            add("branch",net,ly,xy,ids,degree=degree)
        if high[2]/low[2] >= width_ratio - 1.e-7:
            # A whole narrow stroke at the wide width plus overlap into the incoming conductor:
            # never infer effective width from a centre point/centreline or neighbouring pour outline.
            dx,dy=high[1][0]-xy[0],high[1][1]-xy[1]
            span=math.hypot(dx,dy)
            back=min(span, high[2]/2)
            start=(xy[0]+dx*back/span,xy[1]+dy*back/span)
            band=LineString([start,xy,low[1]]).buffer(high[2]/2,cap_style=2,join_style=1)
            candidates=[(p,k) for p,k in indices.get(("fill",net,ly),empty).near(band) if p.intersects(band)]
            pids=[k for p,k in indices.get(("pad",net,ly),empty).near(point) if p.covers(point)]
            whole = bool(candidates) and unary_union([p for p,_ in candidates]).covers(band)
            center = any(p.covers(point) for p,_ in candidates)
            cat=("whole_span_explicit_fill" if whole and degree==2 and not onseg else
                 "branch_review" if degree>2 or onseg else "pad_entry_review" if pids else
                 "partial_fill_review" if center else "unexplained_neck_review")
            add("width_transition",net,ly,xy,ids,context=cat,small_end_mm=low[1],
                thin_mm=round(low[2],6),wide_mm=round(high[2],6),ratio=round(high[2]/low[2],3),
                fill_ids=sorted(k for _,k in candidates),pad_ids=sorted(pids),
                complete_explicit_band=whole,degree=degree)
        if degree == 2 and not onseg:
            a,b=edges
            u=(a[1][0]-xy[0],a[1][1]-xy[1]); v=(b[1][0]-xy[0],b[1][1]-xy[1])
            cos=(u[0]*v[0]+u[1]*v[1])/(math.hypot(*u)*math.hypot(*v))
            angle=math.degrees(math.acos(max(-1,min(1,cos))))
            if angle <= 91:
                add("acute_or_right_turn",net,ly,xy,ids,included_deg=round(angle,3),
                    pad_ids=sorted(k for p,k in indices.get(("pad",net,ly),empty).near(point) if p.covers(point)))
    allpads=Index([(g,(pid,pnet,pl)) for g,pid,pnet,pl in pads])
    for vid,net,xy,drill,via_layers in vias:
        if drill<=0:continue
        point=Point(xy); disk=point.buffer(drill/2)
        for geom,(pid,pnet,pl) in allpads.near(disk):
            if via_layers is not None and pl not in via_layers: continue
            if geom.intersects(disk):
                add("via_drill_pad_projection",net,pl,xy,[vid,pid],pad_net=pnet,
                    drill_mm=round(drill,6),span_verified=via_layers is not None)
    return out


def load_board(ns):
    source=Path(ns.board)
    if source.suffix.lower()==".zip":
        with zipfile.ZipFile(source) as z:
            members=[i for i in z.infolist() if i.filename.lower().endswith(".epcb2")]
            if len(members)!=1 or members[0].file_size>256*1024*1024:
                raise ValueError("ZIP must contain one .epcb2 snapshot <=256 MiB")
            raw=z.read(members[0])
        class Memory:
            def read_bytes(self): return raw
        source=Memory()
    from native_board import Board
    board=Board(source,ns.uuid)
    return screen_board(board, net=ns.net, width_ratio=ns.width_ratio)


def screen_board(board, net=None, width_ratio=1.5):
    requested_net = net
    # Reuse Board's parsed native conductors/net/pads; do not re-parse or rewrite the snapshot.
    counts=collections.Counter()
    lines,fills,pads,vias=[],[],[],[]
    for net,objects in sorted(board.objects.items()):
        if requested_net and net!=requested_net: continue
        for kind,key,v in objects:
            counts[kind]+=1
            if kind=="VIA":
                # Span is unknown unless explicitly verified; report as projected overlap only.
                vias.append((key,net,mmxy(v["centerX"],v["centerY"]),v["holeDiameter"]*MM,None))
                continue
            layer=v.get("layerId")
            if layer not in board.layers:
                counts["ignored_layer"]+=1; continue
            if kind=="LINE":
                w=v["width"]*MM
                if not math.isfinite(w) or w<=0:
                    raise ValueError("invalid native line width: "+key)
                lines.append((key,net,layer,mmxy(v["startX"],v["startY"]),mmxy(v["endX"],v["endY"]),w))
            if kind=="FILL":
                poly=solid_polygon(v)
                if poly is not None: fills.append((poly,key,net,layer))
                else: counts["unsupported_fill"]+=1
    if requested_net and requested_net not in board.nets and requested_net not in board.objects: raise ValueError("unknown net: "+requested_net)
    # Include other-net pads for possible drill projection even when --net limits tracks.
    for pname in sorted(board.pad_nets):
        try: p=board.pin(pname)
        except (ValueError,KeyError,TypeError): counts["pad_ambiguous"]+=1; continue
        r=p.get("inscribed_radius_mil",0)*MM
        if p.get("contact_model_supported") is False or not r or not p.get("xy_mil"): counts["pad_unmodelled"]+=1;continue
        g=Point(mmxy(*p["xy_mil"])).buffer(r)
        if p.get("plated_hole_radius_mil"):
            # Avoid using unknown drilled pad plane/annular metal as positive evidence.
            counts["drilled_pad_excluded"]+=1;continue
        ls=p.get("contact_layer_ids") or [p.get("layer_id")]
        for ly in ls:
            if ly in board.layers: pads.append((g,pname,p["net"],ly))
    if not lines: raise ValueError("no supported lines in the queried board/net")
    findings=screen(lines,fills,pads,vias,width_ratio)
    ctx=collections.Counter(x["context"] for x in findings if "context" in x)
    return dict(schema="pcb-route-geometry/v1",status="screened_not_drc",board_uuid=board.uuid,
                board_sha256=board.sha,net=requested_net,layers=sorted(board.layers),width_ratio=width_ratio,
                units="mm",source_units="native_mil",source_counts=dict(counts),explicit_fills=len(fills),
                pad_support_shapes=len(pads),pad_nets_total=len(board.pad_nets),rows=len(findings),
                categories=dict(collections.Counter(x["kind"] for x in findings)),width_context=dict(ctx),
                limits=["Local cue only; no DRC, ampacity, PDN, complete pad/pour coverage or route approval.",
                        "Only explicit single straight-ring solid FILL. POUR boundaries and POURED are never evidence.",
                        "Via/pad overlaps are planar projections; inscribed pad disks miss pad corners and unmapped pads.",
                        "Graph covers native LINE endpoints and endpoint-to-interior contacts; arcs, angled crossings, partial collinear overlaps, chains and width transitions < threshold are outside this screen.",
                        "Whole-span copper is local support only; voids, drill holes and final CAM copper require native review."],
                findings=findings)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("board");ap.add_argument("--uuid");ap.add_argument("--net");ap.add_argument("--output")
    ap.add_argument("--skill-root",type=Path,default=Path(__file__).resolve().parents[1])
    ap.add_argument("--width-ratio",type=float,default=1.5)
    args=ap.parse_args()
    if not math.isfinite(args.width_ratio) or args.width_ratio<=1: ap.error("width ratio must exceed one")
    try:
        sys.path.insert(0,str(args.skill_root/"review"))
        report=load_board(args)
        body=report.pop("findings")
        if args.output:
            dest=Path(args.output)
            if dest.suffix.lower()!=".json" or dest.resolve()==Path(args.board).resolve():
                raise ValueError("output must be a distinct .json report")
            # Never overwrite an existing result, input or native design, including through aliases.
            with dest.open("x",encoding="utf-8") as fp:
                json.dump(dict(**report,findings=body),fp,ensure_ascii=False,separators=(",",":"))
        print(json.dumps(report,ensure_ascii=True))
        return 0
    except (OSError,ImportError,ValueError,TypeError,KeyError,zipfile.BadZipFile) as e:
        print(json.dumps(dict(status="not_screened",error=str(e)),ensure_ascii=True));return 2

if __name__=="__main__":
    sys.exit(main())
