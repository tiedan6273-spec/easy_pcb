"""Synthetic rule and pad smoke. No customer data or EDA/editor writes."""
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "review"))
from native_board import Board
from reference_board import native_constraints


class InMemory:
    def __init__(self, raw): self.raw = raw
    def read_bytes(self): return self.raw


def data():
    rows=[]
    def append(kind,key,v): rows.append((kind,key,v))
    for n,z in [(1,1),(2,3)]:
        append("LAYER",str(n),{"layerId":n,"use":True,"layerType":"TOP" if n==1 else "BOTTOM","layerName":str(n)})
        append("LAYER_PHYS",json.dumps(["LAYER_PHYS",n]),{"zIndex":z,"thickness":1.38})
    append("NET",json.dumps(["NET","N"]),{"netType":"Signal"})
    for n,vals in [("Default",[5,10,100]),("Wide",[10,20,100])]:
        append("RULE",json.dumps(["RULE","TRACK",n]),{"ruleState":"DEFAULT" if n=="Default" else "NORMAL",
               "ruleContext":{"unit":"mm","track":{"isOpen":False,"content":[{"layerId":i,**dict(zip(("stroMin","stroDef","stroMax"),vals))} for i in (1,2)]}}})
    for typ,name,order,value in [("NET_CLASS","Signal",5,"Default"),("NET","N",4,"Wide")]:
        append("RULE_SELECTOR",json.dumps(["RULE_SELECTOR",[typ,name]]),{"ruleOrder":order,"ruleKeyValue":{"TRACK":value}})
    append("COMPONENT","c",{"layerId":2,"x":100,"y":200,"angle":90})
    for k,v in [("Designator","J1"),("Footprint","f")]:
        append("ATTR",k,{"parentId":"c","key":k,"value":v})
    for n in ("1","2","3"):
        append("PAD_NET",json.dumps(["PAD_NET","c",n]),{"padNet":"N"})
    append("LINE","line",{"layerId":1,"netName":"N","width":10,"startX":1,"startY":1,"endX":10,"endY":1})
    def pad(number, x,y, **kw):
        return ("PAD",number,{"num":number,"centerX":x,"centerY":y,"layerId":1,
                              "defaultPad":{"padType":"RECT","width":12,"height":10},**kw})
    fp=[("CANVAS","CANVAS",{"originX":0,"originY":0}),pad("1",10,20),
        pad("2",3,4),pad("2",5,6),pad("3",0,0,layerId=12,plated=True,hole={"holeType":"SLOT","width":3,"height":2})]
    return {"PCB":{"board":rows},"FOOTPRINT":{"f":fp},"DEVICE":{}}, "a"*64


def smoke():
    parsed=data()
    b=Board(None, parsed=parsed)
    r=b.rule("N")
    assert r["width_rule"]=="Wide" and r["layer_rule_evidence"][1]["raw_widths"]["stroMin"]==10
    assert r["width_by_layer_mm"]=={} and r["rule_status"]=="blocked"
    assert b.pin("J1/1")["contact_model_supported"] and b.pin("J1/1")["xy_mil"]==[120.,210.]
    assert b.pin("J1/1")["layer_id"]==2
    assert b.pin("J1/2")["pin_status"]=="multiple_physical_pads_for_pin"
    assert len(b.pin("J1/2")["physical_pad_centres_mil"])==2 and "xy_mil" not in b.pin("J1/2")
    assert b.pin("J1/3")["pin_status"]=="unsupported_through_hole_or_special_shape" and "xy_mil" not in b.pin("J1/3")
    a=b.audit()
    assert a["pad_coverage"]["supported"]==1 and a["pad_coverage"]["unknown_count"]==2
    assert not a["ready_for_rule_pad_scope"] and not native_constraints(b)["native_rules_ready"]
    # Explicit synthetic editor-readback fixture, NOT evidence of a real project.
    evidence={"board_sha256":b.sha,"board_uuid":b.uuid,"source":"synthetic independent editor observation fixture",
              "editor_version":"fixture", "probes":[{"rule_type":"TRACK","rule_name":"Wide","layer_id":1,
              "editor_widths_mm":{"stroMin":.254,"stroDef":.508,"stroMax":2.54}}]}
    c=Board(None, parsed=parsed,rule_unit_evidence=evidence)
    assert c.rule("N")["rule_status"]=="verified_observed_widths"
    assert math.isclose(c.rule("N")["width_by_layer_mm"][1]["stroMin"],.254)
    assert not c.rule("N")["covers_all_enabled_layers"] and not c.audit()["ready_for_rule_pad_scope"]
    assert native_constraints(c)["native_rules_ready"]
    positive=data()
    positive[0]["PCB"]["board"]=[row for row in positive[0]["PCB"]["board"] if row[0]!="PAD_NET" or json.loads(row[1])[2]=="1"]
    passed=Board(None,parsed=positive,rule_unit_evidence=evidence).audit()
    assert passed["ready_for_rule_pad_scope"] and not passed["pad_coverage"]["full_physical_shape_validated"]
    evidence["probes"][0]["editor_widths_mm"]={"stroMin":2.54,"stroDef":5.08,"stroMax":25.4}
    d=Board(None,parsed=parsed,rule_unit_evidence=evidence)
    assert math.isclose(d.rule("N")["width_by_layer_mm"][1]["stroMin"],2.54)
    evidence["probes"][0]["editor_widths_mm"]["stroMax"]=1
    try: Board(None,parsed=parsed,rule_unit_evidence=evidence)
    except ValueError: pass
    else: raise AssertionError("wrong unit probe accepted")
    b.selector_records[("NET","N")]["ruleOrder"]=5
    assert not b.rule("N")["width_rule"] and "equal_priority_conflict" in str(b.rule("N")["layer_rule_evidence"])
    b.selector_records[("NET","N")]["ruleOrder"]=4
    b.rules["TRACK","Wide"]["ruleState"]="DISABLED"
    assert b.rule("N")["rule_status"]=="blocked" and "disabled" in str(b.rule("N")["layer_rule_evidence"])
    b.rules["TRACK","Wide"]["ruleState"]="NORMAL"
    b.selectors[("REGION","X")]={"TRACK":"Wide"}
    assert "unresolved_selector" in str(b.rule("N")["layer_rule_evidence"])
    print("PASS: unit unspecified/refused; 1mil and 10mil positive fixtures; wrong-probe negative; priority and conflict; disabled and unsupported selector; backside, duplicate pads and slot contact coverage.")


if __name__ == "__main__":
    smoke()
