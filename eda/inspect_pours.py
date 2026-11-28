"""回读嘉立创板源铺铜缓存和 Gerber 区域，生成逐层诊断。"""
import argparse
from collections import defaultdict
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import re
from zipfile import BadZipFile, ZipFile


def record_key(identifier, kind):
    if isinstance(identifier, str) and identifier.startswith("["):
        key = json.loads(identifier)
        if len(key) == 2 and key[0] == kind:
            return key[1]
    return identifier


def current_candidates(versions):
    """同一对象按最高票号取快照。缺票号的记录可能更新；相同正文去重。"""
    numbered = [ticket for ticket, _ in versions if type(ticket) is int]
    latest = max(numbered, default=None)
    candidates = []
    for ticket, item in versions:
        if type(ticket) is int and ticket != latest:
            continue
        if item not in candidates:
            candidates.append(item)
    return candidates


def board_records(data):
    records = defaultdict(list)
    in_board = found_board = False
    for line in data.decode("utf-8-sig").splitlines():
        header, separator, body = line.partition("||")
        if not separator:
            continue
        meta = json.loads(header)
        kind = meta.get("type")
        body = body.removesuffix("|")
        if kind == "DOCHEAD":
            in_board = json.loads(body).get("docType") == "PCB"
            if found_board and in_board:
                raise ValueError("同一板文件含多份 PCB 文档，请分别导出后核查")
            found_board |= in_board
        if in_board and kind in {"POUR", "POURED", "LAYER", "ACTIVE_LAYER"}:
            key = record_key(meta.get("id"), kind)
            item = json.loads(body) if body else None
            if item is not None and not isinstance(item, dict):
                raise ValueError(f"{kind} {key} 正文应为对象")
            records[kind, key].append((meta.get("ticket"), item))
    if not found_board:
        raise ValueError("未找到 .epcb2 的 PCB 文档区")
    return records


def style_name(style):
    if isinstance(style, list):
        style = style[0] if style else None
    elif isinstance(style, dict):
        style = style.get("pourType")
    return str(style or "未知").upper()


def path_count(shape):
    """Flat paths count once; a compound path may have several non-empty contours."""
    path = shape.get("path")
    if not isinstance(path, list) or not path:
        return 0
    if isinstance(path[0], list):
        return sum(bool(contour) for contour in path)
    return 1


def fill_status(style, paths, solid):
    if paths is None:
        return "current_fill_unconfirmed"
    if not paths:
        return "missing_cached_fill"
    if not solid:
        return "solid_fill_missing" if style_name(style) == "SOLID" else "paths_without_solid"
    return "cached_fill_present"


def combined_status(statuses):
    for state in ("current_fill_unconfirmed", "missing_cached_fill", "solid_fill_missing",
                  "paths_without_solid", "cached_fill_present"):
        if state in statuses:
            return state
    return "no_pour_definitions"


