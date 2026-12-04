"""从嘉立创 .epcb2 的指定网络提取分层直线和普通通孔，生成 copper.py 的输入。"""
import argparse
from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path

from shapely import LineString, Point, STRtree

MM_PER_MIL = 0.0254
EPS = 1e-6  # coordinate round-off in mm; do not bridge an actual copper gap


def documents(path, wanted):
    """Read one snapshot. wanted maps document types to record types (None means all)."""
    raw = path.read_bytes()
    docs = {name: {} for name in wanted}
    active = None
    for line in raw.decode("utf-8-sig").splitlines():
        if not line.strip():
            continue
        head, body = line.split("||", 1)
        head = json.loads(head)
        body = body.removesuffix("|")
        kind = head["type"]
        if kind == "DOCHEAD":
            info = json.loads(body)
            dtype = info.get("docType")
            active = docs[dtype].setdefault(info["uuid"], {}) if dtype in wanted else None
        elif active is not None and "id" in head and (wanted[dtype] is None or kind in wanted[dtype]):
            key = (kind, head["id"])
            ticket = head.get("ticket", 0)
            if key not in active or ticket >= active[key][0]:
                active[key] = (ticket, body)
    result = {kind: {uid: [(t, key, json.loads(body)) for (t, key), (_, body) in records.items() if body]
                     for uid, records in group.items()} for kind, group in docs.items()}
    return result, hashlib.sha256(raw).hexdigest()


def select_board(boards, selected):
    if selected is None and len(boards) == 1:
        selected = next(iter(boards))
    if selected not in boards:
        raise ValueError(f"请选择 PCB UUID，文件内可选 {list(boards)}")
    return boards[selected], selected


def native(path, selected):
    docs, digest = documents(path, {"PCB": None})
    rows, selected = select_board(docs["PCB"], selected)
    return rows, selected, digest


def inventory(rows, net):
    refs = {v["parentId"]:v["value"] for k, _, v in rows
            if k == "ATTR" and v.get("key") == "Designator" and v.get("parentId")}
    pads = set()
    traces = defaultdict(list)
    vias, blocked = [], []
    enabled_copper = set()
    for kind, key, v in rows:
        if kind == "LAYER" and v.get("use") and v.get("layerType") in ("TOP","BOTTOM","SIGNAL","POWER","PLANE"):
            enabled_copper.add(v["layerId"])
        if kind == "PAD_NET" and v.get("padNet") == net:
            _, comp, pin, *_ = json.loads(key)
            pads.add(f"{refs.get(comp, comp)}.{pin}")
        if v.get("netName") != net:
            continue
        if kind == "LINE":
            coords = [(v[x]*MM_PER_MIL,v[y]*MM_PER_MIL) for x,y in (("startX","startY"),("endX","endY"))]
            line = LineString(coords)
            width = v["width"]*MM_PER_MIL
            if width <= 0 or line.length <= EPS or not math.isfinite(width+line.length):
                raise ValueError(f"线段 {key} 尺寸无效")
            traces[v["layerId"]].append((key,line,width))
        elif kind == "VIA":
            if v.get("viaType") != "NORMAL" or v.get("unusedInnerLayers") or v.get("startLayer") or v.get("endLayer"):
                blocked.append([kind,key,"非普通整板通孔或存在分层焊盘设置"])
            else:
                vias.append((key, Point(v["centerX"]*MM_PER_MIL,v["centerY"]*MM_PER_MIL),
                             v["holeDiameter"]*MM_PER_MIL,v["viaDiameter"]*MM_PER_MIL))
        elif kind not in ("NET", "PAD_NET"):
            blocked.append([kind,key,"需要按实际铜域或该原生图元另建模"])
    return pads, traces, vias, blocked, enabled_copper


