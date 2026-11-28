"""用原生格式的小直流网络核对分支、实际长度、孔壁导通、拒绝未建模弧线。"""
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile

SIM = Path(__file__).resolve().parents[1]/"simulation"


def row(kind, key, props, ticket=1):
    header = {"type":kind, "id":key, "ticket":ticket}
    return json.dumps(header) + "||" + json.dumps(props) + "|"


def run(*args, success=True):
    p = subprocess.run([sys.executable, "-B", *map(str,args)], capture_output=True)
    if (p.returncode == 0) != success:
        raise RuntimeError(p.stderr.decode(errors="replace"))
    return p


def main():
    with tempfile.TemporaryDirectory(prefix="dc-board-") as td:
        folder=Path(td)
        board=folder/"coupon.epcb2"
        pk=["J1.1","J2.2"]
        rows=[row("DOCHEAD","",{"docType":"PCB","uuid":"coupon"})]
        for layer, name in ((1,"TOP"),(2,"BOTTOM")):
            rows.append(row("LAYER",str(layer),{"layerType":name,"layerId":layer,"use":True}))
        for idx, ref in enumerate(pk):
            part,pin=ref.split(".")
            cid=f"component-{idx}"
            rows.append(row("ATTR","a"+str(idx),{"parentId":cid,"key":"Designator","value":part}))
            rows.append(row("PAD_NET",json.dumps(["PAD_NET",cid,pin,"pad"]),{"padNet":"VPLUS"}))
        for key,layer,x1,y1,x2,y2 in [("t",1,0,0,400,0),("b",2,400,0,700,0),("stub",1,200,0,200,100)]:
            rows.append(row("LINE",key,{"layerId":layer,"netName":"VPLUS","startX":x1,"startY":y1,
                                        "endX":x2,"endY":y2,"width":20}))
        rows.append(row("VIA","v",{"netName":"VPLUS","centerX":400,"centerY":0,"holeDiameter":12,
                                   "viaDiameter":24,"viaType":"NORMAL","unusedInnerLayers":[]}))
        rows.append(row("LINE","old",{"layerId":1,"netName":"VPLUS","startX":0,"startY":0,"endX":400,
                                      "endY":0,"width":20}))
        rows.append('{"type":"LINE","id":"old","ticket":2}|||')
        board.write_text("\n".join(rows),encoding="utf8")
        cfg={"layer_z_mm":{"1":0,"2":1.6},"copper_um":{"1":35,"2":35},"via_plating_um":25,
             "nets":[{"net":"VPLUS","source":pk[0],"sink":pk[1],
                      "pad_review":"合成焊盘各在单一走线端点接入",
                      "pads":{pk[0]:{"layer":1,"xy_mm":[0,0]},pk[1]:{"layer":2,"xy_mm":[17.78,0]}},
                      "operating_points":[{"current_a":2,"copper_c":20}]}]}
        config=folder/"config.json"
        config.write_text(json.dumps(cfg),encoding="utf8")
        edges=folder/"edges.json"
        run(SIM/"native_dc.py",board,"--config",config,"--out",edges)
        result=folder/"dc.json"
        run(SIM/"copper.py",edges,"--board",board,"--out",result)
        report=json.loads(result.read_bytes())["paths"][0]
        trace_r=1.724e-8*(17.78e-3)/(.508e-3*35e-6)
        via_r=1.724e-8*.0016/(math.pi*25e-6*(.3048e-3+25e-6))
        assert math.isclose(report["r_ohm_20c"],trace_r+via_r,rel_tol=1e-8)
        assert len(report["edges"])==5
        assert min(abs(edge["current_fraction"]) for edge in report["edges"])<1e-8
        board.write_text("\n".join(rows+[row("ARC","arc",{"layerId":1,"netName":"VPLUS"})]),encoding="utf8")
        refused=folder/"refused.json"
        run(SIM/"native_dc.py",board,"--config",config,"--out",refused,success=False)
        assert not refused.exists()
        print("PASS: 17.78 mm path, two layers, normal via, T branch, tombstone and unsupported arc.",
              f"{1000*report['r_ohm_20c']:.6f} mOhm; at 2 A {2000*report['r_ohm_20c']:.6f} mV")


if __name__=="__main__":
    main()
