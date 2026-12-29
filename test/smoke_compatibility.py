"""Small offline behavior checks; all non-example part claims below are synthetic."""
import copy
import sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hardware" / "cost"))
import compatibility as gate

def fixture():
    def doc(mfr, part):
        return dict(manufacturer=mfr, mpn=part, title="Fictional test datasheet", version="Fixture v1",
                    url="https://fixture.test/doc.pdf", official_host="fixture.test", verified=True,
                    verified_on="2026-12-29", source_type="manufacturer_datasheet")
    rows = [("land","footprint","eq","layout","1608-IEC; pads 0.8x0.9 gap 0.8"),
            ("pins","pinout","pins","pad",{"1":"END-A","2":"END-B"}),
            ("working_voltage_v","operating","min","V",3.6),("tolerance_pct","performance","max","%",1),
            ("resistance_ohm","performance","exact_num","ohm",1000),
            ("derated_power_w","operating","min","W",0.05),("tcr_abs_ppm_k","performance","max","ppm/K",100),
            ("ta","temperature","covers","degC",[-10,60]),("topology","application","eq","circuit","series LED resistor"),
            ("load_life_drift_pct","reliability","max","%",1),("grade","qualification","eq","grade","commercial")]
    r = dict(original_mpn="DEMO-R1", manufacturer="Fixture A", datasheet=doc("Fixture A","DEMO-R1"),
             schematic_ref="synthetic design v1; LED page 1, R1, pin nets A/B", design_conditions="3.0-3.6 V; -10..60 C; ordinary status LED",
             category="resistor",risk="low",use_tags=["ordinary"], checks=[])
    c = dict(mpn="DEMO-R2",manufacturer="Fixture B",datasheet=doc("Fixture B","DEMO-R2"),checks={})
    for i,(k,a,op,u,t) in enumerate(rows):
        r["checks"].append(dict(key=k,area=a,op=op,unit=u,target=t,locator=f"p. {i+1} Table 1",condition="synthetic declared design condition"))
        c["checks"][k]=dict(unit=u,value=copy.deepcopy(t),locator=f"p. {i+1} Table 2",conditions="synthetic reviewed full range",condition_match=True,basis="guaranteed")
    return r,c

def official_doc():
    return dict(mpn="SGM2036-0.75YN5G/TR",manufacturer="SG Micro Corp", title="SGM2036-0.75",
                url="https://www.sg-micro.com/rect/assets/2e97aaf3-79e5-4fe9-b9c0-251e2bfb9e9c/SGM2036-0.75.pdf",
                official_host="sg-micro.com", version="Rev A.3, November 2021", verified=True,
                verified_on="2026-12-29",source_type="manufacturer_datasheet")
def run():
    r,c=fixture()
    assert gate.assess_candidate(r,c)["status"]=="BLOCKED", "fictional sources must never pass normal production gate"
    d=official_doc(); assert gate._doc(d,d["mpn"],d["manufacturer"])
    for patch_fields in ({"verified":False},{"url":"https://fake.invalid/d.pdf"},{"source_type":"distributor"},
                         {"mpn":"SGM2036"},{"version":""}, {"url":"https://lcsc.com/a.pdf","official_host":"lcsc.com"}):
        assert not gate._doc(dict(d,**patch_fields),d["mpn"],d["manufacturer"])
    checks=0
    def verdict(expected, edit=None):
        nonlocal checks
        a,b=fixture()
        if edit: edit(a,b)
        v=gate.assess_candidate(a,b)
        assert (v["status"],v["classification"])==expected,(expected,v)
        assert v["automatic_replacement"] is False
        checks+=1
    with patch.object(gate,"_doc",return_value=True): # synthetic operating data; provenance tested separately above
        passed=("PASS","DIRECT_CANDIDATE"); gap=("BLOCKED","INSUFFICIENT_EVIDENCE")
        verdict(passed)
        verdict(gap,lambda a,b:a.update(checks=[row for row in a["checks"] if row["key"]!="resistance_ohm"]))
        verdict(("FAIL","INCOMPATIBLE"),lambda a,b:b["checks"]["resistance_ohm"].update(value=220))
        verdict(gap,lambda a,b:a.update(category="capacitor"))
        verdict(("BLOCKED","ECO_REQUIRED"),lambda a,b:b["checks"]["pins"]["value"].update({"2":"NC"}))
        verdict(("FAIL","INCOMPATIBLE"),lambda a,b:b["checks"]["ta"].update(value=[0,50]))
        verdict(gap,lambda a,b:b["checks"]["working_voltage_v"].update(basis="absolute_maximum"))
        verdict(gap,lambda a,b:b["checks"]["tolerance_pct"].update(basis="typical"))
        verdict(gap,lambda a,b:b["checks"]["working_voltage_v"].update(value="NaN"))
        verdict(gap,lambda a,b:b["checks"]["working_voltage_v"].update(unit="mV"))
        verdict(gap,lambda a,b:b["checks"]["load_life_drift_pct"].update(locator="unknown"))
        verdict(gap,lambda a,b:b["checks"]["working_voltage_v"].update(condition_match=False))
        verdict(gap,lambda a,b:a.update(schematic_ref=""))
        verdict(gap,lambda a,b:a["checks"].pop())
        verdict(("BLOCKED","REVIEW_REQUIRED"),lambda a,b:a.update(category="power"))
        verdict(("BLOCKED","REVIEW_REQUIRED"),lambda a,b:a.update(use_tags=["safety"]))
    print(f"OK: {checks} synthetic technical cases + real manufacturer provenance metadata controls; no live price or PCB handling")
if __name__=="__main__": run()
