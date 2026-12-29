"""Offline, evidence-aware BOM and PCBA budgeting. Never queries, orders or changes a board."""
from __future__ import annotations
import argparse
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP, InvalidOperation
import hashlib
import json
from pathlib import Path

SCHEMA="pcb-cost/v1"
CHANNELS={"JLC_PCBA","LCSC_RETAIL","OTHER_DISTRIBUTOR","CONSIGNED"}
ASSEMBLIES={"factory_smt","factory_tht","self"}
FACTORY={"factory_smt","factory_tht"}
SCOPES={
 "parts":set(),
 "pcba_factory":{"pcb_fabrication","assembly_setup","stencil","assembly_operation","feeder","other_factory"},
 "pcba_landed":{"pcb_fabrication","assembly_setup","stencil","assembly_operation","feeder","other_factory","shipping","tax"}
}
CLASSES={"basic","extended","preferred_extended","other"}
ZERO=Decimal(0)


def obj(path):
    data=json.loads(Path(path).read_text(encoding="utf-8-sig"),parse_float=Decimal,
                    object_pairs_hook=unique_keys)
    if not isinstance(data,dict):raise ValueError("需要 JSON 对象")
    return data


def unique_keys(items):
    result={}
    for k,v in items:
        if k in result:raise ValueError(f"JSON 重复键: {k}")
        result[k]=v
    return result


def amount(x,where):
    if isinstance(x,bool) or x is None:raise ValueError(f"{where} 缺少数字")
    try:r=Decimal(str(x))
    except (InvalidOperation,ValueError) as e:raise ValueError(f"{where} 数值错误") from e
    if not r.is_finite() or r<0:raise ValueError(f"{where} 不是非负有限值")
    return r


def integer(x,where,minimum=0):
    if type(x)is not int or x<minimum:raise ValueError(f"{where} 需为整数 >= {minimum}")
    return x


def text(x,where):
    if not isinstance(x,str) or not x.strip():raise ValueError(f"{where} 缺少文本")
    return x.strip()


def iso(x):
    d=datetime.fromisoformat(text(x,"时间").replace("Z","+00:00"))
    if d.tzinfo is None:raise ValueError("时间缺少时区")
    return d.astimezone(timezone.utc)


def dtstr(x):return x.isoformat().replace("+00:00","Z")


def money(x):
    if x is None:return None
    return format(x.quantize(Decimal("0.01"),rounding=ROUND_HALF_UP),"f")


def exact(x):return format(x,"f") if x is not None else None


def part_key(part,allow_unresolved=False):
    if not isinstance(part,dict):raise ValueError("part 必须为对象")
    channel=text(part.get("channel"),"采购渠道")
    if channel not in CHANNELS and not (allow_unresolved and channel=="UNRESOLVED"):raise ValueError("未知采购渠道 "+channel)
    return (channel,text(part.get("sku"),"供应商 SKU/料号"),
            text(part.get("manufacturer"),"制造商"),text(part.get("mpn"),"完整制造商料号"),
            text(part.get("market"),"采购市场/区域"),text(part.get("service"),"服务类型"),
            text(part.get("warehouse"),"库源/供料范围"))


def part_dict(key):return dict(zip(("channel","sku","manufacturer","mpn","market","service","warehouse"),key))


def source_status(source,now,max_age,demo):
    """Structural provenance and freshness, not independent supplier authentication."""
    if not isinstance(source,dict):return "MISSING_SOURCE"
    kind=source.get("kind")
    if kind=="synthetic":
        if not demo:return "SYNTHETIC_NOT_ALLOWED"
    elif kind not in {"official_listing","authorized_api","official_quote","supplier_quote","purchase_invoice"}:
        return "UNVERIFIED_SOURCE"
    elif source.get("reviewed") is not True:
        return "UNREVIEWED_SOURCE"
    try:
        text(source.get("ref"),"报价证据位置/链接")
        if source.get("as_of_utc") is None:
            return "OBSERVATION_ONLY"
        seen=iso(source["as_of_utc"])
        observed=iso(source["observed_at_utc"])
        if seen>observed+timedelta(minutes=5) or observed>now+timedelta(minutes=5):
            return "INCONSISTENT_OBSERVATION_TIME"
        if source.get("artifact_sha256") is not None:
            h=source["artifact_sha256"]
            if not isinstance(h,str) or len(h)!=64 or any(c not in "0123456789abcdefABCDEF" for c in h):
                return "INVALID_EVIDENCE_HASH"
        if seen>now+timedelta(minutes=5):return "FUTURE_TIMESTAMP"
        if now-seen>max_age:return "STALE"
        if source.get("valid_until_utc") and now>iso(source["valid_until_utc"]):return "EXPIRED"
    except (ValueError,TypeError,KeyError):return "INVALID_SOURCE"
    return "DEMO_CURRENT" if kind=="synthetic" else "CURRENT_INPUT"


