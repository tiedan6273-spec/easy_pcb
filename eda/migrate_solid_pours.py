"""在新的 .epcb2 文件中将旧式 SOLID 铺铜属性转换为嘉立创 4.1.60 的对象格式。"""
import argparse
import json
import math
from pathlib import Path

from inspect_pours import board_records, current_candidates, record_key


def migrate(data, keep_cache=False):
    records = board_records(data)
    targets = {}
    for (kind, key), versions in records.items():
        if kind != "POUR":
            continue
        candidates = current_candidates(versions)
        if len(candidates) != 1:
            raise ValueError(f"铺铜 {key} 的有效版本有冲突")
        item = candidates[0] or {}
        style = item.get("pourType")
        if not isinstance(style, list) or not style or style[0] != "SOLID":
            continue
        if (len(style) != 2 or type(style[1]) not in (int, float)
                or not math.isfinite(style[1]) or style[1] < 0):
            raise ValueError(f"铺铜 {key} 的 SOLID 参数无法无损转换")
        targets[key] = item
    if not targets:
        raise ValueError("没有需要转换的旧式 SOLID 铺铜")

    discard = set()
    if not keep_cache:
        for (kind, key), versions in records.items():
            if kind != "POURED":
                continue
            owners = {item.get("targetId") or key for _, item in versions if item}
            if owners.intersection(targets):
                if not owners.issubset(targets):
                    raise ValueError(f"填充记录 {key} 的归属有冲突")
                discard.add(key)

    output = []
    in_board = False
    for line in data.splitlines(keepends=True):
        record = line.rstrip(b"\r\n")
        header, separator, body = record.partition(b"||")
        if separator:
            meta = json.loads(header)
            kind = meta.get("type")
            payload = body.removesuffix(b"|")
            if kind == "DOCHEAD":
                in_board = json.loads(payload).get("docType") == "PCB"
            if in_board and kind in {"POUR", "POURED"}:
                key = record_key(meta.get("id"), kind)
                if kind == "POURED" and key in discard:
                    continue
                if kind == "POUR" and key in targets and payload:
                    item = json.loads(payload)
                    if item == targets[key]:
                        item["pourType"] = {"pourType": "SOLID", "fineness": item["pourType"][1]}
                        encoded = json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode()
                        line = header + separator + encoded + body[len(payload):] + line[len(record):]
        output.append(line)
    return b"".join(output), {"converted": sorted(targets, key=str), "removed_cache_ids": sorted(discard, key=str)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path, help="新的板文件，不能与已有文件同名")
    parser.add_argument("--keep-cache", action="store_true", help="显示对照实验可保留缓存")
    args = parser.parse_args()
    if any(path.suffix.lower() != ".epcb2" for path in (args.source, args.output)):
        parser.error("输入和输出都应为 .epcb2")
    try:
        data, report = migrate(args.source.read_bytes(), args.keep_cache)
        with args.output.open("xb") as handle:
            try:
                handle.write(data)
                handle.flush()
            except OSError:
                handle.close()
                args.output.unlink(missing_ok=True)
                raise
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