def inspect_board(data):
    definitions, layers = {}, {}
    fills = defaultdict(list)
    uncertain = set()
    active_layer = None
    issues = []
    for (kind, key), versions in board_records(data).items():
        candidates = current_candidates(versions)
        if len(candidates) > 1:
            issues.append({"type": kind, "id": key, "reason": "conflicting_versions"})
            if kind == "POURED":
                uncertain.update((item or {}).get("targetId") or key for item in candidates)
            elif kind == "POUR":
                uncertain.add(key)
                # Retain only metadata shared by every possible revision.
                items = [item or {} for item in candidates]
                definitions[key] = {k: v for k, v in items[0].items()
                                    if all(k in row and row[k] == v for row in items[1:])}
            continue
        item = candidates[0]
        if item is None:
            continue
        if kind == "POUR":
            definitions[key] = item
        elif kind == "POURED":
            owner = item.get("targetId") or key
            shapes = item.get("pourFill", [item])
            if not isinstance(shapes, list) or any(not isinstance(s, dict) for s in shapes):
                raise ValueError(f"POURED {key} 的填充格式未知")
            fills[owner].extend(s for s in shapes if path_count(s))
        elif kind == "LAYER" and item.get("use"):
            layers[item.get("layerId", key)] = {"name": item.get("layerName"),
                "type": item.get("layerType"), "show_in_file": item.get("show")}
        elif kind == "ACTIVE_LAYER":
            active_layer = item.get("layerId")

    regions = []
    for key, item in definitions.items():
        layer_id = item.get("layerId")
        shapes = fills.get(key, [])
        paths = contours = solid = None
        if key not in uncertain:
            paths = len(shapes)
            contours = sum(path_count(s) for s in shapes)
            solid = sum(shape.get("fill") is True or shape.get("fill") == 1 for shape in shapes)
        style = item.get("pourType")
        regions.append({"id": key, "name": item.get("name"), "net": item.get("netName"),
                        "layer_id": layer_id, "layer": layers.get(layer_id), "style": style,
                        "cached_shapes": paths, "path_count": contours, "solid_shapes": solid,
                        "status": fill_status(style, paths, solid)})
    statuses = {row["status"] for row in regions}
    if uncertain:
        statuses.add("current_fill_unconfirmed")
    return {"sha256": sha256(data).hexdigest(), "status": combined_status(statuses),
            "active_layer_id": active_layer, "active_layers": layers, "regions": regions,
            "regions_without_cache": [row["id"] for row in regions if row["cached_shapes"] == 0],
            "cache_without_definition": sorted((set(fills) | uncertain) - definitions.keys(), key=str),
            "record_issues": issues, "layer_summary": summarize_layers(layers, regions)}


def summarize_layers(layers, regions):
    copper_types = {"TOP", "BOTTOM", "SIGNAL", "PLANE"}
    groups = {key: [] for key, layer in layers.items() if layer["type"] in copper_types}
    for row in regions:
        groups.setdefault(row["layer_id"], []).append(row)
    summary = []
    for key, rows in groups.items():
        layer = layers.get(key, {})
        kind = layer.get("type")
        # EasyEDA internal copper slots start at layerId 15 (Inner1).
        suffixes = []
        if kind in {"TOP", "BOTTOM"}:
            suffixes = [".GTL" if kind == "TOP" else ".GBL"]
        elif kind in {"SIGNAL", "PLANE"} and isinstance(key, int) and 15 <= key <= 46:
            suffixes = [f".G{key - 14}", f".GP{key - 14}"]
        counts = {}
        for field in ("cached_shapes", "path_count", "solid_shapes"):
            values = [row[field] for row in rows]
            counts[field] = None if None in values else sum(values)
        summary.append({"layer_id": key, "name": layer.get("name"), "type": kind,
                        "gerber_suffixes": suffixes, "region_count": len(rows),
                        "nets": sorted({r["net"] for r in rows if r["net"]}),
                        "styles": sorted({style_name(r["style"]) for r in rows}),
                        "status": combined_status({r["status"] for r in rows}), **counts})
    def stack_order(layer):
        group = {"TOP": 0, "SIGNAL": 1, "PLANE": 1, "BOTTOM": 2}.get(layer["type"], 3)
        key = layer["layer_id"]
        return group, key if isinstance(key, int) else 1000, str(key)
    return sorted(summary, key=stack_order)

def is_gerber_copper(name):
    return bool(re.fullmatch(r"\.(?:GTL|GBL|GP?\d+)", PurePosixPath(name).suffix.upper()))


def region_counts(name, data):
    commands = re.findall(rb"(?:^|\*)\s*(G3[67])(?=\s*\*)", data)
    return {"member": name, "regions_started": commands.count(b"G36"),
            "regions_ended": commands.count(b"G37")}


def gerber_zip(archive):
    return [region_counts(name, archive.read(name)) for name in archive.namelist()
            if is_gerber_copper(name)]


