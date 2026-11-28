"""Compare two EasyEDA Pro exports, preserving empty nets and exact pin IDs."""

import argparse
import json
import sys
from pathlib import Path


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"JSON 有重复键 {key!r}")
        result[key] = value
    return result


def mapping(value, where):
    if not isinstance(value, dict):
        raise ValueError(f"{where} 应为 JSON 对象")
    return value


def checked_id(value, where):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} 缺少有效标识")
    return value


def read_export(path):
    with path.open(encoding="utf-8-sig") as stream:
        doc = mapping(json.load(stream, object_pairs_hook=unique_keys), "网表")
    if "ok" in doc:
        if doc["ok"] is not True:
            raise ValueError("客户端报告导出失败")
        doc = mapping(doc.get("value"), "客户端响应 value")

    parts = {}
    if "components" in doc:
        for key, component in mapping(doc["components"], "components").items():
            component = mapping(component, key)
            props = mapping(component.get("props"), f"{key}.props")
            ref = checked_id(props.get("Designator"), f"{key}.Designator")
            if ref in parts:
                raise ValueError(f"位号 {ref!r} 重复，请核对多单元器件或位号")
            pins = mapping(component.get("pinInfoMap"), f"{ref}.pinInfoMap")
            parts[ref] = {pin: mapping(item, f"{ref}.{pin}").get("net")
                          for pin, item in pins.items()}
    else:
        parts = mapping(doc.get("pins"), "pins")

    total_pins = 0
    for ref, pins in parts.items():
        checked_id(ref, "位号")
        for pin, net in mapping(pins, ref).items():
            checked_id(pin, f"{ref} 引脚编号")
            if not isinstance(net, str):
                raise ValueError(f"{ref}.{pin} 缺少字符串 net，无法判断是否悬空")
            total_pins += 1
    if not total_pins:
        raise ValueError("导出没有可核对的引脚")
    return parts, total_pins


def differences(schematic, board):
    for ref in sorted(schematic.keys() | board.keys()):
        if ref not in board:
            yield f"{ref} 仅见于原理图"
            continue
        if ref not in schematic:
            yield f"{ref} 仅见于 PCB"
            continue
        left, right = schematic[ref], board[ref]
        for pin in sorted(left.keys() | right.keys()):
            if pin not in left:
                yield f"{ref}.{pin} 仅见于 PCB，网络 {right[pin]!r}"
            elif pin not in right:
                yield f"{ref}.{pin} 仅见于原理图，网络 {left[pin]!r}"
            elif left[pin] != right[pin]:
                yield f"{ref}.{pin} 原理图 {left[pin]!r}，PCB {right[pin]!r}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("schematic", type=Path, help="原理图 JSON")
    parser.add_argument("board", type=Path, help="PCB JSON")
    args = parser.parse_args()
    try:
        schematic, sch_pins = read_export(args.schematic)
        board, pcb_pins = read_export(args.board)
    except (OSError, ValueError) as exc:
        print(f"无法核对：{exc}", file=sys.stderr)
        return 2
    print(f"原理图 {len(schematic)} 件 / {sch_pins} 脚，PCB {len(board)} 件 / {pcb_pins} 脚")
    count = 0
    for line in differences(schematic, board):
        print(line)
        count += 1
    print(f"差异 {count} 项")
    return int(count != 0)


if __name__ == "__main__":
    sys.exit(main())
