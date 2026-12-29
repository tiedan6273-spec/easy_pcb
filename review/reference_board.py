"""按端点从原生 .epcb2 回读串联链路、DDR 字节组、各路电源测点和铜段。"""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path

from native_board import Board, MM_PER_MIL
from signal_path import chain, route
from interface_routes import interface_report


def delay(path, timing):
    if not path.get("simple_path") or not timing.get("source"):
        return None
    speeds = timing.get("velocity_mm_per_ps", {})
    package = timing.get("pin_delay_ps", {})
    via = timing.get("via_delay_ps", {})
    try:
        terms = []
        for layer, length in path["length_by_layer_mm"].items():
            speed = speeds[str(layer)]
            if not math.isfinite(speed) or speed <= 0:
                raise ValueError("传播速度须为正有限值")
            terms.append(length/speed)
        terms.extend(package[pin["pin"]] for pin in path["endpoints"])
        terms.extend(via[s["id"]] for s in path["path"] if s["type"] == "VIA")
    except KeyError:
        return None
    if not all(math.isfinite(t) and t >= 0 for t in terms):
        raise ValueError("传播时延须为非负有限值")
    return sum(terms)


def byte_group(board, spec):
    paths = {}
    for role, net in spec["signals"].items():
        pins = []
        for ref in spec["devices"]:
            found = [p for p in board.net_pins[net] if p.rsplit("/", 1)[0] == ref]
            if len(found) != 1:
                raise ValueError(f"{net} 在 {ref} 的球位缺失或不唯一 {found}")
            pins.append(found[0])
        path = route(board, *pins)
        timing = spec.get("timing", {})
        path["total_delay_ps"] = delay(path, timing)
        path["reference_evidence"] = spec.get("reference_evidence", {}).get(net)
        paths[role] = path
    comparisons = []
    for check in spec.get("checks", []):
        values = [paths[role]["total_delay_ps"] for role in check["roles"]]
        delta = max(values) - min(values) if all(v is not None for v in values) else None
        limit = check.get("max_skew_ps")
        passed = None
        if delta is not None and limit is not None and check.get("source"):
            if not math.isfinite(limit) or limit < 0:
                raise ValueError("允许偏差须为非负有限值")
            passed = delta <= limit
        comparisons.append(dict(check, skew_ps=delta, passed=passed))
    return {"name": spec["name"], "signals": paths, "checks": comparisons, "timing_source": spec.get("timing", {}).get("source")}


def rail_plan(board, spec):
    roles = {role: board.pin(pin) for role, pin in spec["pins"].items()}
    for role in ("regulator_output", "load_ball", "load_probe"):
        if roles[role]["net"] != spec["net"]:
            raise ValueError(f"{role} 与输出网不符 {spec['net']}")
    if roles["probe_ground"]["net"] != spec["ground_net"] or roles["enable"]["net"] != roles["trigger_probe"]["net"]:
        raise ValueError(f"{spec['net']} 触发或地焊盘网名不符")
    feedback = spec.get("feedback", {})
    topology = feedback.get("kind", "direct" if roles["sense"]["net"] == spec["net"] else "unspecified")
    legs = {}
    if topology == "direct" and roles["sense"]["net"] != spec["net"]:
        raise ValueError("直接取样的引脚与输出网不符")
    if topology == "divider":
        for key, expected in (("upper", [spec["net"], roles["sense"]["net"]]),
                              ("lower", [roles["sense"]["net"], spec["ground_net"]])):
            a,b = feedback[key]
            if a == b or a.rsplit("/",1)[0] != b.rsplit("/",1)[0]:
                raise ValueError(f"分压器 {key} 端点须属于同一器件")
            legs[key] = [board.pin(a), board.pin(b)]
            if [p["net"] for p in legs[key]] != expected:
                raise ValueError(f"分压器 {key} 与输出、反馈或地端网名不符")
    elif topology not in ("direct", "unspecified"):
        raise ValueError(f"未知反馈拓扑 {topology}")
    return {**spec, "pins": roles, "feedback_topology": topology, "divider_pads": legs,
            "enable_net": roles["enable"]["net"],
            "probe_status": "候选焊盘，需查实探针可达性与回流", "sense_copper_status": "待沿铜核对接入点",
            "measured": None}


