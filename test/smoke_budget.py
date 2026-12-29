"""Synthetic budget, quantity/fee boundary, evidence, candidate and BOM import smoke."""
from datetime import datetime,timezone,timedelta
from pathlib import Path
from copy import deepcopy
from unittest.mock import patch
import tempfile,sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"hardware"/"cost"))
from budget import one_batch,bom_fingerprint,select_tier,Decimal
from normalize_bom import normalize
import compare_candidates as ranking

NOW=datetime(2026,12,29,3,30,tzinfo=timezone.utc)
AGE=timedelta(hours=24)
DATE=NOW.isoformat()

def src(part=None):
    r={"kind":"synthetic","ref":"synthetic test fixture only","as_of_utc":DATE,"observed_at_utc":DATE}
    if part:
        r.update({k:part[k] for k in ("channel","sku","market","service","warehouse")})
    return r

def part(sku,mpn,manufacturer="Fixture A"):
    return {"channel":"JLC_PCBA","sku":sku,"mpn":mpn,"manufacturer":manufacturer,
            "market":"CN","service":"economic","warehouse":"public_smt"}

BASIC=part("C-DEMO-A","DEMO-R-A")
EXT=part("C-DEMO-B","DEMO-R-B","Fixture B")

def row(line,refs,pkey,fitted=True):
    return {"line_id":line,"refs":refs,"qty_per_board":len(refs),"fitted":fitted,"assembly":"factory_smt",
            "joints_per_part":2,"part":deepcopy(pkey)}

def bom(pkey=BASIC):
    return {"schema":"pcb-cost/v1","currency":"CNY","board":{"board_id":"fictional","variant":"A","revision":"v1"},
            "budget":{"scope":"pcba_factory","tax_basis":"excluded","per_board":"1","batch_limits":{"500":"150"}},
            "lines":[row("group",[f"R{i}" for i in range(1,11)],pkey),row("not_fitted",["R11"],pkey,False)]}

def quote(pkey,extended=False):
    return {"part":deepcopy(pkey),"currency":"CNY","source":src(pkey),
            "purchase":{"moq":100,"order_multiple":100,"loss_fixed":0,"loss_percent":"2"},
            "tier_method":"all_units","tiers":[{"min_quantity":100,"unit_price":".02" if extended else ".08"},
                                              {"min_quantity":5000,"unit_price":".02" if extended else ".06"}],
            "inventory":{**{k:pkey[k] for k in ("channel","sku","market","service","warehouse")},
                         "smt_available":True,"available_qty":100000,"source":src(pkey)},
            "assembly_class":{"value":"extended" if extended else "basic","source":src(pkey)}}

KINDS=("pcb_fabrication","assembly_setup","stencil","assembly_operation","feeder","other_factory")
def fees(b,n):
    return {"board_qty":n,"bom_fingerprint":bom_fingerprint(b),"mode":"itemized","currency":"CNY",
            "market":"CN","service":"economic","tax_treatment":"excluded","source":src(),
            "fees":[{"id":c,"category":c,"basis":"per_unique_extended" if c=="feeder" else "per_batch",
                     "rate":"20" if c=="feeder" else "0"} for c in KINDS]}
def quotes(b):
    return {"schema":"pcb-cost/v1","currency":"CNY","budget_tax_basis":"excluded","part_tax_basis":"excluded",
            "parts":[quote(BASIC),quote(EXT,True)],"fee_scenarios":[fees(b,n) for n in [5,500]]}
def calc(b,q,n):
    return one_batch(b,q,n,NOW,AGE,AGE,True)

def result(pkey,n):
    b=bom(pkey);return calc(b,quotes(b),n)
a,b=result(BASIC,5),result(EXT,5)
assert a["total_batch"]=="8.00" and b["total_batch"]=="22.00"
assert a["bom_rows"][0]["purchase_quantity"]==100 and len(a["dnp_rows"])==1
assert result(BASIC,500)["total_batch"]=="306.00" and result(EXT,500)["total_batch"]=="122.00"
assert result(BASIC,500)["budget"]["batch"]["state"]=="OVER_BUDGET"
assert result(EXT,500)["budget"]["batch"]["state"]=="WITHIN_BUDGET"
print("5板8/22元，500板306/122元；MOQ/余量、价阶、扩展料一次费用与预算反转（合成）")

