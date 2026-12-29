"""Positive/negative local rule-change safeguards (no EDA or native file writes)."""
from pathlib import Path
from copy import deepcopy
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"review"))
from rule_change_gate import diff

def audit():
    def n():
        return {"net_class":"SIG","width_rule":"local","width_by_layer_mm":{"1":{"stroMin":0.15,"stroMax":0.5}},
                "rule_status":"verified_observed_widths","covers_all_enabled_layers":True,
                "layer_rule_evidence":{"1":{"status":"verified_width"}}}
    return {"board_uuid":"board","board_sha256":"a","enabled_layer_ids":[1],"scope_all_nets":True,
            "scope_nets":["ORDINARY","POWER"],"rule_fingerprint_sha256":"r",
            "raw_rule_records":[["RULE","R",{"ruleState":"DEFAULT","ruleContext":{"track":{"isOpen":True}}}]],
            "rule_coverage":{"nets":{"ORDINARY":n(),"POWER":n()}}}
a=audit()
b=deepcopy(a);b["board_sha256"]="b";b["rule_coverage"]["nets"]["ORDINARY"]["width_by_layer_mm"]["1"]["stroMin"]=.13
r=diff(a,b,["ORDINARY"],["POWER"])
assert r["mapping_changed_count"]==1 and r["relaxations"] and not r["blockers"]
assert not r["write_authorized"] and not r["release_authorized"]
b["rule_coverage"]["nets"]["POWER"]["width_by_layer_mm"]["1"]["stroMin"]=.08
r=diff(a,b,["ORDINARY"],["POWER"])
assert r["outside_scope_nets"]==["POWER"] and r["protected_nets_changed"]==["POWER"] and r["blockers"]
c=deepcopy(a);c["raw_rule_records"][0][2]["ruleContext"]["track"]["isOpen"]=False
assert diff(a,c)["disabled_or_removed"]
c=deepcopy(a);c["rule_coverage"]["nets"]["ORDINARY"]["covers_all_enabled_layers"]=False
assert diff(a,c)["unverified_nets"]==["ORDINARY"]
c=deepcopy(a);c["scope_all_nets"]=False
assert diff(a,c)["blockers"]
print("rule-change smoke: scope, proven-width deltas, disabled rule and unknown-layer safeguards PASS; no native DRC claimed")