def copper_section(board, spec):
    obj = [(k,v) for k, i, v in board.objects[spec["net"]] if i == spec["id"]]
    if len(obj) != 1 or obj[0][0] != "LINE":
        raise ValueError(f"找不到指定网络的唯一铜线 {spec['id']}")
    v = obj[0][1]
    layer = board.layers[v["layerId"]]
    t = layer["copper_um"]
    length = math.hypot(v["endX"]-v["startX"], v["endY"]-v["startY"]) * MM_PER_MIL
    w = v["width"] * MM_PER_MIL
    if not t or min(length, w) <= 0 or layer["type"] not in {"TOP","BOTTOM","SIGNAL","POWER","PLANE"}:
        raise ValueError("铜段尺寸或铜厚无效")
    rho = 1.724e-8  # ohm m at 20 degrees Celsius
    resistance = rho * length / (w * t * 1e-6)
    k = 0.048 if layer["type"] in ("TOP", "BOTTOM") else 0.024
    cases = []
    for case in spec["cases"]:
        rms, peak, rise = (case[i] for i in ("rms_a","peak_a","allow_rise_c"))
        if not all(math.isfinite(x) for x in (rms, peak, rise)) or not 0 <= rms <= peak or rise <= 0:
            raise ValueError("电流或允许温升无效")
        thermal_width = (rms/(k * rise**0.44))**(1/0.725) * 0.0254 / (t/25.4)
        budget = case.get("drop_budget_mv")
        if budget is not None and not (math.isfinite(budget) and budget > 0):
            raise ValueError("铜段的压降预算须为正有限值")
        drop_width = w * peak*resistance*1000 / budget if budget else None
        cases.append(dict(case, loss_mw=rms*rms*resistance*1000, peak_drop_mv=peak*resistance*1000,
                          ipc2221_width_mm=thermal_width, drop_width_mm=drop_width))
    return {"id": spec["id"], "net": spec["net"], "layer": layer, "length_mm": length, "width_mm": w,
            "resistance_mohm_at_20c": resistance*1000, "cases": cases, "measured_temperature_c": None}


def native_constraints(board):
    nets, pairs, members = {}, [], defaultdict(dict)
    blocked = {}
    for net, v in board.nets.items():
        r = board.rule(net)
        if r["rule_status"] in ("blocked", "unknown_net"):
            blocked[net] = r["unverified_observed_layer_ids"]
        if r["pair"]:
            pol = r["polarity"].lower()
            if pol in members[r["pair"]]:
                raise ValueError(f"差分成员极性重复 {r['pair']}")
            members[r["pair"]][pol] = net
        entry = {"native_rule": r}
        entry["min_width_by_layer"] = {str(board.order.index(layer)): row["stroMin"] for layer,row in r["width_by_layer_mm"].items()
                                       if layer in board.order and "stroMin" in row}
        if r["pair"]:
            entry["class"] = "DIFF_NATIVE"
        elif "HPD" in net.upper():
            entry["class"] = "SIG"
        nets[net] = entry
    for name, pair in members.items():
        if set(pair) != {"p", "n"}:
            raise ValueError(f"差分对缺少另一端 {name}")
        limits = [nets[net]["native_rule"]["pair_skew_max_mm"] for net in pair.values()]
        known = limits[0] if limits[0] == limits[1] else None
        pairs.append({"name": name, **pair, "max_skew_mm": known})
    selected = {(typ, name) for entry in nets.values() for selector in entry["native_rule"]["selectors"].values()
                for typ, name in selector.items()}
    rules = {f"{kind}/{name}": board.rules[kind, name]["ruleContext"] for kind, name in selected if (kind, name) in board.rules}
    return {"nets": nets, "pairs": pairs, "native_rules": rules, "native_layer_ids": board.order, "board_sha256": board.sha,
            "native_rules_ready": not blocked and any(r["min_width_by_layer"] for r in nets.values()),
            "unverified_observed_rule_layers": blocked,
            "scope": "校准后的已布层线宽；非完整 DRC"}


def report(board, config):
    if config.get("board_sha256", board.sha) != board.sha:
        raise ValueError("输入与样例锁定的板图 SHA-256 不符")
    rails = [rail_plan(board, s) for s in config.get("rails", [])]
    enables = defaultdict(list)
    for rail in rails:
        enables[rail["enable_net"]].append(rail["net"])
    result = {"board_sha256": board.sha, "board_uuid": board.uuid, "stackup": list(board.layers[i] for i in board.order),
            "chains": [chain(board, s) for s in config.get("chains", [])],
            "byte_groups": [byte_group(board, s) for s in config.get("byte_groups", [])],
            "rails": rails, "shared_enables": dict(enables),
            "copper_sections": [copper_section(board, s) for s in config.get("copper_sections", [])]}
    if "interfaces" in config or "proximity" in config:
        result.update(interface_report(board, config))
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("board", type=Path)
    cli.add_argument("config", type=Path)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--rules-out", type=Path, help="另存供 route_lint.py --constraints 读取的工程规则")
    cli.add_argument("--unit-evidence", type=Path, help="同版原生编辑器规则单位只读校准 JSON")
    args = cli.parse_args()
    cfg = json.loads(args.config.read_text(encoding="utf-8-sig"))
    evidence = json.loads(args.unit_evidence.read_text(encoding="utf-8-sig")) if args.unit_evidence else None
    board = Board(args.board, cfg.get("board_uuid"), evidence)
    outputs = [(args.out, report(board, cfg))]
    if args.rules_out:
        constraints = native_constraints(board)
        if not constraints["native_rules_ready"]:
            cli.error("规则单位或所用层规则尚未校准。请先运行 native_board.py 审计，不输出可用于布线判定的空规则")
        outputs.append((args.rules_out, constraints))
    paths = [p.resolve() for p, _ in outputs]
    if len(set(paths)) != len(paths) or any(p.exists() for p in paths):
        cli.error("请为各项指定不同的新 JSON 文件")
    for path, data in outputs:
        with path.open("x", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
