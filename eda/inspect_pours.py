"""回读嘉立创 .epcb2 的铺铜定义、填充与可选的 Gerber 区域计数。"""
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


def inspect_board(data):
    definitions = {}
    fills = defaultdict(list)
    layers = {}
    active_layer = None
    in_board = False
    found_board = False
    for line in data.decode("utf-8-sig").splitlines():
        header, separator, body = line.partition("||")
        if not separator:
            continue
        meta = json.loads(header)
        kind = meta.get("type")
        if kind == "DOCHEAD":
            in_board = json.loads(body.removesuffix("|")).get("docType") == "PCB"
            found_board |= in_board
        if not in_board or kind not in {"POUR", "POURED", "LAYER", "ACTIVE_LAYER"}:
            continue
        item = json.loads(body.removesuffix("|"))
        key = record_key(meta.get("id"), kind)
        if kind == "POUR":
            definitions[key] = item
        elif kind == "POURED":
            owner = item.get("targetId") or key
            shapes = item.get("pourFill", [item])
            fills[owner].extend(shape for shape in shapes if shape.get("path"))
        elif kind == "LAYER" and item.get("use"):
            layers[key] = {"name": item.get("layerName"), "type": item.get("layerType"),
                           "show_in_file": item.get("show")}
        elif kind == "ACTIVE_LAYER":
            active_layer = item.get("layerId")
    if not found_board:
        raise ValueError("未找到 .epcb2 的 PCB 文档区")

    regions = []
    for key, item in definitions.items():
        layer_id = item.get("layerId")
        shapes = fills.get(key, [])
        regions.append({"id": key, "name": item.get("name"), "net": item.get("netName"),
                        "layer_id": layer_id, "layer": layers.get(layer_id),
                        "style": item.get("pourType"), "cached_shapes": len(shapes),
                        "solid_shapes": sum(bool(shape.get("fill")) for shape in shapes)})
    missing = [row["id"] for row in regions if not row["cached_shapes"]]
    status = "cached_fill_present"
    if not regions:
        status = "no_pour_definitions"
    elif missing:
        status = "missing_cached_fill"
    return {"sha256": sha256(data).hexdigest(), "status": status, "active_layer_id": active_layer,
            "active_layers": layers, "regions": regions, "regions_without_cache": missing,
            "cache_without_definition": sorted(set(fills) - set(definitions), key=str)}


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs="+", help="一个或多个 .epcb2 或 ZIP")
    args = parser.parse_args()
    results = []
    failed = False
    for path in args.paths:
        try:
            results.append(inspect_path(path))
        except (OSError, ValueError, BadZipFile) as error:
            results.append({"path": str(path), "error": str(error)})
            failed = True
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
