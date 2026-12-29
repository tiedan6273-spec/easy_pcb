"""Compare same-layout native rule variants; report evidence gaps, never authorize writes."""
import argparse
import hashlib
import json
from pathlib import Path


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(path):
    obj=json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(obj,dict):
        raise ValueError(f"不是 JSON 对象: {path}")
    return obj


def load_audit(path):
    obj=load(path)
    if "result" in obj:
        data=obj.get("result")
        digest=hashlib.sha256(json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode("utf-8")).hexdigest()
        if digest!=obj.get("result_sha256") or not isinstance(data,dict):
            raise ValueError("工作台审计缓存内容校验失败")
        obj=data
    return obj


def flatten(value, prefix=()):
    if isinstance(value,dict):
        for k,v in value.items():
            yield from flatten(v,prefix+(str(k),))
    elif isinstance(value,list):
        for i,v in enumerate(value):
            yield from flatten(v,prefix+(str(i),))
    else:
        yield prefix,value


def raw_map(audit):
    rows=audit.get("raw_rule_records")
    if not isinstance(rows,list) or not rows:
        raise ValueError("审计缺少完整原生规则记录（不是有效规则摘要）")
    result={}
    for row in rows:
        if not isinstance(row,list) or len(row)!=3 or not isinstance(row[2],dict):
            raise ValueError("原始规则记录格式未知")
        ident=(row[0],row[1])
        if ident in result:
            raise ValueError("规则记录身份重复")
        result[ident]=row[2]
    return result


def map_rules(audit):
    view=audit["rule_coverage"]
    rules=view["nets"]
    scope=audit.get("scope_nets")
    if not isinstance(rules,dict) or not isinstance(scope,list) or set(scope)!=set(rules):
        raise ValueError("规则映射与网络范围不一致")
    return rules


def diff(old,new,allowed=(),protected=()):
    blocks=[]
    if old["board_uuid"]!=new["board_uuid"]:
        blocks.append("PCB UUID 不同，不能作为同候选规则对照")
    if old.get("enabled_layer_ids")!=new.get("enabled_layer_ids"):
        blocks.append("有效叠层改变，必须重新核定设计")
    if old.get("scope_all_nets") is not True or new.get("scope_all_nets") is not True:
        blocks.append("未获得两份全网范围审计，不可排除外部匹配变化")
    a,b=map_rules(old),map_rules(new)
    if set(a)!=set(b):
        blocks.append("网络集合改变，不是单纯规则变更")
    x,y=raw_map(old),raw_map(new)
    delta=[]; disable=[]
    for key in sorted(x.keys()|y.keys()):
        v,w=x.get(key),y.get(key)
        if v==w: continue
        delta.append({"type":key[0],"id":key[1],"before":v,"after":w})
        if w is None and key[0]=="RULE":
            disable.append([*key,"removed_rule"])
        if v is not None and w is not None:
            before,after=dict(flatten(v)),dict(flatten(w))
            for path,value in before.items():
                leaf=path[-1].lower()
                newvalue=after.get(path)
                if leaf in {"isopen","enabled","enable","isenabled","use"} and value is True and newvalue is not True:
                    disable.append([*key,".".join(path),"enabled_to_inactive_or_missing"])
                if leaf=="rulestate" and str(newvalue).upper() in {"DISABLE","DISABLED","OFF","INACTIVE","NONE"}:
                    if value!=newvalue: disable.append([*key,".".join(path),"rule_disabled"])
    affected=[];unverified=[];relax=[]
    for net in sorted(a.keys()|b.keys()):
        left,right=a.get(net),b.get(net)
        if not left or not right:
            affected.append({"net":net,"before":left,"after":right,"kind":"net_added_or_removed"});continue
        # Compare observable mapping and all calibrated layer widths, not raw
        # unrelated source version / rerun text. Full clearance etc remains unverified.
        fields=("net_class","pair","polarity","equal_length_group","selectors","width_rule","width_by_layer_mm",
                "pair_skew_max_mm","observed_track_layer_ids","layer_rule_evidence")
        before={k:left.get(k) for k in fields};after={k:right.get(k) for k in fields}
        if before!=after:
            affected.append({"net":net,"before":before,"after":after,"kind":"effective_observed_mapping_changed"})
        # An unverified observed mapping or uncalibrated layer is not an acceptable
        # inferred manufacturing/design threshold for either rule variant.
        if (left.get("covers_all_enabled_layers") is not True or right.get("covers_all_enabled_layers") is not True or
            left.get("rule_status") in {"blocked","unknown_net"} or right.get("rule_status") in {"blocked","unknown_net"}):
            unverified.append(net)
        lm,rm=left.get("width_by_layer_mm",{}),right.get("width_by_layer_mm",{})
        for layer in sorted(lm.keys() & rm.keys()):
            for k in ("stroMin","stroMax"):
                lv,rv=lm[layer].get(k),rm[layer].get(k)
                if type(lv) in (int,float) and type(rv) in (int,float) and (
                    (k=="stroMin" and rv<lv) or (k=="stroMax" and rv>lv)
                ):
                    relax.append({"net":net,"layer":layer,"field":k,"before_mm":lv,"after_mm":rv})
        lv,rv=left.get("pair_skew_max_mm"),right.get("pair_skew_max_mm")
        if type(lv) in (int,float) and type(rv) in (int,float) and rv>lv:
            relax.append({"net":net,"field":"pair_skew_max_mm","before_mm":lv,"after_mm":rv})
    affected_names={v["net"] for v in affected}
    outside=sorted(affected_names-set(allowed))
    critical=sorted(affected_names & set(protected))
    if outside: blocks.append("映射变化超出已声明网范围")
    if critical: blocks.append("涉及明确保护网，需要工程师/用户审查")
    if disable: blocks.append("存在规则禁用、删除或开关关闭，不接受为自动修复")
    if unverified: blocks.append("存在未校准的层规则，不能声称映射影响已完整确认")
    if delta and not affected: blocks.append("原生规则已变，但已观测宽度映射未呈现影响；非宽度规则不可据此放行")
    return {"old_board_sha256":old["board_sha256"],"new_board_sha256":new["board_sha256"],
            "pcb_uuid":old["board_uuid"],"old_rule_fingerprint":old.get("rule_fingerprint_sha256"),
            "new_rule_fingerprint":new.get("rule_fingerprint_sha256"),
            "mapping_changed_count":len(affected),"mapping_changes":affected,
            "raw_rule_change_count":len(delta),"raw_rule_changes":delta,
            "disabled_or_removed":disable,"unverified_nets":unverified,"outside_scope_nets":outside,
            "protected_nets_changed":critical,"relaxations":relax,"blockers":blocks,
            "write_authorized":False,"release_authorized":False,
            "scope":"审计已观测线宽/映射及原始规则差异，未证明间距、过孔、载流、阻抗、整板 DRC 的合格性。"}