def connect_lines(items):
    """Split geometric centreline intersections. Reject shared-area/end-cap-only connections."""
    cuts = [{0., line.length} for _,line,_ in items]
    if not items:
        return cuts
    tree = STRtree([line for _,line,_ in items])
    widest = max(w for _,_,w in items)
    for i,(aid,a,aw) in enumerate(items):
        search = a.buffer((aw+widest)/2 + EPS).envelope
        for j0 in tree.query(search):
            j = int(j0)
            if j <= i:
                continue
            bid,b,bw = items[j]
            if a.distance(b) > (aw+bw)/2 + EPS:
                continue
            contact = a.intersection(b)
            if contact.is_empty:
                near = [(Point(c), b) for c in a.coords] + [(Point(c), a) for c in b.coords]
                points = [p for p,line in near if p.distance(line) <= EPS]
                if not points:
                    raise ValueError(f"{aid}/{bid} 只靠铜边/端帽接触，请核对铜面或删除多余线")
            elif contact.geom_type == "Point":
                points = [contact]
            else:
                raise ValueError(f"{aid}/{bid} 含重叠中心线，请先明确实际铜域")
            for p in points:
                cuts[i].add(a.project(p))
                cuts[j].add(b.project(p))
    return cuts


def node(layer, point):
    x,y = point.coords[0]
    return f"L{layer}@{round(x/EPS)},{round(y/EPS)}"