# Same SKU across rows must be grouped once, unique fee not per refdes.
x=bom();x["lines"]=[row("left",["R"+str(i) for i in range(1,7)],EXT),
                    row("right",["R"+str(i) for i in range(7,11)],EXT)]
z=calc(x,quotes(x),5);assert z["total_batch"]=="22.00" and len(z["bom_rows"])==1
# Same MPN different SKU: two procurement groups and two independent stock entries.
x["lines"][1]["part"]=deepcopy(EXT);x["lines"][1]["part"]["sku"]="C-DEMO-B2"
q=quotes(x);q["parts"].append(quote(x["lines"][1]["part"],True))
z=calc(x,q,5);assert len(z["bom_rows"])==2 and z["total_batch"]=="44.00"

b=bom();q=quotes(b);q["parts"][0]["inventory"]["available_qty"]=0
r=calc(b,q,5);assert r["total_batch"]=="8.00" and r["stock_pending"][0]["state"]=="INSUFFICIENT" and r["supply_state"]=="BLOCKED_PENDING"
q["parts"][0]["inventory"]["available_qty"]=None
assert calc(b,q,5)["stock_pending"][0]["state"]=="UNKNOWN"
q=quotes(b);q["parts"][0]["inventory"]["channel"]="LCSC_RETAIL"
assert calc(b,q,5)["stock_pending"][0]["state"]=="UNKNOWN"
q=quotes(b);q["parts"][0]["source"]["as_of_utc"]=(NOW-timedelta(hours=48)).isoformat()
r=calc(b,q,5);assert r["total_batch"] is None and r["bom_rows"][0]["historical_estimate"]=="8.00"
q=quotes(b);q["parts"][0]["source"]["as_of_utc"]=None
assert calc(b,q,5)["missing_price"][0]["reason"]=="OBSERVATION_ONLY"
q=quotes(b);q["parts"][0]["source"]["sku"]="OTHER"
assert calc(b,q,5)["cost_complete"] is False
q=quotes(b);q["parts"][0]["tier_method"]="unknown"
assert calc(b,q,5)["cost_complete"] is False
assert select_tier(5,{"tier_method":"marginal","tiers":[{"min_quantity":1,"unit_price":"2"},{"min_quantity":4,"unit_price":"1"}]})[2]==Decimal(8)
assert select_tier(5,{"tier_method":"quote_only","quote_quantity":5,"quote_total":"9"})[2]==Decimal(9)
try:select_tier(6,{"tier_method":"quote_only","quote_quantity":5,"quote_total":"9"})
except ValueError:pass
else:raise AssertionError("reused fixed-quantity quote")
q=quotes(b);q["fee_scenarios"][0]["fees"]=[i for i in q["fee_scenarios"][0]["fees"] if i["category"]!="stencil"]
r=calc(b,q,5);assert "stencil" in r["missing_fee_categories"] and r["total_batch"] is None and r["budget"]["per_board"]["state"]=="KNOWN_LOWER_BOUND_OVER"
q=quotes(b);q["fee_scenarios"][0]["tax_treatment"]="unknown"
assert not calc(b,q,5)["cost_complete"]
q=quotes(b);q["fee_scenarios"][0]["market"]="INTL"
assert calc(b,q,5)["fee_mode"]=="mismatched_service"
q=quotes(b);q["fee_scenarios"][0]["bom_fingerprint"]="bad"
assert calc(b,q,5)["fee_mode"]=="mismatched_bom"
# All-in quote counts once, not adding BOM again.
q=quotes(b);q["fee_scenarios"][0]={"board_qty":5,"bom_fingerprint":bom_fingerprint(b),"mode":"all_in",
    "market":"CN","service":"economic","tax_treatment":"excluded","total":"50","source":src(),
    "included_categories":["parts",*KINDS]}
assert calc(b,q,5)["total_batch"]=="50.00"
q["fee_scenarios"][0]["included_categories"].append("shipping")
assert calc(b,q,5)["total_batch"] is None
q=quotes(b);r=one_batch(b,q,5,NOW,AGE,AGE,False)
assert not r["cost_complete"] and not r["demo_only"]  # synthetic out of demo mode refused
x=bom();x["lines"].append(row("unknown",["U1"],{"mpn":None}))
r=calc(x,quotes(x),5)
assert r["component_known_batch"]=="8.00" and not r["component_cost_complete"] and r["total_batch"] is None
assert r["missing_price"][0]["reason"]=="MISSING_IDENTITY"
print("cost/stock/freshness/method/unknown fields, identity, all-in no double count and fee evidence checks passed")

