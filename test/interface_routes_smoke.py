"""Focused copper-geometry checks; pass a Taishan .epcb2 to exercise its real interfaces."""
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "review"))
from interface_routes import compare
from native_board import Board, MM_PER_MIL
from reference_board import report
from signal_path import route


def signal(net, layer, a, b, width):
    step = {"id": net, "type": "LINE", "layer_id": layer, "width_mm": width,
            "from_mil": [v/MM_PER_MIL for v in a], "to_mil": [v/MM_PER_MIL for v in b]}
    return {"complete": True, "segments": [{"net": net, "path": [step]}]}


def neighbours():
    a = signal("A", 1, (0, 0), (8, 0), .2)
    b = signal("B", 1, (10, .5), (2, .5), .1)
    c = signal("C", 2, (3, -1), (3, 1), .12)
    result = compare(a, b, .4)
    assert math.isclose(result["nearest_same_layer"]["edge_gap_mm"], .35)
    assert math.isclose(result["longest_parallel_primitive"]["overlap_mm"], 6)
    assert compare(a, b, .3)["longest_parallel_primitive"] is None
    crossed = compare(a, c, .4)
    assert crossed["nearest_same_layer"] is None and len(crossed["projected_crossings"]) == 1
    assert math.dist(crossed["projected_crossings"][0]["xy_mm"], (3, 0)) < 1e-8


class Coupon:
    net_pins = {"N": {"A/1", "B/1"}}

    def __init__(self, spans, plated=False):
        self.objects = {"N": [("LINE", str(i), {"layerId": layer, "startX": x1, "startY": 0,
                              "endX": x2, "endY": 0, "width": 4}) for i, (layer, x1, x2) in enumerate(spans)]}
        self.pins = {n: {"pin": n, "net": "N", "xy_mil": [x, 0], "layer_id": layer, "inscribed_radius_mil": .1}
                     for n, x, layer in [("A/1", spans[0][1], spans[0][0]), ("B/1", spans[-1][2], spans[-1][0])]}
        if plated:
            self.pins["A/1"] = {"pin": "A/1", "net": "N", "xy_mil": [0,0], "inscribed_radius_mil": 4,
                                "plated_hole_radius_mil": 2, "contact_layer_ids": [1, 16, 2]}

    def pin(self, name):
        return self.pins[name]

    def rule(self, _):
        return {}

    def neighbours(self, _):
        return []


def contacts():
    def path(spans, plated=False):
        return route(Coupon(spans, plated), "A/1", "B/1")
    closed = path([(1, 0, 10), (1, 12, 30)])
    assert not closed["simple_path"] and any(s.get("contact_basis") == "round_copper_overlap" for s in closed["path"])
    assert not path([(1, 0, 10), (1, 15, 30)])["path"]
    assert not path([(1, 0, 10), (2, 12, 30)])["path"]
    assert not path([(16, 0, 1)], plated=True)["path"]
    assert path([(16, 0, 15)], plated=True)["path"][0]["layer_id"] == 16


def native(path):
    board = Board(path)
    cfg = json.loads((ROOT / "review/examples/taishan-interfaces.json").read_text("utf-8"))
    out = report(board, cfg)
    groups = out["interfaces"]
    signals = [s for g in groups.values() for s in g["signals"].values()]
    segments = [t for s in signals for t in s["segments"]]
    assert (len(groups), len(signals), len(segments)) == (16, 63, 83) and all(s["complete"] for s in signals)
    for group, name, main, length in [("MIPI CSI0", "D0+", 10, 69.125), ("摄像头 I²C7", "SCL", 3, 48.364)]:
        sig = groups[group]["signals"][name]
        layer = max(sig["layers"], key=lambda row: row["observed_mm"])
        assert sig["via_count"] == 2 and layer["physical"] == main
        assert math.isclose(layer["observed_mm"], length, abs_tol=.001)
    assert board.pin("USB2/18")["plated_hole_radius_mil"] > 0
    assert board.pin("FPC7/3")["layer_id"] == 1
    assert board.pin("X7/3")["net"] == "CAN0_RX_M0" and board.pin("X7/4")["net"] == "CAN0_TX_M0"
    pair = next(v for v in out["proximity"] if v["a"] == ["PMIC SPI","CLK"])
    side = pair["longest_parallel_primitive"]
    assert board.layers[side["layer"]]["physical"] == 8
    assert math.isclose(side["edge_gap_mm"], .379926, abs_tol=1e-5)
    assert math.isclose(side["overlap_mm"], 8.675065, abs_tol=1e-5)
    assert pair["nearest_same_layer"]["edge_gap_mm"] < side["edge_gap_mm"]
    assert groups["CAN0 控制侧"]["signals"]["TX"]["review_length_nets"]
    print("通过 16 个接口分组、63 条选定路径、83 段铜路与跨接口并行尺寸")


if __name__ == "__main__":
    neighbours()
    contacts()
    print("通过净距、投影、圆端搭接与金属化孔环的正反例")
    if len(sys.argv) > 1:
        native(Path(sys.argv[1]))
