"""用实布铜边、电镀过孔和有效铜段组成电阻网，计算端口压降及支路损耗。"""
import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np
from scipy.sparse import coo_matrix, diags
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import spsolve


def positive(value):
    v = float(value)
    if not math.isfinite(v) or v <= 0:
        raise ValueError(f"需要正的有限数，实际为 {value}")
    return v


def edge_resistance(edge):
    kind = edge["kind"]
    if kind == "equivalent":
        return positive(edge["r_ohm_20c"])
    rho = positive(edge.get("rho_ohm_m", 1.724e-8))
    length = positive(edge["length_mm"]) * 1e-3
    if kind == "trace":
        area = positive(edge["width_mm"]) * 1e-3 * positive(edge["copper_um"]) * 1e-6
    elif kind == "via":
        plating = positive(edge["plating_um"]) * 1e-6
        hole = positive(edge["finished_hole_mm"]) * 1e-3
        area = math.pi * plating * (hole + plating)
    else:
        raise ValueError(f"未知铜路类型 {kind}")
    return rho * length / area


def solve_path(case):
    edges = case["edges"]
    if not edges:
        raise ValueError("路径至少需一段铜线")
    terminals = [str(label) for edge in edges for label in edge["ends"]]
    nodes = {label: i for i, label in enumerate(dict.fromkeys(terminals))}
    r_20 = np.array([edge_resistance(edge) for edge in edges])
    pairs = np.array([[nodes[str(label)] for label in edge["ends"]] for edge in edges])
    a, b = pairs.T
    if np.any(a == b):
        raise ValueError("铜段与自身相连，请先核对拓扑")
    source, sink = nodes[str(case["source"])], nodes[str(case["sink"])]
    if source == sink:
        raise ValueError("请区分源与负载焊盘，重合焊盘用局部面铜模型复核")
    graph = coo_matrix((np.r_[1/r_20, 1/r_20], (np.r_[a, b], np.r_[b, a])),
                       shape=(len(nodes), len(nodes))).tocsr()
    _, labels = connected_components(graph, directed=False)
    if labels[source] != labels[sink]:
        raise ValueError(f"{case['name']} 源与负载开路")
    active = labels == labels[source]
    laplacian = diags(np.asarray(graph.sum(axis=1)).ravel()) - graph
    unknown = active.copy()
    unknown[sink] = False
    injection = np.zeros(len(nodes))
    injection[source] = 1
    voltage = np.zeros(len(nodes))
    voltage[unknown] = spsolve(laplacian[unknown][:, unknown], injection[unknown])
    resistance = float(voltage[source])
    fractions = (voltage[a] - voltage[b]) / r_20
    receipt = float(np.sum(r_20*fractions**2))
    if not math.isclose(receipt, resistance, rel_tol=1e-6, abs_tol=1e-11):
        raise ValueError("支路损耗与端口功率不符，请检查病态的电阻值")
    alpha = positive(case.get("alpha_per_k", .00393))
    scan = []
    for item in case["operating_points"]:
        t = float(item["copper_c"])
        current = float(item["current_a"])
        if not math.isfinite(current):
            raise ValueError("电流必须是有限数")
        effective_r = resistance * positive(1 + alpha*(t-20))
        scan.append({"copper_c": t, "current_a": current, "r_ohm": effective_r,
                     "drop_v": current*effective_r, "loss_w": current**2*effective_r})
    return {"name": case["name"], "r_ohm_20c": resistance,
            "edges": [{"ends": edge["ends"], "kind": edge["kind"], "r_ohm_20c": float(r),
                       "current_fraction": float(part)} for edge, r, part in zip(edges, r_20, fractions)],
            "operating_points": scan}


def stereo(case, routes):
    load = positive(case["load_ohm"])
    levels = {}
    for channel, paths in case["channel_routes"].items():
        copper = sum(routes[name] for name in paths)
        extra = float(case["series_ohm_per_channel"][channel])
        if not math.isfinite(extra) or extra < 0:
            raise ValueError("每声道额外串阻应为非负有限数")
        levels[channel] = positive(case["source_vrms"]) * load / (load + extra + copper)
    return {"load_vrms": levels, "left_minus_right_db": 20*math.log10(levels["L"]/levels["R"])}


def energy(case):
    wh = positive(case["nominal_wh"])
    usable = positive(case["usable_fraction"])
    efficiency = positive(case["efficiency"])
    if max(usable, efficiency) > 1:
        raise ValueError("可用电量比例和效率最大为 1")
    usable_wh = wh * usable * efficiency
    return {"usable_load_wh": usable_wh, "runtime_h": usable_wh / positive(case["average_load_w"]),
            "allowable_average_w": usable_wh / positive(case["target_h"])}


def sense(case):
    i = float(case["current_a"])
    r = positive(case["shunt_ohm"])
    extra = float(case["series_pickup_ohm"])
    if not math.isfinite(i) or not math.isfinite(extra) or extra < 0:
        raise ValueError("采样输入超出范围")
    return {"ideal_v": i*r, "extra_v": i*extra, "pickup_error_percent": 100*extra/r}


def calculate(cfg):
    paths = [solve_path(case) for case in cfg.get("paths", [])]
    routes = {row["name"]: row["r_ohm_20c"] for row in paths}
    if len(routes) != len(paths):
        raise ValueError("路径名称重复")
    result = {"paths": paths}
    if "stereo" in cfg:
        result["stereo"] = stereo(cfg["stereo"], routes)
    result["energy"] = [energy(case) for case in cfg.get("energy", [])]
    result["kelvin"] = [sense(case) for case in cfg.get("kelvin", [])]
    if not any(result.values()):
        raise ValueError("输入没有可计算的工况")
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("input", type=Path, help="见 examples/copper.json")
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--board", type=Path, help="校验作为几何来源的板文件")
    args = cli.parse_args()
    cfg = json.loads(args.input.read_text(encoding="utf-8-sig"))
    digest = hashlib.sha256(args.board.read_bytes()).hexdigest() if args.board else None
    if "board_sha256" in cfg and digest != cfg["board_sha256"]:
        cli.error("已绑定板图的配置需提供校验码匹配的 --board")
    if args.board and cfg.get("parameter_source_sha256") and digest != cfg["parameter_source_sha256"]:
        cli.error("示例归档参数与指定板图不符")
    result = calculate(cfg)
    result["parameter_source_sha256"] = cfg.get("parameter_source_sha256")
    result["board_sha256"] = digest
    result["input_sha256"] = hashlib.sha256(args.input.read_bytes()).hexdigest()
    with args.out.open("x", encoding="utf8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False, allow_nan=False)
