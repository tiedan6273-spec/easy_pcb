"""Offline comparison of technical candidates and hypothetical complete BOM costs.
Never writes BOM/EDA or orders. Technical gate first; economics separate.
"""
from __future__ import annotations
import argparse
from copy import deepcopy
from datetime import datetime, timezone, timedelta
from decimal import Decimal
import hashlib,json
from pathlib import Path

from budget import (obj,amount,integer,part_key,part_dict,one_batch,index_bom,iso,exact,money,default_json)
from compatibility import assess_candidate


def origin(proof,part):
    result={"brand":"UNKNOWN","manufacturing":"UNKNOWN","evidence":{}}
    if not isinstance(proof,dict):return result
    for k,types in (("brand",{"manufacturer_official_brand","manufacturer_corporate_record"}),
                    ("manufacturing",{"manufacturer_coo","manufacturer_official_origin"})):
        r=proof.get(k)
        if not isinstance(r,dict) or r.get("verified") is not True:continue
        if r.get("source_type") not in types or not isinstance(r.get("ref"),str) or not r["ref"].strip():continue
        if r.get("manufacturer")!=part["manufacturer"]:continue
        if k=="manufacturing" and (r.get("mpn")!=part["mpn"] or r.get("scope") not in {"full_mpn","specified_lot"}):
            continue
        country=r.get("country")
        if not isinstance(country,str) or len(country)!=2 or not country.isalpha():continue
        result[k]=country.upper()
        result["evidence"][k]=r
    return result


def matching_row(report,key):
    return next((r for r in report["bom_rows"] if part_key(r["part"],allow_unresolved=True)==key),None)


def scenario_delta(original,projected,full=False):
    if full:
        if original["cost_complete"] and projected["cost_complete"]:
            return Decimal(original["total_batch"])-Decimal(projected["total_batch"])
    elif original["component_cost_complete"] and projected["component_cost_complete"]:
        return Decimal(original["component_known_batch"])-Decimal(projected["component_known_batch"])
    return None


