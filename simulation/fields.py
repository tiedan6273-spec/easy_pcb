"""二维准静态电场和二维直流铜片求解。几何单位为 mm。"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import numpy as np
from scipy.constants import c, epsilon_0
from scipy.ndimage import label
from scipy.sparse import coo_matrix, diags
from scipy.sparse.linalg import spsolve


def axis_mesh(edges, fine_limit, final_edge, step):
    # Force mesh faces to coincide with material and conductor boundaries.
    coords = [0.]
    for end in sorted(set([*edges, fine_limit])):
        if end <= coords[-1] + 1e-12:
            continue
        count = max(1, math.ceil((end - coords[-1]) / step))
        coords.extend(np.linspace(coords[-1], end, count + 1)[1:])
    increment = step
    while coords[-1] < final_edge:
        increment *= 1.12
        coords.append(min(final_edge, coords[-1] + increment))
    return np.asarray(coords)


def capacitance(width, gap, height, thickness, dk, mask_thickness, mask_dk, step, extent):
    # Single trace uses magnetic symmetry at x=0. Odd mode uses zero potential
    # between the two conductors. All other artificial boundaries are distant.
    pair = gap is not None
    left = gap / 2 if pair else 0.
    right = left + (width if pair else width / 2)
    top = height + thickness
    x = axis_mesh([max(left - mask_thickness, 0.), left, right, right + mask_thickness],
                  right + 1.4 * height, right + extent * height, step)
    y = axis_mesh([height, height + mask_thickness, top, top + mask_thickness],
                  top + 1.4 * height, top + extent * height, step)
    xx, yy = np.meshgrid(x, y)
    inside = (xx >= left - 1e-10) & (xx <= right + 1e-10) & (yy >= height - 1e-10) & (yy <= top + 1e-10)
    ground = (yy == 0) | (yy == y[-1]) | (xx == x[-1])
    if pair:
        ground[:, 0] = True
    free = ~(inside | ground)
    ids = np.arange(xx.size).reshape(xx.shape)
    dx, dy = np.diff(x), np.diff(y)
    cx, cy = np.meshgrid((x[1:] + x[:-1]) / 2, (y[1:] + y[:-1]) / 2)
    coating = (cy >= height) & ((cy < height + mask_thickness) |
              ((cx >= left - mask_thickness) & (cx <= right + mask_thickness) & (cy < top + mask_thickness)))
    dielectric = np.where(cy < height, dk, np.where(coating, mask_dk, 1.))
    results = []
    for material in (dielectric, np.ones_like(dielectric)):
        # Edge flux uses the two adjacent half cells. The common mm units
        # cancel in face-area / edge-length, giving a capacitance per metre.
        gx = np.zeros((len(y), len(x) - 1))
        gy = np.zeros((len(y) - 1, len(x)))
        weights_x = material * dy[:, None] / (2 * dx[None, :])
        weights_y = material * dx[None, :] / (2 * dy[:, None])
        gx[1:, :] += weights_x
        gx[:-1, :] += weights_x
        gy[:, 1:] += weights_y
        gy[:, :-1] += weights_y
        a = np.r_[ids[:, :-1].ravel(), ids[:-1, :].ravel()]
        b = np.r_[ids[:, 1:].ravel(), ids[1:, :].ravel()]
        g = np.r_[gx.ravel(), gy.ravel()]
        matrix = coo_matrix((np.r_[g, g, -g, -g], (np.r_[a, b, a, b], np.r_[a, b, b, a])),
                            shape=(xx.size, xx.size)).tocsr()
        f = free.ravel()
        voltage = inside.ravel().astype(float)
        voltage[f] = spsolve(matrix[f][:, f], -(matrix @ voltage)[f])
        charge = (matrix @ voltage)[inside.ravel()].sum() * epsilon_0
        results.append(float(charge if pair else 2 * charge))
    capacitance_d, capacitance_air = results
    impedance = (2 if pair else 1) / (c * math.sqrt(capacitance_d * capacitance_air))
    return float(impedance), capacitance_d / capacitance_air



def positive(number, label):
    value = float(number)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(label + " 必须是正的有限数")
    return value


def solve_section(case):
    w, h, t, dk, mask_dk = [positive(case[k], k) for k in
                            ("width_mm", "height_mm", "copper_mm", "dk", "mask_dk")]
    mask = float(case["mask_mm"])
    if not math.isfinite(mask) or mask < 0:
        raise ValueError("阻焊厚度应为非负有限数")
    gap = None if case.get("gap_mm") is None else positive(case["gap_mm"], "gap_mm")
    runs = []
    for grid, extent in case["meshes"]:
        grid = positive(grid, "grid_mm")
        extent = positive(extent, "boundary_heights")
        if extent <= 1.4:
            raise ValueError("外边界必须位于细网格区以外")
        impedance, eff = capacitance(w, gap, h, t, dk, mask, mask_dk, grid, extent)
        runs.append({"grid_mm": grid, "extent_heights": extent,
                     "impedance_ohm": impedance, "effective_dk": eff})
    if len(runs) < 2 or runs[-1]["grid_mm"] >= runs[0]["grid_mm"]:
        raise ValueError("请给出粗到细的两档截面网格")
    return {"mode": "differential" if gap is not None else "single_ended", "solves": runs,
            "mesh_boundary_difference_ohm": abs(runs[-1]["impedance_ohm"] - runs[0]["impedance_ohm"])}


def solve_sheet(case):
    from shapely import from_wkt, intersects_xy

    copper, source, sink = [from_wkt(case[k]) for k in ("copper_wkt", "source_wkt", "sink_wkt")]
    if any(g.is_empty or not g.is_valid or g.area <= 0 for g in (copper, source, sink)):
        raise ValueError("铜区和两个电极须为有效的多边形")
    if source.intersects(sink):
        raise ValueError("源、负载电极相交")
    x0, y0, x1, y1 = copper.bounds
    thickness = positive(case["thickness_um"], "thickness_um") * 1e-6
    rho = positive(case.get("resistivity_ohm_m", 1.724e-8), "resistivity_ohm_m")
    runs = []
    for requested_step in case["grids_mm"]:
        step = positive(requested_step, "grid_mm")
        x = np.arange(x0 + step/2, x1, step)[None, :]
        y = np.arange(y0 + step/2, y1, step)[:, None]
        metal = intersects_xy(copper, x, y)
        pos = metal & intersects_xy(source, x, y)
        neg = metal & intersects_xy(sink, x, y)
        labels, _ = label(metal)
        both = (set(labels[pos]) & set(labels[neg])) - {0}
        if not both:
            raise ValueError(f"{step:g} mm 网格上的电极缺失或开路")
        metal &= np.isin(labels, list(both))
        nodes = np.full(metal.shape, -1, dtype=int)
        nodes[metal] = np.arange(metal.sum())
        left = np.concatenate([nodes[:, :-1].ravel(), nodes[:-1, :].ravel()])
        right = np.concatenate([nodes[:, 1:].ravel(), nodes[1:, :].ravel()])
        valid = (left >= 0) & (right >= 0)
        a, b = left[valid], right[valid]
        adjacency = coo_matrix((np.ones(2 * len(a)), (np.r_[a, b], np.r_[b, a])),
                               shape=(metal.sum(), metal.sum())).tocsr()
        laplacian = diags(np.asarray(adjacency.sum(axis=1)).ravel()) - adjacency
        drive = nodes[metal & pos]
        ground = nodes[metal & neg]
        voltage = np.zeros(int(metal.sum()))
        voltage[drive] = 1
        free = np.ones(len(voltage), dtype=bool)
        free[np.r_[drive, ground]] = False
        if np.any(free):
            voltage[free] = spsolve(laplacian[free][:, free], -(laplacian @ voltage)[free])
        flux = float((laplacian @ voltage)[drive].sum())
        resistance = rho / (thickness * positive(flux, "flux"))
        runs.append({"grid_mm": step, "metal_cells": int(metal.sum()), "resistance_mohm": 1000*resistance})
    if len(runs) < 2 or runs[-1]["grid_mm"] >= runs[0]["grid_mm"]:
        raise ValueError("请给出粗到细的两档铜片网格")
    return {"solves": runs, "mesh_difference_mohm": abs(runs[-1]["resistance_mohm"] - runs[0]["resistance_mohm"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="含 sections / sheets 数组的 JSON")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--board", type=Path, help="核对输入记录的板图 SHA-256")
    args = parser.parse_args()
    cfg = json.loads(args.input.read_text(encoding="utf-8-sig"))
    digest = hashlib.sha256(args.board.read_bytes()).hexdigest() if args.board else None
    if "board_sha256" in cfg and cfg["board_sha256"] != digest:
        parser.error("已绑定板图的配置需提供校验码匹配的 --board")
    result = {"input_sha256": hashlib.sha256(args.input.read_bytes()).hexdigest(), "board_sha256": digest}
    for key, solver in [("sections", solve_section), ("sheets", solve_sheet)]:
        result[key] = [{"name": item["name"], **solver(item)} for item in cfg.get(key, [])]
    if not result["sections"] and not result["sheets"]:
        parser.error("输入至少需要一项截面或面铜")
    with args.out.open("x", encoding="utf8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False, allow_nan=False)


if __name__ == "__main__":
    main()
