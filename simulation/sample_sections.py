"""从嘉立创原生板提取外层线宽、差分局部间距和名义叠层，供 fields.py 使用。"""
import argparse
import json
import hashlib
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "review"))
from track_contacts import MM_PER_MIL, read_tracks


def stack_records(path, board_uuid):
    active = False
    stack = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        head, body = line.split("||", 1)
        header = json.loads(head)
        body = body.removesuffix("|")
        if header["type"] == "DOCHEAD":
            doc = json.loads(body)
            active = doc.get("docType") == "PCB" and doc.get("uuid") == board_uuid
        elif active and header["type"] == "LAYER_PHYS":
            key = json.loads(header["id"])[1]
            ticket = header.get("ticket", 0)
            if key not in stack or ticket >= stack[key][0]:
                stack[key] = (ticket, json.loads(body) if body else None)
    return {key: value for key, (_, value) in stack.items() if value}


def parallel_spans(pos, neg, spec):
    minimum_length = spec.get("minimum_overlap_mm", .25)
    min_gap, max_gap = spec["gap_search_mm"]
    spans = []
    for a in pos:
        (x1, y1), (x2, y2) = a.line.coords
        length = a.line.length
        dx, dy = (x2 - x1)/length, (y2 - y1)/length
        for b in neg:
            if abs(a.width - b.width) > .002:
                continue
            (px, py), (qx, qy) = b.line.coords
            if abs((qx-px)*dy - (qy-py)*dx) > .005:
                continue
            first, last = sorted([(px-x1)*dx + (py-y1)*dy, (qx-x1)*dx + (qy-y1)*dy])
            overlap = min(length, last) - max(0., first)
            width = (a.width + b.width)/2
            gap = abs((px-x1)*dy - (py-y1)*dx) - width
            if overlap >= minimum_length and min_gap <= gap <= max_gap:
                spans.append((overlap, gap, width, a.id, b.id))
    return sorted(spans, reverse=True)


def extract(path, cfg):
    issues = []
    uuid, digest, tracks = read_tracks(path, None, cfg.get("board_uuid"), None if cfg.get("strict") else issues)
    layers = stack_records(path, uuid)
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("读取期间板图发生变更，请在保存后的同一副本上重试")
    copper_id = cfg["outer_copper_id"]
    cu, ins, mask = [layers[i] for i in (copper_id, cfg["dielectric_id"], cfg["mask_id"])]
    shared = {"height_mm": ins["thickness"] * MM_PER_MIL, "dk": ins["permittivity"],
              "mask_mm": mask["thickness"]*MM_PER_MIL, "mask_dk": mask["permittivity"],
              "copper_mm": cu["thickness"]*MM_PER_MIL, "meshes": cfg["meshes"]}
    nets = {}
    for track in tracks:
        if track.layer == copper_id:
            nets.setdefault(track.net, []).append(track)
    result = []
    for net in cfg.get("single_nets", []):
        for width in sorted({round(t.width, 4) for t in nets[net]}):
            result.append({"name": f"{net} {width:g} mm", "width_mm": width, **shared})
    for spec in cfg.get("pairs", []):
        p, n = spec["nets"]
        spans = parallel_spans(nets[p], nets[n], spec)
        if not spans:
            raise ValueError(f"{p}/{n} 没有落在设定范围内的平行直线")
        overlap, gap, width, a, b = spans[0]
        result.append({"name": f"{p}/{n}", "width_mm": round(width,4), "gap_mm": round(gap,4),
                       "overlap_mm": overlap, "line_ids": [a,b], **shared})
    if not result:
        raise ValueError("请指定单线网名或差分网络对")
    return {"board_sha256": digest, "board_uuid": uuid,
            "reference": cfg["reference"], "sections": result, "skipped_lines": issues}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("board", type=Path)
    cli.add_argument("config", type=Path)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    result = extract(args.board, json.loads(args.config.read_text(encoding="utf-8-sig")))
    with args.out.open("x", encoding="utf8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False, allow_nan=False)
