"""Draw same-scale placement candidates, optionally overlay independently trial-routed connections."""
import argparse
import hashlib
import json
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from place import obstacle_items, rotate, rotated_bounds

COLORS = ["#c44620", "#13778a", "#744bb4", "#2879b1", "#926d15", "#287551"]
INK = "#183448"


def font(size):
    for name in ("msyh.ttc", "NotoSansCJK-Regular.ttc", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size=size)
        except OSError:
            pass
    return ImageFont.load_default(size=size)


def draw(project, result, output, group, routes=None, side="both"):
    data = json.loads(project.read_text(encoding="utf-8-sig"))
    plans = json.loads(result.read_text(encoding="utf-8-sig"))
    if plans["project_sha256"] != hashlib.sha256(project.read_bytes()).hexdigest():
        raise ValueError("Project and candidates have different fingerprints")
    paths = [p for p in data["paths"] if p["group"] == group]
    if not paths:
        raise ValueError(f"Unknown path group: {group}")
    plans = plans["candidates"]
    labels = data.get("labels", {})
    width, height = 774, 610
    page = Image.new("RGB", (width * min(2,len(plans)), 112 + height * math.ceil(len(plans)/2) + 120), "white")
    pen = ImageDraw.Draw(page)
    style = {s:font(s) for s in (13,15,16,18,20,25,32)}
    def label(pt, s, size, color=INK, **opts):
        pen.text(pt, s, font=style[size], fill=color, **opts)
    label((30,14), labels.get("title","元件摆位比较"),32)
    subtitle = labels.get(group, group)
    label((32,71), subtitle,20)
    xmin,ymin,xmax,ymax=data["region"]
    scale=min((width-85)/(xmax-xmin),(height-125)/(ymax-ymin))
    for index,(name,plan) in enumerate(plans.items()):
        left,top = (index%2)*width+44,(index//2)*height+135
        label((left,top-10), labels.get(name,name),25)
        x0,y0=left,top+48+(ymax-ymin)*scale
        def pos(p):
            return (x0+(p[0]-xmin)*scale, y0-(p[1]-ymin)*scale)
        def box_points(b):
            return [pos((b[0],b[3])),pos((b[2],b[1]))]
        region=data["region"]
        pen.rectangle(box_points(region),fill="#f7f9fa",outline="#b1c1c9")
        for val in range(math.ceil(xmin/5)*5, math.ceil(xmax),5):
            u,_=pos((val,ymin))
            pen.line((u,top+48,u,y0),fill="#e5eaed")
            label((u,y0+3),str(val),13,anchor="mt")
        for val in range(math.ceil(ymin/5)*5,math.ceil(ymax),5):
            _,v=pos((xmin,val))
            pen.line((x0,v,pos((xmax,val))[0],v),fill="#e5eaed")
            label((x0-4,v),str(val),13,anchor="rm")
        sides = plan.get("sides", {})
        for b, occupied in obstacle_items(data):
            if side != "both" and side not in occupied:
                continue
            clipped=[max(b[0],xmin),max(b[1],ymin),min(b[2],xmax),min(b[3],ymax)]
            if clipped[0]<clipped[2] and clipped[1]<clipped[3]:
                pen.rectangle(box_points(clipped),fill="#dce2e4",outline="#c1cbd0")
        centers={}
        for ref,(x,y,t) in plan["poses"].items():
            part=data["parts"][ref]
            face = sides.get(ref, part.get("side","top"))
            if side != "both" and side != face:
                continue
            b=rotated_bounds(part["bounds"],t,face)+[x,y,x,y]
            pen.rectangle(box_points(b),fill=None if face=="bottom" else "#ecf1f5",outline="#be7844" if face=="bottom" else "#61798b",width=2)
            centers[ref]=pos(((b[0]+b[2])/2,(b[1]+b[3])/2))
            for dx,dy,*_ in part["pads"].values():
                a,c=rotate(dx,dy,t,face)
                u,v=pos((x+a,y+c))
                pen.ellipse((u-2,v-2,u+2,v+2),fill="#8498a8")
        board_links=0
        total_trial=0.
        for n,path in enumerate(paths):
            key=path["name"]
            line_color=COLORS[n%len(COLORS)]
            points=plan["metrics"][key]["points"]
            if routes:
                expected=list(zip(path["pins"],path["pins"][1:]+([path["pins"][0]] if path.get("loop") else [])))
                pieces=routes[name][key]
                if [(s["a"],s["b"]) for s in pieces]!=expected:
                    raise ValueError("Trial endpoints do not match the selected project")
                for j,piece in enumerate(pieces):
                    line=piece["points"]
                    if line is None:
                        continue
                    if math.dist(line[0],points[j])>1e-5 or math.dist(line[-1],points[(j+1)%len(points)])>1e-5:
                        raise ValueError("Trial geometry does not match placement")
                    owner = piece["a"].rsplit(".",1)[0]
                    chunks = piece.get("pieces", [{"side": sides.get(owner,"top"), "points": line}])
                    for chunk in chunks:
                        if side in ("both", chunk["side"]) and len(chunk["points"]) > 1:
                            pen.line([pos(p) for p in chunk["points"]], fill=line_color, width=2 if piece["internal"] else 5)
                    if piece.get("via"):
                        u,v = pos(chunks[0]["points"][-1])
                        pen.ellipse((u-5,v-5,u+5,v+5),outline=line_color,width=2)
                    if not piece["internal"]:
                        board_links+=1
                        total_trial+=sum(math.dist(a,b) for a,b in zip(line,line[1:])) + piece.get("barrel_mm",0)
            else:
                chain=points+([points[0]] if path.get("loop") else [])
                names=path["pins"] + (path["pins"][:1] if path.get("loop") else [])
                for j,(a,b) in enumerate(zip(chain,chain[1:])):
                    faces = [sides.get(pin.rsplit(".",1)[0],data.get("anchor_sides",{}).get(pin,"top")) for pin in names[j:j+2]]
                    if side=="both" or faces==[side,side]:
                        pen.line([pos(a),pos(b)],fill=line_color,width=3)
            for pin,pt in zip(path["pins"],points):
                if side not in ("both", sides.get(pin.rsplit(".",1)[0],data.get("anchor_sides",{}).get(pin,"top"))):
                    continue
                u,v=pos(pt)
                pen.ellipse((u-3,v-3,u+3,v+3),fill=line_color,outline="white")
        for ref,(u,v) in centers.items():
            bottom = sides.get(ref) == "bottom"
            label((u,v+(13 if bottom and side=="both" else 0)),ref+(" 背" if bottom else ""),15,anchor="mm",stroke_width=2,stroke_fill="white")
        legend_x=left
        for n,p in enumerate(paths):
            key=p["name"]
            legend=labels.get(key,key)
            pen.line((legend_x,y0+40,legend_x+24,y0+40),fill=COLORS[n%len(COLORS)],width=4)
            label((legend_x+31,y0+40),legend,16,anchor="lm")
            legend_x+=44+pen.textlength(legend,font=style[16])
        spans=sum(plan["metrics"][p["name"]]["span_mm"] for p in paths)
        caption=(f"器件间试走 {board_links} 段，共 {total_trial:.2f} mm" if routes else f"焊盘路径估计 {spans:.2f} mm")
        label((left,y0+63),caption,18)
    footer=labels.get(group+"_footer", labels.get("footer","灰色为固定障碍。网格坐标单位为 mm。"))
    label((32,page.height-44),footer,18)
    page.save(output)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project",type=Path)
    parser.add_argument("candidates",type=Path)
    parser.add_argument("png",type=Path)
    parser.add_argument("--group",required=True)
    parser.add_argument("--routes",type=Path)
    parser.add_argument("--side", choices=["top","bottom","both"], default="both")
    args=parser.parse_args()
    overlay=json.loads(args.routes.read_text(encoding="utf8")) if args.routes else None
    draw(args.project,args.candidates,args.png,args.group,overlay,args.side)