def inspect_path(path):
    if path.suffix.lower() == ".epcb2":
        return {"path": str(path), "boards": [inspect_board(path.read_bytes())]}
    if path.suffix.lower() != ".zip":
        raise ValueError("输入应为 .epcb2、包含板文件的 ZIP 或 Gerber ZIP")
    with ZipFile(path) as package:
        names = package.namelist()
        boards = []
        for name in names:
            if PurePosixPath(name).suffix.lower() == ".epcb2":
                boards.append({"member": name, **inspect_board(package.read(name))})
        gerbers = []
        direct_layers = gerber_zip(package)
        if direct_layers:
            gerbers.append({"copper_layers": direct_layers})
        for name in names:
            member = PurePosixPath(name)
            if member.suffix.lower() == ".zip" and "gerber" in member.stem.lower():
                data = package.read(name)
                with ZipFile(BytesIO(data)) as nested:
                    gerbers.append({"member": name, "sha256": sha256(data).hexdigest(),
                                    "copper_layers": gerber_zip(nested)})
    if not boards and not gerbers:
        raise ValueError("ZIP 中未找到板文件或可识别的 Gerber 铜层")
    return {"path": str(path), "boards": boards, "gerber_archives": gerbers}


STATUS_TEXT = {
    "no_pour_definitions": "无铺铜定义", "cached_fill_present": "有填充缓存",
    "missing_cached_fill": "缺少填充缓存", "solid_fill_missing": "实心样式缺实心填充",
    "paths_without_solid": "仅路径，核对设计样式", "current_fill_unconfirmed": "当前填充待确认",
}


def cell(value):
    return str(value).replace("|", "&#124;").replace("\n", " ")


def markdown(results):
    lines = []
    for result in results:
        lines.extend([f"## {cell(result['path'])}", ""])
        if "error" in result:
            lines.extend([f"读取失败：{cell(result['error'])}", ""])
            continue
        archives = result.get("gerber_archives", [])
        boards = result["boards"]
        for board in boards:
            lines.extend([f"板文件 SHA-256 `{board['sha256']}`", "",
                          "| 铜层 | 网络 / 样式 | 定义 | 路径数 / 实心图形数 | 板源判断 | 同包 Gerber G36/G37 | 原生画布 / 截图 |",
                          "| --- | --- | ---: | ---: | --- | --- | --- |"])
            for layer in board["layer_summary"]:
                name = layer["name"] or f"层 ID {layer['layer_id']}"
                design = ", ".join(layer["nets"]) + " / " + ", ".join(layer["styles"])
                shapes = "待确认" if layer["cached_shapes"] is None else f"{layer['path_count']} / {layer['solid_shapes']}"
                gerber = "未关联"
                if len(boards) == 1 and len(archives) == 1:
                    matches = [g for g in archives[0]["copper_layers"]
                               if PurePosixPath(g["member"]).suffix.upper() in layer["gerber_suffixes"]]
                    if len(matches) == 1:
                        g = matches[0]
                        gerber = f"{g['regions_started']} / {g['regions_ended']}"
                        if g["regions_started"] != g["regions_ended"]:
                            gerber += "（起止数不一致）"
                fields = [name, design, layer["region_count"], shapes, STATUS_TEXT[layer["status"]],
                          gerber, "待实测"]
                lines.append("| " + " | ".join(map(cell, fields)) + " |")
            if board["record_issues"]:
                lines.extend(["", "记录版本有冲突，详见 JSON 的 record_issues。"])
            lines.append("")
        for archive in archives:
            lines.extend([f"Gerber 来源：{cell(archive.get('member', result['path']))}", ""])
            for layer in archive["copper_layers"]:
                lines.append(f"- {cell(layer['member'])}：{layer['regions_started']} / {layer['regions_ended']}")
            lines.append("")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs="+", help="一个或多个 .epcb2 或 ZIP")
    parser.add_argument("--format", choices=("json", "markdown"), default="json", help="默认 JSON，或生成逐层结果表")
    args = parser.parse_args()
    results = []
    failed = False
    for path in args.paths:
        try:
            results.append(inspect_path(path))
        except (OSError, ValueError, BadZipFile) as error:
            results.append({"path": str(path), "error": str(error)})
            failed = True
    print(markdown(results) if args.format == "markdown" else json.dumps(results, ensure_ascii=False, indent=2))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