def extract(path, cfg):
    rows, uuid, digest = native(path,cfg.get("board_uuid"))
    if "board_sha256" in cfg and digest != cfg["board_sha256"]:
        raise ValueError("当前板图与端子配置的 SHA-256 不一致")
    paths = []
    receipts = []
    for case in cfg["nets"]:
        name = case["net"]
        if not name:
            raise ValueError("请指定带名称的信号或电源网")
        pads, tracks, vias, blocked, enabled = inventory(rows,name)
        if blocked:
            raise ValueError(f"{name} 含未建模的铜对象 {blocked[:8]}")
        if not tracks:
            raise ValueError(f"{name} 没有带网名的直线")
        heights = {int(k): float(v) for k,v in cfg["layer_z_mm"].items()}
        thickness = {int(k): float(v) for k,v in cfg["copper_um"].items()}
        if any(not math.isfinite(z) for z in heights.values()) or len(set(heights.values())) != len(heights):
            raise ValueError("各铜层高度必须是不同的有限数")
        layers = sorted(heights, key=heights.get)
        if enabled and (enabled != set(layers) or not set(tracks) <= enabled):
            raise ValueError(f"层高输入与板内启用的铜层不符，板内 {sorted(enabled)}")
        if not set(tracks) <= set(layers) or any(not math.isfinite(thickness.get(l, 0)) or thickness.get(l,0)<=0 for l in tracks):
            raise ValueError("涉及的铜层需要高度和正的铜厚")
        if len(layers)<2 and vias:
            raise ValueError("存在通孔，至少需要两层的中心高度")
        plating = float(cfg["via_plating_um"])
        if not math.isfinite(plating) or plating <= 0:
            raise ValueError("请指定正的成品孔壁铜厚")
        padmap = case.get("pads", {})
        if set(padmap) != pads:
            raise ValueError(f"{name} 所有原生 PAD_NET 需与声明逐一对应，缺少 {sorted(pads-set(padmap))}，多余 {sorted(set(padmap)-pads)}")
        if pads and not case.get("pad_review"):
            raise ValueError("请记录核对全部端子实际接触面、层别和分叉的来源 pad_review")
        ports = {**padmap, **case.get("ports", {})}
        if set(padmap) & set(case.get("ports",{})):
            raise ValueError("测点端口与焊盘名称重复")
        via_at = defaultdict(list)
        seen = []
        edges = []
        for vid,p,drill,diam in vias:
            if not 0 < drill < diam:
                raise ValueError(f"过孔 {vid} 缺少有效的成品孔和焊环尺寸")
            if any(p.distance(other) <= (diam+size)/2 + EPS for other,size in seen):
                raise ValueError("通孔焊环相碰或重叠，请用实际环形铜核对")
            seen.append((p,diam))
            for l in layers:
                via_at[l].append((vid,p,diam))
            for a,b in zip(layers,layers[1:]):
                edges.append({"kind":"via","ends":[node(a,p),node(b,p)],"length_mm":heights[b]-heights[a],
                              "finished_hole_mm":drill,"plating_um":plating,"primitive_id":vid,"layers":[a,b]})
        mapped = {}
        via_layers = defaultdict(set)
        for layer,items in tracks.items():
            cuts = connect_lines(items)
            for i,(track_id,line,width) in enumerate(items):
                for vid,p,diam in via_at[layer]:
                    gap = p.distance(line)
                    if gap <= EPS:
                        cuts[i].add(line.project(p))
                        via_layers[vid].add(layer)
                    elif gap <= (width+diam)/2 + EPS:
                        raise ValueError(f"{vid}/{track_id} 仅碰过孔焊环，请以过孔中心或面铜计算")
                for label,port in ports.items():
                    if port["layer"] == layer:
                        pos = Point(port["xy_mm"])
                        if pos.distance(line) <= EPS:
                            cuts[i].add(line.project(pos))
                            mapped[label] = node(layer, pos)
                marks = sorted(cuts[i])
                for a,b in zip(marks,marks[1:]):
                    if b-a <= EPS:
                        continue
                    ends=[node(layer,line.interpolate(a)),node(layer,line.interpolate(b))]
                    edges.append({"kind":"trace","ends":ends,"length_mm":b-a,"width_mm":width,
                                  "copper_um":thickness[layer],"primitive_id":track_id,"layer":layer})
        if set(mapped) != set(ports):
            raise ValueError(f"端口不在已支持的同层铜线中心线上 {sorted(set(ports)-set(mapped))}")
        # A declared anchor is not evidence of a through-hole or a pad carrying several
        # unjoined traces. Refuse those cases at input and retain the scoped model label.
        if any(len(via_layers[vid])<2 for vid, *_ in vias):
            raise ValueError("通孔未在至少两层接到实际直线中心，可能通过焊盘/铺铜分流")
        src, sink = mapped[case["source"]],mapped[case["sink"]]
        if src == sink:
            raise ValueError("端口重合")
        neighbors=defaultdict(set)
        for e in edges:
            a,b=e["ends"]
            neighbors[a].add(b)
            neighbors[b].add(a)
        visited={src}
        todo=[src]
        while todo:
            new=neighbors[todo.pop()] - visited
            visited.update(new)
            todo.extend(new)
        if visited != set(neighbors) or sink not in visited:
            raise ValueError("存在断开的铜分组，请核对焊盘接触或漏建的层间通路")
        paths.append({"name":name, "source":src, "sink":sink, "edges":edges,
                      "operating_points":case["operating_points"]})
        receipts.append({"net":name, "pad_anchors":padmap,"port_nodes":mapped,"pad_review":case.get("pad_review"),
                         "lines":sum(map(len,tracks.values())),"vias":len(vias)})
    if not paths:
        raise ValueError("至少需要指定一个网络")
    return {"board_sha256":digest,"board_uuid":uuid,"model_scope":"line centres and normal plated via barrels; ideal verified pad anchors; excludes pad spreading, plane and component resistances",
            "native_evidence":receipts,"paths":paths}


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("board",type=Path)
    cli.add_argument("--config",type=Path)
    cli.add_argument("--inspect",metavar="NET",help="查看网络的原生端子、直线端点毫米坐标、层和不支持对象")
    cli.add_argument("--board-uuid")
    cli.add_argument("--out",type=Path,help="写入不存在的新 JSON")
    args=cli.parse_args()
    if bool(args.inspect)==bool(args.config):
        cli.error("请选择 --inspect NET 或 --config JSON")
    if args.inspect:
        rows,uid,digest=native(args.board,args.board_uuid)
        pads,lines,vias,unknown,layers=inventory(rows,args.inspect)
        result={"board_sha256":digest,"board_uuid":uid,"net":args.inspect,"enabled_layer_ids":sorted(layers),
                "pad_refs":sorted(pads),"unsupported":unknown,"vias":[[k,list(p.coords[0]),h,d] for k,p,h,d in vias],
                "lines":[{"native_id":key,"layer":layer,"xy_mm":list(line.coords),"width_mm":w}
                         for layer,items in lines.items() for key,line,w in items]}
    else:
        if not args.out:
            cli.error("生成 copper.py 输入需要 --out")
        cfg=json.loads(args.config.read_text(encoding="utf-8-sig"))
        if args.board_uuid:
            cfg["board_uuid"]=args.board_uuid
        result=extract(args.board,cfg)
    content=json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False)
    if args.out:
        with args.out.open("x",encoding="utf8") as f:
            f.write(content)
    else:
        print(content)


if __name__=="__main__":
    try:
        main()
    except (ValueError,KeyError,OSError) as exc:
        raise SystemExit(str(exc))