def native_proof(proof_path, audit, run):
    """Validate provenance of a provided export. This does not execute or sign a DRC."""
    proof=load(proof_path)
    if proof.get("board_sha256")!=audit["board_sha256"] or proof.get("pcb_uuid")!=audit["board_uuid"]:
        raise ValueError("原生 DRC 回执未绑定此版本")
    if proof.get("rule_fingerprint_sha256")!=audit.get("rule_fingerprint_sha256"):
        raise ValueError("原生 DRC 回执的规则指纹不符")
    ident=run["identity"]; geo=run["fingerprints"]["variant_geometry"]
    if ident["board_sha256"]!=audit["board_sha256"] or proof.get("variant_geometry_sha256")!=geo:
        raise ValueError("规则对照未绑定候选几何指纹")
    flags=proof.get("native_drc_flags")
    if not isinstance(flags,list) or len(flags)!=3 or any(type(v)is not bool for v in flags) or flags!=[True,False,True]:
        raise ValueError("非已约定严格原生 DRC 标志")
    export=proof_path.parent/proof["native_drc_json"]
    if not export.resolve().is_relative_to(proof_path.parent.resolve()):
        raise ValueError("回执须引用本次证据目录内的原生输出")
    if sha(export)!=proof.get("native_drc_sha256"):
        raise ValueError("原生 DRC 内容哈希不一致")
    findings=json.loads(export.read_text(encoding="utf-8-sig"))
    if not isinstance(findings,list):
        raise ValueError("原生 DRC 导出格式不符合已验证回读契约")
    return {"board_sha256":audit["board_sha256"],"variant_geometry_sha256":geo,
            "native_drc_sha256":proof["native_drc_sha256"],"groups":len(findings),
            "source":str(export),"scope":"配对核验；未重新执行 DRC，不证明用户批准或缺陷清零"}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("before",type=Path);p.add_argument("after",type=Path)
    p.add_argument("--allowed-net",action="append",default=[])
    p.add_argument("--protected-net",action="append",default=[])
    p.add_argument("--old-run",type=Path);p.add_argument("--new-run",type=Path)
    p.add_argument("--old-proof",type=Path);p.add_argument("--new-proof",type=Path)
    p.add_argument("--output",type=Path)
    args=p.parse_args()
    try:
        old,new=load_audit(args.before),load_audit(args.after)
        r=diff(old,new,args.allowed_net,args.protected_net)
        if all((args.old_run,args.new_run,args.old_proof,args.new_proof)):
            a=native_proof(args.old_proof,old,load(args.old_run))
            b=native_proof(args.new_proof,new,load(args.new_run))
            r["native_proofs"]=[a,b]
            if a["variant_geometry_sha256"]!=b["variant_geometry_sha256"]:
                r["blockers"].append("两次原生 DRC 不是同一候选焊盘/铜几何")
            if b["groups"]:
                r["blockers"].append("新规则下仍有原生 DRC 分组，须读实际对象")
            # Zero groups alone never makes old findings legitimate waivers.
            if a["groups"]:
                r["blockers"].append("旧规则仍有告警，需逐条证据映射与工程裁决")
        else:
            r["blockers"].append("缺少两次同候选、各自规则下原生 DRC 回执")
        r["status"]="BLOCKED" if r["blockers"] else "EVIDENCE_READY_FOR_ENGINEER_REVIEW"
        if args.output:
            with args.output.open("x",encoding="utf-8") as fh:
                json.dump(r,fh,ensure_ascii=False,indent=2)
        summary={k:v for k,v in r.items() if k not in ("mapping_changes","raw_rule_changes")}
        summary["detail_file"]=str(args.output) if args.output else None
        print(json.dumps(summary,ensure_ascii=False,indent=2))
        return 2 if r["status"]=="BLOCKED" else 0
    except (OSError,ValueError,KeyError,TypeError) as e:
        print(json.dumps({"status":"BLOCKED","reason":str(e),"write_authorized":False},ensure_ascii=False))
        return 2


if __name__=="__main__":
    raise SystemExit(main())
