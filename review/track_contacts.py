"""Screen EasyEDA Pro board LINE objects for same-net centreline gaps and overlaps."""
import argparse
import sys
import json
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from shapely import LineString, STRtree, box

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "simulation"))
from native_dc import MM_PER_MIL, documents, select_board

EPS_MM = 1e-6


@dataclass
class Track:
    id: str
    net: str
    layer: int
    width: float
    line: LineString


def read_tracks(path, requested_net, board_id, issues=None):
    """Passing a diagnostics list enables partial results. Other callers retain strict behavior."""
    docs, digest = documents(path, {"PCB": {"LINE"}})
    rows, board_id = select_board(docs["PCB"], board_id)
    tracks = []
    for _, key, row in rows:
        if not row or not row.get("netName"):
            continue
        if requested_net is not None and requested_net != row["netName"]:
            continue
        points = None
        try:
            coords = [(float(row[x])*MM_PER_MIL, float(row[y])*MM_PER_MIL)
                      for x, y in (("startX","startY"), ("endX","endY"))]
            if not all(math.isfinite(v) for pt in coords for v in pt):
                raise ValueError("非有限坐标")
            points = coords
            width = float(row["width"]) * MM_PER_MIL
            if not math.isfinite(width) or width <= 0 or points[0] == points[1] or row.get("layerId") is None:
                raise ValueError("长度、线宽或层号无效")
        except (TypeError, ValueError, KeyError) as error:
            if issues is None:
                raise ValueError(f"{row['netName']} L-ID {row.get('layerId')} 线段 {key}: {error}") from error
            issues.append({"id": key, "net": row["netName"], "layer": row.get("layerId"),
                           "xy_mm": points, "reason": str(error)})
            continue
        tracks.append(Track(key, row["netName"], row["layerId"], width, LineString(points)))
    if not tracks and not issues:
        raise ValueError("所选原生 PCB 或网络没有带网名的直线铜段")
    return board_id, digest, tracks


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
    p.add_argument("--strict", action="store_true", help="遇到无效线段即退出")
    args = p.parse_args()
    try:
        issues = []
        board, digest, tracks = read_tracks(args.board_file, args.net, args.board, None if args.strict else issues)
        items = list(contacts(tracks))
        report = {"board_uuid": board, "board_sha256": digest, "length_unit": "mm",
                  "line_count": len(tracks), "candidate_count": len(items),
                  "scope": "同层同网直线段两两接触，焊盘、过孔及铜面由原生回读复核",
                  "skipped_lines": issues, "candidates": items}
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