def current(status):return status in {"CURRENT_INPUT","DEMO_CURRENT"}


def channel_source(source,key,now,age,demo):
    # Explicit supplier/channel identity on every independent price, stock and
    # assembly classification receipt. Retail stock must never be reused for SMT.
    if not isinstance(source,dict) or any(source.get(k)!=v for k,v in
        zip(("channel","sku","market","service","warehouse"),(key[0],key[1],key[4],key[5],key[6]))):
        return "SOURCE_CHANNEL_OR_SKU_MISMATCH"
    if source.get("kind") in {"official_listing","authorized_api"}:
        from urllib.parse import urlparse
        host=urlparse(str(source.get("ref",""))).hostname or ""
        suffixes={"JLC_PCBA":("jlcpcb.com","jlc.com"),
                  "LCSC_RETAIL":("lcsc.com","szlcsc.com")}.get(key[0],())
        if suffixes and not any(host==s or host.endswith("."+s) for s in suffixes):
            return "OFFICIAL_LISTING_HOST_MISMATCH"
    return source_status(source,now,age,demo)


def if_schema(bom,quotes):
    if bom.get("schema")!=SCHEMA or quotes.get("schema")!=SCHEMA:
        raise ValueError("BOM/报价需统一 schema pcb-cost/v1")
    a=text(bom.get("currency"),"BOM币种");b=text(quotes.get("currency"),"报价币种")
    if a!=b:raise ValueError("BOM和报价币种不同，须另有明确换汇证据；本工具不自动兑换")
    return a


def index_bom(bom):
    rows=bom.get("lines")
    if not isinstance(rows,list) or not rows:raise ValueError("BOM 缺少器件行")
    groups=defaultdict(lambda:{"qty_per_board":0,"refs":[],"ids":[],"asm":defaultdict(int),"joints":defaultdict(int),"missing_joints":set()})
    omitted=[];ref_seen=set();id_seen=set();line_by_id={}
    for row in rows:
        line=text(row.get("line_id"),"BOM line_id")
        if line in id_seen:raise ValueError("重复 BOM 行 "+line)
        id_seen.add(line);line_by_id[line]=row
        refs=row.get("refs")
        if not isinstance(refs,list) or not refs or any(not isinstance(r,str) or not r.strip() for r in refs):
            raise ValueError(line+" 缺少位号")
        refs=[r.strip() for r in refs]
        if len(set(refs))!=len(refs) or ref_seen.intersection(refs):raise ValueError(line+" 位号重复")
        ref_seen.update(refs)
        if type(row.get("fitted"))is not bool:raise ValueError(line+" 必须明确装配或DNP")
        qty=integer(row.get("qty_per_board"),line+" 单板数量",1)
        if qty!=len(refs):raise ValueError(line+" 单板数量与位号数不同，先统一BOM分组/选装版本")
        if not row["fitted"]:
            omitted.append({"line_id":line,"refs":refs,"qty_per_board":qty});continue
        assembly=text(row.get("assembly"),line+" 装配归属")
        if assembly not in ASSEMBLIES:raise ValueError(line+" 未知装配归属")
        try:
            pk=part_key(row.get("part"))
        except ValueError:
            raw=row.get("part") if isinstance(row.get("part"),dict) else {}
            # Keep every unresolved BOM row isolated: never merge unknown SKU or
            # silently price another manufacturer's/region's part.
            pk=("UNRESOLVED","UNRESOLVED:"+line,str(raw.get("manufacturer") or "未知"),
                str(raw.get("mpn") or "未知"),str(raw.get("market") or "未知"),
                str(raw.get("service") or "未知"),str(raw.get("warehouse") or "未知"))
        if assembly in FACTORY and pk[0]!="JLC_PCBA":
            # Supplier retail/consigned stock does not prove PCBA availability.
            # Explicitly treat external material as an unresolved factory sourcing path.
            pass
        grp=groups[pk];grp["qty_per_board"]+=qty;grp["refs"].extend(refs);grp["ids"].append(line)
        grp["asm"][assembly]+=qty
        if "joints_per_part" in row:
            joints=integer(row["joints_per_part"],line+" 焊点数",1)
            grp["joints"][assembly]+=joints*qty
        else:grp["missing_joints"].add(assembly)
    return groups,omitted,line_by_id