# Candidate ranking: gate seam mocked only in TEST; actual compatibility smoke
# separately covers manufacturer's evidence and rejects fabricated real records.
b=bom();q=quotes(b)
candidate={"candidate_id":"extended","line_id":"group","candidate_part":EXT,
           "requirements":{"original_mpn":BASIC["mpn"],"manufacturer":BASIC["manufacturer"],"risk":"low"},
           "candidate_technical":{"mpn":EXT["mpn"],"manufacturer":EXT["manufacturer"]},
           "origin":{"brand":{"country":"CN","source_type":"manufacturer_official_brand","ref":"synthetic test",
                               "verified":True,"manufacturer":EXT["manufacturer"]}}}
p={"candidates":[candidate]}
gate={"status":"PASS","classification":"DIRECT_CANDIDATE","reasons":[],"evidence":[]}
with patch.object(ranking,"assess_candidate",return_value=gate):
    r=ranking.compare(b,q,p,5,NOW,AGE,AGE,True)["candidates"][0]
    assert Decimal(r["component_savings_eligible"])==Decimal(6) and r["total_savings_eligible"] is None
    assert r["candidate_fees_pending"] and r["domestic_preferred"]
    alt=deepcopy(b);alt["lines"][0]["part"]=deepcopy(EXT)
    candidate["candidate_fee_scenarios"]=[fees(alt,5)]
    r=ranking.compare(b,q,p,5,NOW,AGE,AGE,True)["candidates"][0]
    assert r["total_savings_eligible"]=="-14.00" and not r["automatic_replacement"]
    q["parts"][1]["inventory"]["available_qty"]=0
    r=ranking.compare(b,q,p,5,NOW,AGE,AGE,True)["candidates"][0]
    assert r["component_savings_eligible"] is None and r["candidate_supply"]=="INSUFFICIENT"
with patch.object(ranking,"assess_candidate",return_value={"status":"BLOCKED","classification":"ECO_REQUIRED","reasons":["technical pending"]}):
    r=ranking.compare(b,quotes(b),p,5,NOW,AGE,AGE,True)["candidates"][0]
    assert r["component_savings_eligible"] is None and not r["automatic_replacement"]
assert ranking.origin({"brand":{"country":"CN","source_type":"retail_seller","verified":True,"manufacturer":EXT["manufacturer"],"ref":"test"}},EXT)["brand"]=="UNKNOWN"
print("candidate economics/feeder re-quote/stock/technical ranking gate tested; no technical pass asserted from mock")

# Explicit CSV column mapping with DNP + original identity.
with tempfile.TemporaryDirectory() as temp:
    path=Path(temp)/"sample.csv"
    path.write_text('refs,qty,fit,mpn,sku,manufacturer\n"R1,R2",2,Y,DEMO-R-A,C-DEMO-A,Fixture A\nR3,1,N,DEMO-R-A,C-DEMO-A,Fixture A\n',encoding="utf-8")
    mapping={"columns":{"refs":"refs","qty_per_board":"qty","fitted":"fit","part.mpn":"mpn","part.sku":"sku","part.manufacturer":"manufacturer"},
             "defaults":{"assembly":"factory_smt","part.channel":"JLC_PCBA","part.market":"CN",
                         "part.service":"economic","part.warehouse":"public_smt"},
             "fitted_values":["Y"],"dnp_values":["N"],"currency":"CNY","budget":b["budget"],"board":b["board"]}
    x=normalize(path,mapping);assert len(x["lines"])==2 and x["lines"][0]["qty_per_board"]==2 and not x["lines"][1]["fitted"]
    path.write_text('refs,qty,fit,mpn,sku,manufacturer\nR1,2,Y,DEMO-R-A,C-DEMO-A,Fixture A\n',encoding="utf-8")
    try:normalize(path,mapping)
    except ValueError:pass
    else:raise AssertionError("BOM refdes count mismatch")
print("BOM normalization, DNP and count mismatch passed")
