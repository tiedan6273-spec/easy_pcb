"""Targeted first-board checks. Pass the original Taishan PCB to include its native receipts."""
from copy import deepcopy
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"hardware/placement"), str(ROOT/"review")]
from place import NoPlacement, Search
from trial_loops import solve
from reference_board import Board, native_constraints, rail_plan, report
from track_contacts import read_tracks


def placement():
    data = json.loads((ROOT/"hardware/placement/example-two-sided.json").read_text("utf-8"))
    weights = next(iter(data["profiles"].values()))
    plan = Search(data).solve(weights, 26, 1)
    assert plan["poses"]["Ctop"] == plan["poses"]["Cback"] and plan["sides"]["Cback"] == "bottom"
    metrics = plan["metrics"]["去回路径"]["points"]
    assert metrics[0][1] == 5.1 and metrics[1][1] == 4.9
    (missing, length), paths = solve(data,plan["poses"],.2,.15,.1,plan["sides"])
    assert missing == 0 and length > 2*data["board_thickness_mm"]
    assert {leg.get("via") for leg in paths["去回路径"] if not leg["internal"]} == {"V_IN","V_GND"}
    damaged = deepcopy(data)
    damaged["transitions"].pop()
    try:
        Search(damaged).solve(weights,26,1)
    except NoPlacement:
        pass
    else:
        raise AssertionError("缺失回流过孔仍得到可行的双面摆位")
    (miss,_),_ = solve(damaged,plan["poses"],.2,.15,.1,plan["sides"])
    assert miss == 1


def divider():
    nets = {"L1/2":"OUT", "C1/1":"OUT", "CPU/1":"OUT", "C1/2":"GND", "U1/FB":"FB", "U1/EN":"EN",
            "R1/1":"OUT", "R1/2":"FB", "R2/1":"FB", "R2/2":"GND"}
    class PinMap:
        def pin(self, name):
            return {"pin":name,"net":nets[name]}
    spec = {"net":"OUT","ground_net":"GND","feedback":{"kind":"divider","upper":["R1/1","R1/2"],"lower":["R2/1","R2/2"]},
            "pins":{"regulator_output":"L1/2","sense":"U1/FB","load_probe":"C1/1","load_ball":"CPU/1","probe_ground":"C1/2",
                    "enable":"U1/EN","trigger_probe":"U1/EN"}}
    result = rail_plan(PinMap(),spec)
    assert [x["net"] for x in result["divider_pads"]["lower"]] == ["FB","GND"]
    spec["feedback"]["lower"].reverse()
    try:
        rail_plan(PinMap(),spec)
    except ValueError:
        return
    raise AssertionError("分压反馈接反仍报告已核实")


def native(path):
    board=Board(path)
    cfg=json.loads((ROOT/"review/examples/taishan-4m.json").read_text("utf-8"))
    out=report(board,cfg)
    assert len(out["stackup"]) == 12
    for ch in out["chains"]:
        assert all(s["path"] and s["endpoints"][0]["net"]==s["endpoints"][1]["net"] for s in ch["segments"])
    assert [c["segments"][1]["net"] for c in out["chains"][:2]] == ["$39N1071", "$39N1069"]
    sig=out["byte_groups"][0]["signals"]
    assert len(sig)==13 and all(s["simple_path"] for s in sig.values())
    for role,physical in [("DQ0",1),("DQS0P",10),("WCK0P",12)]:
        lengths=sig[role]["length_by_layer_mm"]
        assert board.layers[max(lengths,key=lengths.get)]["physical"]==physical
    assert all(s["total_delay_ps"] is None for s in sig.values())
    assert math.isclose(sum(sig["WCK0P"]["length_by_layer_mm"].values()),22.646,abs_tol=.001)
    rules=native_constraints(board)
    assert len(rules["pairs"])==116 and rules["nets"]["HDMI_TX0_HPDIN_M0"]["class"]=="SIG"
    assert sig["WCK0P"]["rule"]["width_rule"]=="80"
    assert list(out["shared_enables"])==["BIG/NPU_EN"] and len(out["rails"])==3
    assert out["rails"][0]["pins"]["load_ball"]["pin"]=="U139/M16"
    losses=out["copper_sections"][0]["cases"]
    assert math.isclose(losses[0]["loss_mw"],3.57,abs_tol=.01) and losses[1]["loss_mw"]==4*losses[0]["loss_mw"]
    def centre(ref):
        part=board.components[board.refs[ref][0]]
        return part["x"],part["y"]
    for a,b,d in [("U7","U9",5.715),("C216","C217",0),("C218","C219",.254)]:
        assert math.isclose(math.dist(centre(a),centre(b))*.0254,d,abs_tol=.001)
    issues=[]
    _,_,lines=read_tracks(path,None,board.uuid,issues)
    assert lines and any(v["id"]=="3ccfb0f23f70dee7" for v in issues)
    try:
        read_tracks(path,"LCD0_BL_PWM7_M3",board.uuid)
    except ValueError as exc:
        assert "3ccfb0f23f70dee7" in str(exc)
    else:
        raise AssertionError("严格模式漏报无效铜线")
    print("PASS 原板链路、字节组、三路测点、铜段、分层规则和局部异常")


if __name__ == "__main__":
    placement()
    divider()
    print("PASS 双面投影、镜像、正负跨面铜路与分压反馈")
    if len(sys.argv)>1:
        native(Path(sys.argv[1]))
