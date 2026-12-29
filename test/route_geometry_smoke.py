"""Targeted regression smoke, synthetic geometry only (all lengths mm)."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"review"))
from shapely.geometry import Point, box, Polygon
from route_geometry import screen, solid_polygon

l=[("thick","N",1,(-1,0),(0,0),1),("thin","N",1,(0,0),(2,0),0.2)]
cu=box(-1.1,-.6,2.1,.6)
def one(fills=(),pads=(),lines=l):
    rows=screen(lines,fills,pads,[])
    return next(x for x in rows if x["kind"]=="width_transition")
assert one()["context"]=="unexplained_neck_review"
assert one([(cu,"fill","N",1)])["context"]=="whole_span_explicit_fill"
for n,ly in [("OTHER",1),("N",2)]:
    assert one([(cu,"wrong",n,ly)])["context"]=="unexplained_neck_review"
# Even entire centreline coverage, but only 0.1 mm wide, does not justify a 1 mm transition.
assert one([(box(-1,-.05,2.1,.05),"short","N",1)])["context"]=="partial_fill_review"
hole=Polygon(cu.exterior.coords,[list(box(.3,.15,.6,.35).exterior.coords)])
assert not one([(hole,"holed","N",1)])["complete_explicit_band"]
assert not one([(box(-1,-1,.7,1),"A","N",1),(box(.72,-1,3,1),"B","N",1)])["complete_explicit_band"]
pads=[(Point(0,0).buffer(.3),"J1/1","N",1)]
assert one([],pads)["context"]=="pad_entry_review"
assert one([(cu,"F","N",1)],[],l+[("leg","N",1,(0,0),(0,1),.3)])["context"]=="branch_review"
more=l+[("right","N",1,(2,0),(2.,1.),.2),("tee","N",1,(1,0),(1,-1),.2),
        ("reverse","N",1,(2,0),(0,0),.2),("zero","N",1,(5,5),(5,5),.2)]
rows=screen(more,[],pads,[("V","Q",(0.,0.),.2,None)])
assert {"acute_or_right_turn","midspan_junction","duplicate_line","zero_length","via_drill_pad_projection"} <= {x["kind"] for x in rows}
assert not next(x for x in rows if x["kind"]=="via_drill_pad_projection")["span_verified"]
assert solid_polygon({"fillStyle":"SOLID","path":[[0,0,"L",10,0,10,10,0,0]]}) is not None
for pp in [[[0,0,"ARC",90,10,10,0,0]],[[0,0,"L",10,0,10,10,1,1]],[[0,0,10,0,10,10,0,0],[1,1,2,1,2,2,1,1]]]:
    assert solid_polygon({"fillStyle":"SOLID","path":pp}) is None
print("synthetic geometry smoke OK: geometry/support, layer/net/holes, topology, pad/via, exclusions")