def compare(bom,quotes,proposal,qty,now,price_age,stock_age,demo=False):
    _,_,lines=index_bom(bom)
    base=one_batch(bom,quotes,qty,now,price_age,stock_age,demo)
    policy=proposal.get("policy",{})
    definition=policy.get("domestic_definition","brand")
    if definition not in {"brand","manufacturing"}:raise ValueError("国产口径须 brand 或 manufacturing")
    premium=amount(policy.get("domestic_premium_per_board","0"),"可接受同等条件国产溢价")
    rows=[];ids=set()
    for c in proposal.get("candidates",[]):
        cid=c.get("candidate_id")
        if not isinstance(cid,str) or not cid or cid in ids:raise ValueError("候选ID缺失/重复")
        ids.add(cid)
        line=lines.get(c.get("line_id"))
        record={"candidate_id":cid,"line_id":c.get("line_id"),"technical_status":"BLOCKED",
                "automatic_replacement":False,"component_savings_eligible":None,"total_savings_eligible":None}
        if not line or line.get("fitted") is not True:
            record["reason"]="未确定的实际装配BOM行";rows.append(record);continue
        try:
            old=part_dict(part_key(line.get("part")))
            new=part_dict(part_key(c.get("candidate_part")))
        except ValueError as e:
            record["reason"]=str(e);rows.append(record);continue
        record["original_part"]=old;record["candidate_part"]=new
        req=c.get("requirements",{});tech=c.get("candidate_technical",{})
        if (req.get("original_mpn"),req.get("manufacturer"))!=(old["mpn"],old["manufacturer"]) or (
                tech.get("mpn"),tech.get("manufacturer"))!=(new["mpn"],new["manufacturer"]):
            record["reason"]="原厂手册技术候选身份与真实BOM/采购完整料号不一致";rows.append(record);continue
        gate=assess_candidate(req,tech)
        record["technical_status"]=gate["status"];record["classification"]=gate.get("classification")
        record["technical_reasons"]=gate.get("reasons",[])
        record["technical_evidence"]=gate.get("evidence",[])
        record["risk"]=req.get("risk")
        country=origin(c.get("origin"),new)
        record["origin"]=country
        record["domestic_preferred"]=country[definition]=="CN"
        if gate["status"]=="FAIL":
            record["reason"]="技术硬条件不通过；不进入经济候选排序";rows.append(record);continue
        # Hypothetical, one original BOM line only. Recompute all grouped SKU
        # thresholds and fees; never write the BOM. Do not sum separate swaps.
        alt=deepcopy(bom)
        for item in alt["lines"]:
            if item["line_id"]==line["line_id"]:item["part"]=new
        aq=deepcopy(quotes)
        if "candidate_fee_scenarios" in c:
            # Exact candidate BOM fingerprint and quantity are checked by budget.
            aq["fee_scenarios"]=c["candidate_fee_scenarios"]
        report=one_batch(alt,aq,qty,now,price_age,stock_age,demo)
        value=matching_row(report,part_key(new))
        supply=(value or {}).get("stock",{}).get("state","UNKNOWN")
        record.update(candidate_supply=supply,candidate_stock=(value or {}).get("stock"),
                      candidate_project_component_known=report["component_known_batch"],
                      candidate_project_component_complete=report["component_cost_complete"],
                      candidate_project_total=report["total_batch"],
                      candidate_project_total_complete=report["cost_complete"],
                      candidate_budget=report["budget"],candidate_fees_pending=report["missing_fee_categories"])
        comparable=all(old[k]==new[k] for k in ("channel","market","service"))
        record["economics_scope_comparable"]=comparable
        comp=scenario_delta(base,report) if comparable else None
        full=scenario_delta(base,report,full=True) if comparable else None
        qualifies=(gate["status"]=="PASS" and supply=="SUFFICIENT" and comparable)
        if qualifies:
            record["component_savings_eligible"]=exact(comp)
            record["total_savings_eligible"]=money(full)
        else:
            record["unapproved_component_delta"]=exact(comp)
            record["unapproved_project_total_delta"]=money(full)
        record["eligible_for_rank"]=bool(qualifies and comp is not None)
        record["reason"]="技术直接候选+库存+当前同口径价" if record["eligible_for_rank"] else "技术/供货/价格证据待核，不能计入可替代节省"
        rows.append(record)
    # Domestic evidence is a preference within the user-configured comparable
    # cost band, never a bypass of technical/stock/budget hard conditions.
    ranked={}; preliminary={}
    def budget_rank(row):
        states=[v.get("state") for v in row.get("candidate_budget",{}).values()]
        return 2 if any(v=="OVER_BUDGET" for v in states) else 0 if "WITHIN_BUDGET" in states else 1
    def order(subset,key):
        # Compare landed totals only to landed totals; component-only evidence
        # does not displace a complete actual-scope quote.
        for level in {budget_rank(x) for x in subset}:
            peers=[x for x in subset if budget_rank(x)==level]
            best=max(Decimal(x[key]) for x in peers)
            for x in peers:
                saving=Decimal(x[key])
                x["within_domestic_premium_band"]=best-saving<=premium*qty
                x["cost_direction"]="SAVES" if saving>0 else "INCREASES" if saving<0 else "NEUTRAL"
        subset.sort(key=lambda x:(budget_rank(x),not(x["domestic_preferred"] and x["within_domestic_premium_band"]),
                                   -Decimal(x[key]),x["candidate_id"]))
        return [x["candidate_id"] for x in subset]
    for line_id in sorted({r.get("line_id") for r in rows if isinstance(r.get("line_id"),str)}):
        subset=[r for r in rows if r.get("line_id")==line_id and r.get("eligible_for_rank")]
        full=[r for r in subset if r.get("total_savings_eligible") is not None]
        partial=[r for r in subset if r.get("total_savings_eligible") is None]
        if full:ranked[line_id]=order(full,"total_savings_eligible")
        if partial:preliminary[line_id]=order(partial,"component_savings_eligible")
    return {"board_qty":qty,"domestic_definition":definition,"domestic_premium_per_board":exact(premium),
            "demo_only":demo,"baseline_cost":base["total_batch"],"baseline_component_known":base["component_known_batch"],
            "ranked_direct_candidates":ranked,"preliminary_component_rank":preliminary,"candidates":rows,
            "scope":"每行独立假设；直接候选仍须工程师批准、样件验证与下单授权。不能合计独立差额或将ECO/待核候选计入预算。",
            "automatic_replacement":False,"order_authorized":False}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("bom",type=Path);p.add_argument("quotes",type=Path);p.add_argument("candidates",type=Path)
    p.add_argument("--qty",type=int,action="append",required=True);p.add_argument("--as-of")
    p.add_argument("--max-price-age-hours",type=int,default=72);p.add_argument("--max-stock-age-hours",type=int,default=24)
    p.add_argument("--output",type=Path,required=True);p.add_argument("--demo",action="store_true")
    a=p.parse_args()
    try:
        b,q,c=obj(a.bom),obj(a.quotes),obj(a.candidates)
        now=iso(a.as_of) if a.as_of else datetime.now(timezone.utc)
        reports=[compare(b,q,c,integer(n,"板数",1),now,timedelta(hours=integer(a.max_price_age_hours,"价格时效",1)),
                         timedelta(hours=integer(a.max_stock_age_hours,"库存时效",1)),a.demo) for n in a.qty]
        result={"schema":"pcb-cost-candidate/v1","report":reports,
                "inputs":{k:hashlib.sha256(getattr(a,k).read_bytes()).hexdigest() for k in ("bom","quotes","candidates")}}
        with a.output.open("x",encoding="utf-8") as f:json.dump(result,f,ensure_ascii=False,indent=2,default=default_json)
        summary=[{"qty":x["board_qty"],"ranked_direct_candidates":x["ranked_direct_candidates"],"preliminary_component_rank":x["preliminary_component_rank"],
                  "candidate_count":len(x["candidates"]),"blocked_count":sum(not y.get("eligible_for_rank") for y in x["candidates"])}
                 for x in reports]
        print(json.dumps({"reports":summary,"output":str(a.output)},ensure_ascii=False));return 0
    except (ValueError,OSError,KeyError,TypeError) as e:
        print(json.dumps({"status":"BLOCKED","reason":str(e)},ensure_ascii=False));return 2


if __name__=="__main__":raise SystemExit(main())
