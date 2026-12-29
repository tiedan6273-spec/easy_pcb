"""Read-only PCB task dispatcher; deterministic local evidence, not an EDA or release engine."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import os
import sys
import tempfile
import time
from zipfile import Path as ZipPath, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "simulation"))
from native_dc import documents, select_board  # existing tested native record parser
sys.path.insert(0, str(ROOT / "review"))

SCHEMA = 1
COPPER_TYPES = {"TOP", "BOTTOM", "SIGNAL", "POWER", "PLANE"}
PHYSICAL_TYPES = {"LAYER", "LAYER_PHYS"}
RULE_TYPES = {"RULE", "RULE_SELECTOR", "RULE_TEMPLATE", "NET", "PAD_NET", "LAYER", "LAYER_PHYS"}
PIN_TYPES = {"PAD_NET", "NET", "COMPONENT", "ATTR", "PAD", "CANVAS", "META"}
MODES = ("review", "candidate", "release")
TOPICS = ("layout", "routing", "rules", "power", "signal", "assembly", "schematic", "manufacturing", "silk", "cost")


def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()


def normalized_json(obj):
    # Native layer IDs are sometimes int keys. JSON loading makes them strings;
    # canonicalize before hashing so verified cache survives a write/read cycle.
    if isinstance(obj,dict):
        result={}
        for key,value in obj.items():
            if type(key) not in (str,int):
                raise ValueError("非 JSON 对象键")
            text=str(key)
            if text in result:
                raise ValueError("JSON 键标准化后发生碰撞")
            result[text]=normalized_json(value)
        return result
    if isinstance(obj,(tuple,list)):
        return [normalized_json(v) for v in obj]
    return obj


def canonical(obj):
    return json.dumps(normalized_json(obj), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def fingerprint(obj):
    return digest_bytes(canonical(obj))


def digest_file(path):
    with open(path, "rb") as stream:
        h = hashlib.sha256()
        for chunk in iter(lambda: stream.read(2**20), b""):
            h.update(chunk)
    return h.hexdigest()


def sorted_records(rows):
    return sorted(rows, key=lambda row: (row[0], row[1], canonical(row[2])))


def choose_member(archive, suffix, explicit=None, optional=False):
    members = [i.filename for i in archive.infolist() if not i.is_dir() and i.filename.lower().endswith(suffix)]
    if len(members) != len(set(members)):
        raise ValueError(f"压缩包内 {suffix} 成员重名")
    if explicit is not None:
        if explicit not in members:
            raise ValueError(f"指定成员不存在或类型不匹配: {explicit}")
        return explicit
    if optional and not members:
        return None
    if len(members) != 1:
        raise ValueError(f"请明确选择 {suffix} 成员；候选：{members}")
    return members[0]


def project_info(data):
    if data is None:
        return None
    obj = json.loads(data.decode("utf-8-sig"))
    profile = obj.get("profile", {})
    if not isinstance(profile.get("pcbs"), dict):
        raise ValueError("原生项目索引缺少 profile.pcbs")
    return {"name": obj.get("name"), "sha256":digest_bytes(data), "pcb_uuids": sorted(profile["pcbs"])}


def native_source(source, board_member=None, project=None, project_member=None, uuid=None):
    """Read an explicit filesystem board or ZIP member without extracting or launching EDA."""
    source = Path(source).resolve()
    before = digest_file(source)
    with ExitStack() as stack:
        index = None
        if source.suffix.lower() == ".zip":
            if project is not None:
                raise ValueError("ZIP 输入请使用同包 --project-member；拒绝从其他项目混入")
            archive = stack.enter_context(ZipFile(source))
            member = choose_member(archive, ".epcb2", board_member)
            index_member = choose_member(archive, ".eprj3", project_member, optional=True)
            board = ZipPath(archive, member)
            if index_member:
                index = project_info(archive.read(index_member))
                index["member"] = index_member
        elif source.suffix.lower() == ".epcb2":
            if board_member or project_member:
                raise ValueError("单 PCB 文件不应指定 ZIP 成员")
            member, board = None, source
            if project is not None:
                index_path = Path(project).resolve()
                if index_path.suffix.lower() != ".eprj3" or not source.is_relative_to(index_path.parent):
                    raise ValueError("项目索引须属于该 PCB 所在工程")
                index = project_info(index_path.read_bytes())
                index["path"] = str(index_path)
        else:
            raise ValueError("仅支持原生 .epcb2、含原生工程的 .zip")
        docs, board_sha = documents(board, {"PCB": None, "FOOTPRINT": None, "DEVICE": None})
        rows, uid = select_board(docs["PCB"], uuid)
    if digest_file(source) != before:
        raise ValueError("读取期间源文件发生变动；重新锁定基线")
    if index and "path" in index and digest_file(index["path"]) != index["sha256"]:
        raise ValueError("读取期间项目索引发生变动")
    return rows, docs, {"source":str(source),"source_sha256":before,"pcb_member":member,
                        "board_sha256":board_sha,"pcb_uuid":uid,"project":index}


def snapshot(rows, docs, identity):
    active = {v["layerId"]:v for k, _, v in rows
              if k == "LAYER" and v.get("use") is True and v.get("layerType") in COPPER_TYPES}
    phys = {}
    for k, key, v in rows:
        if k != "LAYER_PHYS":
            continue
        key_parts = json.loads(key)
        if not isinstance(key_parts, list) or len(key_parts)<2 or type(key_parts[1]) is not int:
            raise ValueError("无法解析原生物理叠层 ID")
        phys[key_parts[1]] = v
    z = [phys.get(layer, {}).get("zIndex") for layer in active]
    physical_ok = bool(active) and all(type(n) in (int, float) for n in z) and len(z) == len(set(z))
    order = sorted(active, key=lambda layer:phys[layer]["zIndex"]) if physical_ok else []
    # Only records known to have no copper/geometry effect are omitted in the
    # *local screening* dependency. Never omit unknown record types or copper text.
    silk = {v["layerId"] for k, _, v in rows if k=="LAYER" and v.get("layerType") in {"TOP_SILK", "BOT_SILK"}}
    geom_rows = [r for r in rows if not (r[0] == "STRING" and r[2].get("layerId") in silk)]
    libraries = {kind:{uid:sorted_records(records) for uid,records in docs[kind].items()}
                 for kind in ("FOOTPRINT","DEVICE")}
    # Rule-variant comparator excludes only known rule metadata. NET identities
    # remain and PAD_NET/actual copper connectivity stay in the geometry digest.
    # Unknown objects stay in; this may conservatively block a legitimate diff.
    variant_rows=[(k,key,{} if k=="NET" else value) for k,key,value in rows
                  if k not in {"RULE","RULE_SELECTOR","RULE_TEMPLATE"}]
    fingerprints = {
        "variant_geometry":fingerprint([sorted_records(variant_rows),libraries]),
        "physical":fingerprint(sorted_records(r for r in rows if r[0] in PHYSICAL_TYPES)),
        "rule_records":fingerprint(sorted_records(r for r in rows if r[0] in RULE_TYPES)),
        "pin_records":fingerprint([sorted_records(r for r in rows if r[0] in PIN_TYPES),libraries]),
        "screening_geometry":fingerprint([sorted_records(geom_rows),libraries]),
    }
    marker = []
    for k, _, v in rows:
        if k == "STRING":
            t = str(v.get("text","")).upper()
            if any(tag in t for tag in ("DO NOT FABRICATE","禁止投板","WIP")):
                marker.append(str(v.get("text",""))[:180])
    inventory = dict(Counter(k for k, _, _ in geom_rows))
    return {
        "identity":identity, "actual_layers":len(active), "physical_order_ok":physical_ok,
        "active_layers":[{"id":layer,"name":active[layer].get("layerName"),"z_index":phys.get(layer,{}).get("zIndex")}
                         for layer in (order if physical_ok else sorted(active))],
        "wip_markers":marker, "fingerprints":fingerprints, "screening_inventory":inventory,
        "rule_scope":"原生规则/选择器/网络/焊盘记录指纹，未确认有效优先级或单位，不等同实际规则验收"
    }


def requirements(mode, topics):
    checks=["identity","local_inventory"]
    chosen=set(topics)
    if chosen & {"layout","assembly","routing","rules","signal","power"}:
        checks.append("native_pin_coverage")
    if chosen & {"rules","routing","signal","power","manufacturing","layout"}:
        checks.append("effective_rules")
    if chosen & {"layout","routing","assembly","signal","manufacturing"} or (mode!="review" and "rules" in chosen):
        checks.append("local_geometry")
    if "power" in chosen:
        checks.append("power_and_return")
    if "signal" in chosen:
        checks.append("interface_return_and_signal")
    if "assembly" in chosen:
        checks.append("mechanical_and_access")
    if "schematic" in chosen:
        checks.append("schematic_pin_and_erc")
    if "silk" in chosen:
        checks.append("silk_and_manufacturing_clearance")
    if "cost" in chosen:
        checks.append("bom_cost_supply_and_datasheet")  # needs separately supplied BOM, quote and technical evidence
    if mode=="release":
        # A fresh final native report is not optional or cacheable.
        checks.extend(("native_drc","cam_readback","design_risk_acceptance"))
    return checks


def plan(snapshot, mode, topics, expected_layers=None, expected_project=None, expected_uuid=None, nets=()):
    identity=snapshot["identity"]
    issues=[]
    if not snapshot["physical_order_ok"]:
        issues.append("有效铜层缺少唯一可确认的物理顺序")
    if identity["project"] and identity["pcb_uuid"] not in identity["project"]["pcb_uuids"]:
        issues.append("项目索引未包含原生 PCB UUID")
    if expected_uuid and identity["pcb_uuid"] != expected_uuid:
        issues.append("PCB UUID 与指定目标不一致")
    if expected_layers is not None and expected_layers!=snapshot["actual_layers"]:
        issues.append("指定层数与有效铜层数量不一致")
    if expected_project is not None and (
        identity["project"] is None or identity["project"]["name"] != expected_project):
        issues.append("项目名称与指定目标不一致")
    if mode!="review":
        if (not all((identity["project"], expected_project, expected_uuid)) or
                expected_layers is None):
            issues.append("试改/交付需明确项目、目标 UUID 和预期有效层数")
    if mode=="release" and snapshot["wip_markers"]:
        issues.append("原生板仍含 WIP/禁止制板标记")
    needed=requirements(mode,topics)
    status={key:{"status":"NOT_RUN"} for key in needed}
    status["identity"]={"status":"FAIL" if issues else "PASS","reasons":issues}
    # This dispatcher never grants write authorization or release; identity PASS
    # merely allows offline evidence collection.
    return {"schema":SCHEMA,"mode":mode,"topics":list(topics),"nets":list(nets),
            "identity":identity,"actual_layers":snapshot["actual_layers"],
            "expected_layers":expected_layers,"active_layers":snapshot["active_layers"],
            "wip_markers":snapshot["wip_markers"],"fingerprints":snapshot["fingerprints"],
            "checks":status,"board_write_authorized":False,"release_authorized":False,
            "next":"identity_only" if issues else "local_review",
            "scope":"只读调度/筛查。PASS 仅指具体检查；未执行的必要原生 DRC/CAM、仿真、机械或实测不可继承。"
           }


def safe_workspace(path, source):
    path=Path(path).resolve()
    if path.is_relative_to(ROOT) or path == Path(source).resolve():
        raise ValueError("状态目录必须是独立输出目录，不能是 Skill 或 PCB 文件")
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_json(path, payload):
    """Atomic local checkpoint; never target a native project/board."""
    path.parent.mkdir(parents=True,exist_ok=True)
    raw=json.dumps(payload,ensure_ascii=False,indent=2,allow_nan=False).encode("utf-8")+b"\n"
    with tempfile.NamedTemporaryFile(dir=path.parent,prefix="pcb-workflow-",suffix=".tmp",delete=False) as handle:
        temp=Path(handle.name);handle.write(raw)
    try:
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)
    return digest_bytes(raw)


def file_key(paths):
    return {str(p.resolve().relative_to(ROOT)):digest_file(p) for p in paths}


def stage_key(snapshot, check, args, files):
    # Include stable project and UUID (not just same-shaped boards), effective
    # input fingerprints and all code actually used. No final native check cached.
    idn=snapshot["identity"]
    return fingerprint({"schema":SCHEMA,"check":check,"uuid":idn["pcb_uuid"],
                        "project":(idn["project"] or {}).get("sha256"),
                        "source_scope":str(Path(idn["source"]).resolve()),"member":idn["pcb_member"],
                        "semantic":{k:v for k,v in snapshot["fingerprints"].items() if k!="variant_geometry"},"parameters":args,"tool_files":file_key(files),
                        "python":sys.version,"shapely":__import__("shapely").__version__})


def checked_cache(path, key):
    try:
        entry=json.loads(path.read_text(encoding="utf-8"))
        if entry.get("schema")!=SCHEMA or entry.get("key")!=key:
            return None
        if entry.get("result_sha256")!=fingerprint(entry["result"]):
            return None
        return entry["result"]
    except (OSError,ValueError,KeyError,TypeError):
        return None


def execute_adapter(snapshot, output, check, parameters, files, run, force=False):
    key=stage_key(snapshot,check,parameters,files)
    path=output/"cache"/f"{check}-{key}.json" if output else None
    previous=checked_cache(path,key) if path and not force else None
    reused=previous is not None
    if reused:
        result=previous
    else:
        result=run()
        if not isinstance(result,dict) or result.get("board_sha256")!=snapshot["identity"]["board_sha256"]:
            raise ValueError(f"{check}: 结果未绑定正在检查的原生 PCB")
        if path:
            write_json(path,{"schema":SCHEMA,"key":key,"result":result,"result_sha256":fingerprint(result)})
    return result, {"cache":"hit" if reused else "executed", "key":key,
                    "artifact":str(path) if path else None,
                    "calculated_board_sha256":result.get("board_sha256"),
                    "current_board_sha256":snapshot["identity"]["board_sha256"],
                    "semantic_screen_only":True}


def compact_coverage(row, count_keys):
    reduced={k:row.get(k) for k in count_keys}
    unknown=row.get("unknown",[])
    if isinstance(unknown,(list,dict)):
        reduced["unknown_examples"]=unknown[:3] if isinstance(unknown,list) else list(unknown.items())[:3]
        reduced["examples_scope"]="最多三个诊断例，完整清单见 artifact；未指定 workspace 时直接运行 native_board.py"
    return reduced


def run_specialists(p, snap, docs, output, args):
    from native_board import Board
    native=snap["identity"]
    unit_data=None; unit_sha=None
    if args.unit_evidence:
        raw=args.unit_evidence.read_bytes()
        unit_sha=digest_bytes(raw)
        unit_data=json.loads(raw.decode("utf-8-sig"))
    parameters={"nets":p["nets"],"unit_evidence_sha256":unit_sha}
    if unit_sha:
        # A calibrated probe is bound to the exact board, not merely equal geometry.
        parameters["unit_evidence_board_sha256"]=native["board_sha256"]
    board=None
    def get_board():
        nonlocal board
        if board is None:
            board=Board(Path(native["source"]), native["pcb_uuid"],
                        rule_unit_evidence=unit_data, parsed=(docs,native["board_sha256"]))
        return board
    exec_count=0; reuse_count=0
    checks=p["checks"]
    tools=[Path(__file__),ROOT/"simulation"/"native_dc.py",ROOT/"review"/"native_board.py",
           ROOT/"review"/"native_rule_evidence.py"]
    if "native_pin_coverage" in checks or "effective_rules" in checks:
        try:
            result,receipt=execute_adapter(snap,output,"native_rule_pad_audit",parameters,tools,
                                           lambda:get_board().audit(nets=p["nets"] or None),args.force)
            pc=result["pad_coverage"];rc=result["rule_coverage"]
            if "native_pin_coverage" in checks:
                checks["native_pin_coverage"]={
                    "status":"PASS" if pc.get("complete_contact_scope") is True else "BLOCKED",
                    "scope":"仅已声明焊盘接触定位；不证明完整焊盘几何、铜连通或封装装配",
                    **compact_coverage(pc,("total","supported","unknown_count","complete_contact_scope","full_physical_shape_validated")),
                    **receipt}
            if "effective_rules" in checks:
                checks["effective_rules"]={
                    "status":"PASS" if rc.get("complete_observed_scope") is True else "BLOCKED",
                    "scope":"同版已观测有效规则范围；不等同全板 DRC 或规则调整授权",
                    "rule_fingerprint_sha256":result.get("rule_fingerprint_sha256"),
                    "effective_rule_fingerprint_sha256":result.get("effective_rule_fingerprint_sha256"),
                    **compact_coverage(rc,("total_nets","verified_observed_nets","unknown_count","complete_observed_scope")),
                    **receipt}
            exec_count+=int(receipt["cache"]=="executed");reuse_count+=int(receipt["cache"]=="hit")
        except (OSError,ValueError,TypeError,KeyError,ImportError) as e:
            for key in ("native_pin_coverage","effective_rules"):
                if key in checks:
                    checks[key]={"status":"BLOCKED","reason":str(e)}
    if "local_geometry" in checks:
        try:
            from route_geometry import screen_board
            gfiles=tools+[ROOT/"review"/"route_geometry.py"]
            focused=p["nets"] or [None]
            values=[]
            for net in focused:
                result,receipt=execute_adapter(snap,output,"route_geometry",
                    {"net":net,"width_ratio":1.5},gfiles,
                    lambda:screen_board(get_board(),net=net,width_ratio=1.5),args.force)
                if result.get("status")!="screened_not_drc":
                    raise ValueError("几何筛查未成功")
                values.append({k:result.get(k) for k in
                              ("net","rows","categories","width_context","source_counts","explicit_fills",
                               "pad_support_shapes","pad_nets_total","limits")} | receipt)
                exec_count+=int(receipt["cache"]=="executed");reuse_count+=int(receipt["cache"]=="hit")
            checks["local_geometry"]={"status":"PASS","scope":"几何候选筛查已执行；判定/原生 DRC 未执行",
                                      "design_verdict":"NOT_RUN","reports":values}
        except (OSError,ValueError,TypeError,KeyError,ImportError) as e:
            checks["local_geometry"]={"status":"BLOCKED","reason":str(e)}
    return exec_count,reuse_count


def local_result(snapshot, output, force=False):
    """Actually executes one compact native inventory, not a board-wide verdict."""
    key=stage_key(snapshot,"local_inventory",{},[Path(__file__),ROOT/"simulation"/"native_dc.py"])
    path=output/"cache"/f"local_inventory-{key}.json" if output else None
    result=checked_cache(path,key) if path and not force else None
    reused=result is not None and result.get("check")=="local_inventory"
    if not reused:
        inv=snapshot["screening_inventory"]
        result={"check":"local_inventory","status":"PASS","scope":"记录计数/原生指纹；不是铜连通或规则合格",
                "components":inv.get("COMPONENT",0),"pad_assignments":inv.get("PAD_NET",0),
                "lines":inv.get("LINE",0),"vias":inv.get("VIA",0),"arcs":inv.get("ARC",0),
                "fill":inv.get("FILL",0),"pour":inv.get("POUR",0),"poured":inv.get("POURED",0),
                "rule_scope":snapshot["rule_scope"]}
        if path:
            write_json(path,{"schema":SCHEMA,"key":key,"result":result,"result_sha256":fingerprint(result)})
    return result,{"cache":("hit" if reused else "executed"),
                   "key":key,"artifact":str(path) if path else None,
                   "bound_board_sha256":snapshot["identity"]["board_sha256"]}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source",type=Path)
    parser.add_argument("--board-member")
    parser.add_argument("--project",type=Path)
    parser.add_argument("--project-member")
    parser.add_argument("--uuid",help="原生 PCB UUID；多板必选")
    parser.add_argument("--expect-uuid",help="任务预期 PCB UUID")
    parser.add_argument("--expect-project")
    parser.add_argument("--expect-layers",type=int)
    parser.add_argument("--mode",choices=MODES,default="review")
    parser.add_argument("--topic",choices=TOPICS,action="append",required=True)
    parser.add_argument("--net",action="append",default=[])
    parser.add_argument("--workspace",type=Path,help="独立本地回执/缓存目录；未指定则只读输出")
    parser.add_argument("--force",action="store_true",help="明确重跑时禁止使用局部缓存")
    parser.add_argument("--pretty",action="store_true",help="人工查看时以缩进格式输出；默认紧凑 JSON")
    parser.add_argument("--unit-evidence",type=Path,help="同版实际 UI/原生规则探针，可选；未提交不猜单位")
    args=parser.parse_args(argv)
    try:
        rows,docs,identity=native_source(args.source,args.board_member,args.project,args.project_member,args.uuid)
        snap=snapshot(rows,docs,identity)
        p=plan(snap,args.mode,sorted(set(args.topic)),args.expect_layers,args.expect_project,args.expect_uuid,args.net)
        if p["next"]=="identity_only":
            print(json.dumps(p,ensure_ascii=False,indent=2 if args.pretty else None,separators=None if args.pretty else (",",":")))
            return 2
        output=safe_workspace(args.workspace,args.source) if args.workspace else None
        summary,receipt=local_result(snap,output,args.force)
        p["checks"]["local_inventory"]={**summary,**receipt}
        ran,reused=run_specialists(p,snap,docs,output,args)
        p["required_not_run"]=[key for key,v in p["checks"].items() if v["status"]!="PASS"]
        p["execution"]={"executed":int(receipt["cache"]=="executed")+ran,"reused":int(receipt["cache"]=="hit")+reused}
        if output:
            # Name by complete board and requested checks, never confuse reports.
            name=f"run-{fingerprint([identity['board_sha256'],args.mode,p['topics'],args.net])[:16]}-{time.time_ns()}.json"
            p["run_receipt"]=str(output/name)
            write_json(output/name,p)
        print(json.dumps(p,ensure_ascii=False,indent=2 if args.pretty else None,separators=None if args.pretty else (",",":")))
        return 0  # request packet generated, NOT native board passes!
    except (OSError,ValueError,TypeError,KeyError,RuntimeError) as err:
        print(json.dumps({"status":"BLOCKED","reason":str(err),"scope":"未获得可靠基线"},ensure_ascii=False))
        return 2


if __name__=="__main__":
    raise SystemExit(main())
