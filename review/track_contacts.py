"""Screen EasyEDA Pro board LINE objects for same-net centreline gaps and overlaps."""
import argparse
import hashlib
import json
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from shapely import LineString, STRtree, box

MM_PER_MIL = 0.0254
EPS_MM = 1e-6


@dataclass
class Track:
    id: str
    net: str
    layer: int
    width: float
    line: LineString


def read_tracks(path, requested_net, board_id):
    raw = path.read_bytes()
    boards = {}
    active = None
    for number, row in enumerate(raw.decode("utf-8-sig").splitlines(), 1):
        if not row.strip():
            continue
        header, sep, body = row.partition("||")
        if not sep:
            raise ValueError(f"行 {number} 不是受支持的原生记录")
        body = body.removesuffix("|")
        head = json.loads(header)
        record_type = head["type"]
        if record_type == "DOCHEAD":
            props = json.loads(body)
            active = None
            if props.get("docType") == "PCB":
                active = boards.setdefault(props["uuid"], {})
        elif active is not None and record_type == "LINE":
            key = head["id"]
            ticket = head.get("ticket", 0)
            if key not in active or ticket >= active[key][0]:
                active[key] = (ticket, json.loads(body) if body else None)

    if board_id is None and len(boards) == 1:
        board_id = next(iter(boards))
    if board_id not in boards:
        raise ValueError(f"请用 --board 选择 PCB 文档，可选 {list(boards)}")
    tracks = []
    for key, (_, row) in boards[board_id].items():
        if not row or not row.get("netName"):
            continue
        if requested_net is not None and requested_net != row["netName"]:
            continue
        points = [(row[x] * MM_PER_MIL, row[y] * MM_PER_MIL)
                  for x, y in (("startX", "startY"), ("endX", "endY"))]
        width = row["width"] * MM_PER_MIL
        if not all(math.isfinite(v) for pt in points for v in pt) or not math.isfinite(width):
            raise ValueError(f"线段 {key} 存在非有限坐标或线宽")
        if width <= 0 or points[0] == points[1]:
            raise ValueError(f"线段 {key} 的长度或线宽为零，请单独检查")
        tracks.append(Track(key, row["netName"], row["layerId"], width, LineString(points)))
    if not tracks:
        raise ValueError("所选原生 PCB 或网络没有带网名的直线铜段")
    return board_id, hashlib.sha256(raw).hexdigest(), tracks


def contacts(tracks):
    groups = defaultdict(list)
    for t in tracks:
        groups[t.net, t.layer].append(t)
    for (net, layer), group in groups.items():
        tree = STRtree([t.line for t in group])
        widest = max(t.width for t in group)
        for index, first in enumerate(group):
            x1, y1, x2, y2 = first.line.bounds
            margin = (first.width + widest) / 2 + EPS_MM
            candidates = tree.query(box(x1 - margin, y1 - margin, x2 + margin, y2 + margin))
            for other in sorted(int(i) for i in candidates if i > index):
                second = group[other]
                gap = first.line.distance(second.line)
                if gap > (first.width + second.width) / 2 + EPS_MM:
                    continue
                if gap <= EPS_MM:
                    length = first.line.intersection(second.line).length
                    if length <= EPS_MM:
                        continue
                    issue = {"kind": "collinear_overlap", "overlap_mm": round(length, 6)}
                else:
                    issue = {"kind": "copper_touches_without_centreline_contact",
                             "centreline_gap_mm": round(gap, 6)}
                yield dict(issue, net=net, layer=layer, ids=[first.id, second.id],
                           ends_mm=[list(first.line.coords), list(second.line.coords)])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("board_file", type=Path)
    p.add_argument("--board", help="原生文件中 PCB 文档的 UUID，多板时指定")
    p.add_argument("--net", help="只审查指定网名")
    p.add_argument("--output", type=Path, help="写入 JSON，新文件或已有 .json 报告")
    args = p.parse_args()
    try:
        board, digest, tracks = read_tracks(args.board_file, args.net, args.board)
        items = list(contacts(tracks))
        report = {"board_uuid": board, "board_sha256": digest, "length_unit": "mm",
                  "line_count": len(tracks), "candidate_count": len(items),
                  "scope": "同层同网直线段两两接触，焊盘、过孔及铜面由原生回读复核",
                  "candidates": items}
        result = json.dumps(report, ensure_ascii=False, indent=2)
        if args.output:
            if args.output.suffix.lower() != ".json" or args.output.resolve() == args.board_file.resolve():
                raise ValueError("输出应为单独的 JSON 报告文件")
            args.output.write_text(result + "\n", encoding="utf-8")
        else:
            print(result)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        p.exit(2, f"{exc}\n")


if __name__ == "__main__":
    main()
