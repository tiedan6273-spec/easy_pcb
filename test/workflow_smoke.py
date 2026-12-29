"""Task dispatch/cache smoke: synthetic fingerprints and public read-only board coupon."""
import json,sys,subprocess,tempfile
from copy import deepcopy
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"intake"))
from workflow import snapshot,plan,fingerprint,stage_key
sys.path.insert(0,str(ROOT/"hardware/upstream/scripts"))
from route_lint import Ctx, merge_cons

rows=[
 ("LAYER","t",{"layerId":1,"layerType":"TOP","layerName":"Top","use":True}),
 ("LAYER","b",{"layerId":2,"layerType":"BOTTOM","layerName":"Bottom","use":True}),
 ("LAYER","s",{"layerId":3,"layerType":"TOP_SILK","layerName":"Silk","use":True}),
 ("LAYER_PHYS",'["LAYER_PHYS",1]',{"zIndex":1}),
 ("LAYER_PHYS",'["LAYER_PHYS",2]',{"zIndex":2}),
 ("STRING","a",{"layerId":3,"text":"R1"}),
 ("NET",'["NET","N"]',{}),
 ("LINE","l",{"netName":"N","width":4}),
 ("RULE","r",{"ruleState":"DEFAULT"}),
]
docs={"FOOTPRINT":{},"DEVICE":{}}
idn={"source":str(ROOT/"test/synthetic.epcb2"),"pcb_member":None,"board_sha256":"a",
     "pcb_uuid":"board","project":{"name":"p","sha256":"project","pcb_uuids":["board"]}}
base=snapshot(rows,docs,idn)
other=deepcopy(rows);other[5][2]["text"]="R2"
silk=snapshot(other,docs,idn)
assert base["fingerprints"]["screening_geometry"]==silk["fingerprints"]["screening_geometry"]
assert base["fingerprints"]["variant_geometry"]!=silk["fingerprints"]["variant_geometry"]
parts=[ROOT/"intake/workflow.py",ROOT/"simulation/native_dc.py"]
assert stage_key(base,"local_inventory",{},parts)==stage_key(silk,"local_inventory",{},parts)
other=deepcopy(rows);other[7][2]["width"]=5
wire=snapshot(other,docs,idn)
assert base["fingerprints"]["screening_geometry"]!=wire["fingerprints"]["screening_geometry"]
other=deepcopy(rows);other[8][2]["ruleState"]="DISABLED"
rule=snapshot(other,docs,idn)
assert base["fingerprints"]["variant_geometry"]==rule["fingerprints"]["variant_geometry"]
assert base["fingerprints"]["rule_records"]!=rule["fingerprints"]["rule_records"]
assert stage_key(base,"local_inventory",{},parts)!=stage_key(rule,"local_inventory",{},parts)
assert plan(base,"review",["rules"],expected_layers=6)["next"]=="identity_only"
assert plan(base,"review",["rules"],expected_layers=2)["next"]=="local_review"
assert "local_geometry" not in plan(base,"review",["rules"])["checks"]
assert "bom_cost_supply_and_datasheet" in plan(base,"review",["cost"])["checks"]
assert "local_geometry" not in plan(base,"review",["cost"])["checks"]
assert plan(base,"candidate",["layout"])["next"]=="identity_only"
other=deepcopy(rows);other[5][2]["text"]="WIP - DO NOT FABRICATE"
wip=snapshot(other,docs,idn)
assert plan(wip,"release",["layout"],2,"p","board")["next"]=="identity_only"
assert "native_drc" in plan(base,"release",["layout"],2,"p","board")["checks"]
try:
    Ctx({"native_rules_ready":False})
except ValueError: pass
else: raise AssertionError("uncalibrated native routing constraints accepted")
Ctx({})  # legacy, no native-rule claim
try:
    merge_cons({"native_rules_ready":False})
except ValueError: pass
else: raise AssertionError("route_fix path accepted uncalibrated constraints")
assert fingerprint({1:"top",15:"inner",2:"bottom"}) == fingerprint({"1":"top","15":"inner","2":"bottom"})
try:
    fingerprint({1:"a","1":"b"})
except ValueError: pass
else: raise AssertionError("ambiguous JSON key accepted")

print("synthetic: silk cache key, copper/rule invalidation, identity/WIP, topic scope and native constraint guard PASS")

# No customer board or saved results are needed. Use the public two-layer coupon,
# plus explicit synthetic physical order and net identity for the native parser.
with tempfile.TemporaryDirectory() as workspace:
    temp = Path(workspace)
    board = temp / "coupon.epcb2"
    raw = (ROOT / "simulation/examples/trace-via-coupon.epcb2").read_bytes().rstrip() + b"\n"
    # The minimal DC fixture lacks human-readable layer names used in the full board parser.
    raw = raw.replace(b'"layerType":"TOP"', b'"layerType":"TOP","layerName":"Top"')
    raw = raw.replace(b'"layerType":"BOTTOM"', b'"layerType":"BOTTOM","layerName":"Bottom"')
    for kind, key, props in [
        ("LAYER_PHYS", '["LAYER_PHYS",1]', {"zIndex": 1}),
        ("LAYER_PHYS", '["LAYER_PHYS",2]', {"zIndex": 2}),
        ("NET", '["NET","VPLUS"]', {}),
    ]:
        raw += (json.dumps({"type": kind, "id": key, "ticket": 1})+"||"+json.dumps(props)+"|\n").encode()
    board.write_bytes(raw)
    def run(*args, code=0):
        cp = subprocess.run([sys.executable, "-B", "-X", "utf8", str(ROOT/"intake/workflow.py"),
                             str(board), *args], capture_output=True, encoding="utf-8")
        assert cp.returncode == code, (cp.returncode, cp.stderr, cp.stdout[:600])
        return json.loads(cp.stdout)
    go = ("--topic", "routing", "--net", "VPLUS", "--expect-layers", "2", "--workspace", str(temp/"cache-out"))
    first, repeat, forced = run(*go), run(*go), run(*go, "--force")
    assert first["execution"] == {"executed":3, "reused":0}
    assert repeat["execution"] == {"executed":0, "reused":3}
    assert forced["execution"] == first["execution"]
    assert first["checks"]["local_geometry"]["status"] == "PASS" and not first["release_authorized"]
    assert first["checks"]["effective_rules"]["status"] == "BLOCKED"
    assert run("--topic", "routing", "--expect-layers", "6", code=2)["next"] == "identity_only"
    assert board.read_bytes() == raw
print("Public coupon: routing dispatch, evidence limits, read-only cache reuse and forced rerun PASS")