def quote_index(quotes,currency):
    rows=quotes.get("parts",[])
    if not isinstance(rows,list):raise ValueError("报价 parts 需为数组")
    out={}
    for q in rows:
        key=part_key(q.get("part"))
        if key in out:raise ValueError("同一完整采购身份存在多份报价，先选定本次有效报价")
        if q.get("currency",currency)!=currency:raise ValueError("器件报价币种不一致")
        out[key]=q
    return out


def quantity(demand,purchase,boards):
    if not isinstance(purchase,dict):raise ValueError("缺 MOQ、倍数或实际损耗")
    minimum=integer(purchase.get("moq"),"MOQ",1)
    multiple=integer(purchase.get("order_multiple"),"采购倍数",1)
    fixed=integer(purchase.get("loss_fixed"),"固定余量")
    percent=amount(purchase.get("loss_percent"),"损耗/余量百分比")
    required=int((Decimal(demand)*(1+percent/100)).to_integral_value(rounding=ROUND_CEILING))+fixed
    calc=((max(minimum,required)+multiple-1)//multiple)*multiple
    quoted=purchase.get("vendor_billable_by_board_qty",{}).get(str(boards))
    if quoted is not None:
        quoted=integer(quoted,"本次报价实际计费数量",1)
        if quoted<calc or quoted%multiple:
            raise ValueError("实际计费数量与需求/MOQ/采购倍数矛盾")
        calc=quoted
    return calc,required


def select_tier(purchased,quote):
    method=quote.get("tier_method")
    if method=="quote_only":
        if quote.get("quote_quantity")!=purchased:raise ValueError("定量报价与计费采购数量不符")
        total=amount(quote.get("quote_total"),"实际定量元件报价")
        return purchased,total/purchased,total
    if method not in {"all_units","marginal"}:raise ValueError("价阶计费方式未知")
    tiers=quote.get("tiers")
    if not isinstance(tiers,list) or not tiers:raise ValueError("无数量阶梯")
    table={}
    for row in tiers:
        n=integer(row.get("min_quantity"),"价阶起始数量",1)
        if n in table:raise ValueError("重复数量价阶")
        table[n]=amount(row.get("unit_price"),"单价")
    valid=[n for n in table if n<=purchased]
    if not valid:raise ValueError("采购数量未达到任何报价阶梯")
    threshold=max(valid)
    if method=="all_units":return threshold,table[threshold],table[threshold]*purchased
    if min(table)!=1:raise ValueError("分段计价缺从第一件起始的阶梯")
    steps=sorted(table);total=ZERO
    for i,start in enumerate(steps):
        if start>purchased:break
        end=min(purchased+1,steps[i+1]) if i+1<len(steps) else purchased+1
        total+=(end-start)*table[start]
    return threshold,total/purchased,total


def stock_status(q,key,purchased,now,age,demo,has_factory):
    stk=q.get("inventory")
    if not isinstance(stk,dict):return {"state":"UNKNOWN","reason":"无单独库存快照"}
    if any(stk.get(k)!=v for k,v in zip(("channel","sku","market","service","warehouse"),(key[0],key[1],key[4],key[5],key[6]))):
        return {"state":"UNKNOWN","reason":"库存渠道/SKU 与采购身份不一致"}
    src=channel_source(stk.get("source"),key,now,age,demo)
    if not current(src):return {"state":"UNKNOWN","reason":src,"source":stk.get("source")}
    if has_factory:
        if key[0]!="JLC_PCBA":
            return {"state":"UNKNOWN","reason":"外购/寄存器件未确认可贴订单"}
        if stk.get("smt_available") is not True:
            return {"state":"UNAVAILABLE" if stk.get("smt_available") is False else "UNKNOWN",
                    "reason":"嘉立创 PCBA 可贴状态未满足","source":stk.get("source")}
    try:n=integer(stk.get("available_qty"),"库存")
    except ValueError:return {"state":"UNKNOWN","reason":"无库存数量","source":stk.get("source")}
    return {"state":"SUFFICIENT" if n>=purchased else "INSUFFICIENT","quantity":n,
            "required_purchase":purchased,"lead_time_days":stk.get("lead_time_days"),"source":stk["source"]}


def classify(q,key,now,age,demo):
    c=q.get("assembly_class")
    if key[0]!="JLC_PCBA" or not isinstance(c,dict):return None
    if c.get("value") not in CLASSES or not current(channel_source(c.get("source"),key,now,age,demo)):return None
    return c["value"]


def price_group(key,grp,q,boards,now,age,demo):
    demand=grp["qty_per_board"]*boards
    factory=bool(set(grp["asm"])&FACTORY)
    row={"part":part_dict(key),"line_ids":grp["ids"],"refs":grp["refs"],"qty_per_board":grp["qty_per_board"],
         "installed_quantity":demand,"price_status":"MISSING_IDENTITY" if key[0]=="UNRESOLVED" else "MISSING_QUOTE","price_source":None,
         "purchase_quantity":None,"required_with_loss":None,"excess_over_installed":None,"tier_min_quantity":None,
         "unit_price":None,"batch_amount":None,"historical_estimate":None,"installed_value_per_board":None,
         "stock":{"state":"UNKNOWN","reason":"没有采购数量和渠道匹配报价"},"assembly_class":None}
    if q is None:return row,ZERO,False
    src=channel_source(q.get("source"),key,now,age,demo)
    row.update(price_status=src,price_source=q.get("source"),assembly_class=classify(q,key,now,age,demo))
    try:
        purchased,required=quantity(demand,q.get("purchase"),boards)
    except ValueError as e:
        row["price_status"]="MISSING_PURCHASE_TERMS";row["reason"]=str(e);return row,ZERO,False
    row.update(purchase_quantity=purchased,required_with_loss=required,excess_over_installed=purchased-demand,
               stock=stock_status(q,key,purchased,now,age,demo,factory))
    try:threshold,unit,spend=select_tier(purchased,q)
    except ValueError as e:
        row["price_status"]="MISSING_OR_INVALID_PRICE";row["reason"]=str(e);return row,ZERO,False
    row["tier_method"]=q.get("tier_method")
    if current(src):
        row.update(tier_min_quantity=threshold,unit_price=exact(unit),batch_amount=exact(spend),
                   installed_value_per_board=exact(unit*grp["qty_per_board"]))
        return row,spend,True
    if src in {"STALE","EXPIRED"}:
        row.update(tier_min_quantity=threshold,unit_price=exact(unit),historical_estimate=exact(spend))
    return row,ZERO,False


def metrics(groups,rows,boards):
    cls={part_key(r["part"],allow_unresolved=True):r["assembly_class"] for r in rows}
    result={"per_batch":1,"per_board":boards}
    scopes={"all_factory":FACTORY,"factory_smt":{"factory_smt"},"factory_tht":{"factory_tht"}}
    for name,scope in scopes.items():
        per=0;joints=0;missing=False;classes=[]
        for key,g in groups.items():
            if not (set(g["asm"])&scope):continue
            per+=sum(g["asm"].get(k,0) for k in scope)
            joints+=sum(g["joints"].get(k,0) for k in scope)
            missing|=bool(g["missing_joints"]&scope)
            classes.append(cls[key])
        result[name]={"per_placement":per*boards,"per_joint":None if missing else joints*boards,
                      "per_unique_part":len(classes)}
        for c in CLASSES:
            result[name]["per_unique_"+c]=None if None in classes else classes.count(c)
    return result


def bom_fingerprint(bom):
    board=bom.get("board")
    if not isinstance(board,dict) or any(not isinstance(board.get(k),str) or not board[k].strip() for k in ("board_id","variant","revision")):
        raise ValueError("请明确板身份/装配变体/版本；不能将其他BOM的实际装配报价套入")
    normalized={"board":board,"lines":sorted(bom["lines"],key=lambda r:r["line_id"])}
    raw=json.dumps(normalized,sort_keys=True,ensure_ascii=False,separators=(",",":"),default=default_json).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def applicable_fee_categories(scope):return SCOPES[scope]


def fee_quantity(f,ms):
    basis=f.get("basis")
    if basis in {"per_batch","per_board"}:return ms[basis]
    if basis=="quoted_line":return integer(f.get("quoted_units"),"实际报价行计费单位数")
    if basis=="per_side":return integer(f.get("quoted_side_units"),"实际报价计费面数",1)
    kind=f.get("assembly_scope","all_factory")
    m=ms.get(kind)
    if not isinstance(m,dict):raise ValueError("不明装配计费范围")
    if basis=="per_extra_unique":
        threshold=integer(f.get("included_unique_parts"),"免费/已含品种数")
        return max(0,m["per_unique_part"]-threshold)
    if basis not in m:raise ValueError("未知费用单位；使用实际报价的计费单位")
    if m[basis] is None:raise ValueError("缺焊点、库分类或实际装配证据")
    return m[basis]


def scenarios(quotes,boards):
    found=[s for s in quotes.get("fee_scenarios",[]) if s.get("board_qty")==boards]
    if len(found)>1:raise ValueError("同数量存在多个费用方案，先选定本次PCBA报价")
    return found[0] if found else None


def fees_for(groups,rows,quotes,qty,scope,now,age,demo,currency,bom_key):
    required=applicable_fee_categories(scope)
    if not required:
        return {"scope":scope,"mode":"parts_only","lines":[],"missing":[],"known":ZERO,"all_in":None}
    s=scenarios(quotes,qty)
    if not s:
        return {"scope":scope,"mode":"missing","lines":[],"missing":sorted(required),"known":ZERO,"all_in":None}
    if s.get("currency",currency)!=currency:raise ValueError("装配报价币种与BOM不一致")
    if s.get("bom_fingerprint")!=bom_key:
        return {"scope":scope,"mode":"mismatched_bom","lines":[],"missing":["assembly_quote_bom_mismatch"]+sorted(required),"known":ZERO,"all_in":None}
    services={(k[4],k[5]) for k,g in groups.items() if set(g["asm"])&FACTORY and k[0]=="JLC_PCBA"}
    if len(services)>1 or (services and (s.get("market"),s.get("service")) not in services):
        return {"scope":scope,"mode":"mismatched_service","lines":[],"missing":["market/service_mismatch"]+sorted(required),"known":ZERO,"all_in":None}
    if s.get("mode")=="all_in":
        include=s.get("included_categories",[])
        # Whole quoted total, never add the component purchases again.
        needed=required|{"parts"}
        missing=sorted(needed-set(include))
        extras=set(include)-needed
        if extras:missing.append("all_in_scope_mismatch:"+",".join(sorted(extras)))
        expected_tax="included" if scope=="pcba_landed" else quotes.get("budget_tax_basis")
        if s.get("tax_treatment")!=expected_tax:missing.append("all_in_tax_basis_unknown_or_mismatch")
        prov=source_status(s.get("source"),now,age,demo)
        known=ZERO
        valid=current(prov) and not missing
        if not current(prov):missing.append("all_in_quote:"+prov)
        if valid:
            try:known=amount(s.get("total"),"整单报价")
            except ValueError:missing.append("all_in_total_missing")
        return {"scope":scope,"mode":"all_in","lines":[{"category":"all_in","source":s.get("source"),
                      "status":prov,"included_categories":include,"amount":exact(known) if not missing else None}],
                "missing":missing,"known":known if not missing else ZERO,"all_in":known if not missing else None}
    if s.get("mode")!="itemized":raise ValueError("装配报价必须 itemized 或 all_in")
    ms=metrics(groups,rows,qty)
    total=ZERO;lines=[];seen=set();present={};ids=set()
    for f in s.get("fees",[]):
        uid=text(f.get("id"),"费用条目id")
        if uid in ids:raise ValueError("费用条目重复 "+uid)
        ids.add(uid)
        cat=text(f.get("category"),"费用分类")
        if cat not in required:
            # Explicitly exclude non-budget scope instead of silently charging it.
            lines.append({"id":uid,"category":cat,"status":"OUT_OF_SCOPE"});continue
        seen.add(cat);prov=source_status(f.get("source",s.get("source")),now,age,demo)
        rec={"id":uid,"category":cat,"name":f.get("name"),"basis":f.get("basis"),"source":f.get("source",s.get("source")),
             "status":prov,"amount":None}
        if current(prov):
            try:
                unit=amount(f.get("rate"),uid+" 费率")
                units=fee_quantity(f,ms);cost=unit*units
                rec.update(units=units,rate=exact(unit),amount=exact(cost));total+=cost
            except ValueError as e:rec.update(status="MISSING_FEE_INPUT",reason=str(e))
        present[cat]=present.get(cat,True) and rec["amount"] is not None
        lines.append(rec)
    missing=sorted(cat for cat in required if cat not in seen or not present[cat])
    if scope=="pcba_landed":
        if s.get("tax_treatment")!="itemized" or quotes.get("part_tax_basis")!="excluded":
            missing.append("landed_tax_must_be_ex_tax_parts_plus_actual_itemized_tax_or_all_in")
    elif s.get("tax_treatment")!=quotes.get("budget_tax_basis"):
        missing.append("factory_fee_tax_basis_unknown_or_mismatch")
    return {"scope":scope,"mode":"itemized","lines":lines,"missing":missing,"known":total,"all_in":None}


def limits(bom,qty):
    b=bom.get("budget",{})
    cap=b.get("per_board")
    table=b.get("batch_limits",{})
    if not isinstance(table,dict):raise ValueError("批量预算表须对象，键为批次板数")
    raw=table.get(str(qty))
    return amount(cap,"每板预算") if cap is not None else None,amount(raw,"批量预算") if raw is not None else None


def judge(known,complete,qty,per,batch):
    caps={}
    for name,limit,total in (("per_board",per,known/qty),("batch",batch,known)):
        if limit is None:
            caps[name]={"state":"NOT_SET"};continue
        if total>limit:
            status="OVER_BUDGET" if complete else "KNOWN_LOWER_BOUND_OVER"
        elif not complete:status="UNKNOWN"
        else:status="WITHIN_BUDGET"
        caps[name]={"state":status,"limit":money(limit),"known_lower_bound":money(total),
                    "difference_limit_minus_total":money(limit-total) if complete else None}
    return caps


def one_batch(bom,quotes,qty,now,price_age,stock_age,demo):
    currency=if_schema(bom,quotes);qty=integer(qty,"批次板数",1)
    if qty>10_000_000:raise ValueError("批量过大，需明确分批报价")
    scope=bom.get("budget",{}).get("scope")
    if scope not in SCOPES:raise ValueError("预算范围须 parts/pcba_factory/pcba_landed")
    basis=bom.get("budget",{}).get("tax_basis")
    if basis not in {"included","excluded"} or (scope=="pcba_landed" and basis!="included"):
        raise ValueError("预算须明确税口径 included/excluded；landed须included")
    if quotes.get("budget_tax_basis")!=basis:
        raise ValueError("报价预算税口径和预算不同/未确认")
    tax_known=quotes.get("part_tax_basis") in {"included","excluded"} and (
        scope=="pcba_landed" or quotes.get("part_tax_basis")==basis)
    groups,dnp,_=index_bom(bom);qidx=quote_index(quotes,currency);bk=bom_fingerprint(bom)
    rows=[];part_total=ZERO;unknown=[];stock_blocked=[]
    for key,group in sorted(groups.items()):
        row,cost,complete=price_group(key,group,qidx.get(key),qty,now,price_age,demo)
        # Separate freshness limits for inventory and quotes.
        q=qidx.get(key)
        if q is not None and row["purchase_quantity"] is not None:
            row["stock"]=stock_status(q,key,row["purchase_quantity"],now,stock_age,demo,bool(set(group["asm"])&FACTORY))
        if not tax_known:
            # Do not claim incompatible tax-basis component figures as budget-known.
            complete=False;cost=ZERO;row["price_status"]="UNKNOWN_OR_MISMATCHED_PART_TAX_BASIS"
            row["unmatched_tax_amount"]=row["batch_amount"];row["batch_amount"]=None
            row["installed_value_per_board"]=None
        if not complete:unknown.append({"part":row["part"],"reason":row["price_status"]})
        if row["stock"]["state"]!="SUFFICIENT":stock_blocked.append({"part":row["part"],**row["stock"]})
        rows.append(row);part_total+=cost
    fee=fees_for(groups,rows,quotes,qty,scope,now,price_age,demo,currency,bk)
    if fee["mode"]=="all_in":
        # Incomplete all-in quote is not added to partial component observations.
        complete=fee["all_in"] is not None and not fee["missing"]
        known=fee["all_in"] if complete else part_total
        cost_note="all-in actual quote used once; component Pareto is separately observed; unresolved stock/part estimates do not prove deliverability"
    else:
        complete=not unknown and not fee["missing"]
        known=part_total+fee["known"]
        cost_note="known fresh input prices and nonnegative quoted fee lines; any omitted costs mean lower bound only"
    total=known if complete else None
    per,batch=limits(bom,qty)
    priced=sorted((r for r in rows if r["batch_amount"] is not None),
                  key=lambda r:(-Decimal(r["batch_amount"]),r["part"]["mpn"]))
    cum=ZERO;pareto=[]
    for r in priced:
        v=Decimal(r["batch_amount"]);cum+=v
        pareto.append({"part":r["part"],"line_ids":r["line_ids"],"batch_amount":r["batch_amount"],
                       "share_of_known_component_cost_pct":exact(v/part_total*100) if part_total else None,
                       "cumulative_known_pct":exact(cum/part_total*100) if part_total else None})
    ready=not stock_blocked and not unknown and not fee["missing"]
    return {"board_qty":qty,"bom_fingerprint":bk,"scope":scope,"currency":currency,"budget_tax_basis":basis,"part_tax_basis":quotes.get("part_tax_basis"),"as_of_utc":dtstr(now),"demo_only":demo,
            "source_mode":"offline provided evidence; no live supplier authentication",
            "component_known_batch":exact(part_total),"component_cost_complete":not unknown,
            "fee_mode":fee["mode"],"fee_known_batch":exact(fee["known"]),
            "cost_complete":complete,"total_batch":money(total),"effective_per_board":money(total/qty) if total is not None else None,
            "known_lower_bound_batch":money(known),"budget":judge(known,complete,qty,per,batch),
            "supply_state":"ALL_LISTED_STOCK_SUFFICIENT" if ready else "BLOCKED_PENDING",
            "stock_pending":stock_blocked,"missing_price":unknown,"missing_fee_categories":fee["missing"],
            "cost_note":cost_note,"bom_rows":rows,"dnp_rows":dnp,"fee_rows":fee["lines"],"component_pareto":pareto,
            "engineering_approval":False,"ordering_authorized":False}


def default_json(o):
    if isinstance(o,Decimal):return exact(o)
    raise TypeError(type(o))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("bom",type=Path);p.add_argument("quotes",type=Path)
    p.add_argument("--qty",type=int,action="append",required=True)
    p.add_argument("--as-of",help="ISO UTC/offset；固定日期便于回归")
    p.add_argument("--max-price-age-hours",type=int,default=72)
    p.add_argument("--max-stock-age-hours",type=int,default=24)
    p.add_argument("--demo",action="store_true",help="仅合成/教学报价，结果明确标演示")
    p.add_argument("--output",type=Path,help="新建 JSON 全量报告，默认 stdout 精简摘要")
    args=p.parse_args()
    try:
        b,q=obj(args.bom),obj(args.quotes)
        now=iso(args.as_of) if args.as_of else datetime.now(timezone.utc)
        price_age=timedelta(hours=integer(args.max_price_age_hours,"报价时效",1))
        stock_age=timedelta(hours=integer(args.max_stock_age_hours,"库存时效",1))
        if len(args.qty)!=len(set(args.qty)):raise ValueError("批量场景重复")
        reports=[one_batch(b,q,n,now,price_age,stock_age,args.demo) for n in args.qty]
        result={"schema":SCHEMA,"bom_sha256":hashlib.sha256(args.bom.read_bytes()).hexdigest(),
                "quotes_sha256":hashlib.sha256(args.quotes.read_bytes()).hexdigest(),"reports":reports}
        if args.output:
            with args.output.open("x",encoding="utf-8") as fh:json.dump(result,fh,ensure_ascii=False,indent=2,default=default_json)
        summary=[]
        for r in reports:
            row={k:v for k,v in r.items() if k not in {"bom_rows","dnp_rows","fee_rows","component_pareto","missing_price","stock_pending"}}
            row["missing_price_count"]=len(r["missing_price"]);row["stock_pending_count"]=len(r["stock_pending"])
            row["pareto_top3"]=r["component_pareto"][:3];summary.append(row)
        print(json.dumps({"reports":summary,"detail_file":str(args.output) if args.output else None},ensure_ascii=False,default=default_json))
        return 0  # Report generated, not budget/stock/engineering approval.
    except (OSError,ValueError,TypeError,KeyError,InvalidOperation) as e:
        print(json.dumps({"status":"BLOCKED","reason":str(e)},ensure_ascii=False));return 2


if __name__=="__main__":
    raise SystemExit(main())
