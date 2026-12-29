"""Index native PCB pad assignments, embedded footprints and physical copper layers."""
from collections import defaultdict
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "simulation"))
from native_dc import MM_PER_MIL, documents, select_board
from native_rule_evidence import (RULE_DOC, canonical_hash, finite, load_unit_evidence, select_rule, width_rows)


def freeze(value):
    """Hash nested selector operands without pretending to evaluate them."""
    return tuple(freeze(v) for v in value) if isinstance(value, list) else value

COPPER_TYPES = {"TOP", "BOTTOM", "SIGNAL", "POWER", "PLANE"}
CONDUCTORS = {"LINE", "VIA", "ARC", "POLY", "POUR", "POURED", "FILL", "REGION", "PAD"}


class Board:
    def __init__(self, path, uuid=None, rule_unit_evidence=None, *, parsed=None):
        docs, self.sha = parsed if parsed is not None else documents(path, {"PCB": None, "FOOTPRINT": {"PAD", "CANVAS"}, "DEVICE": {"META"}})
        rows, self.uuid = select_board(docs["PCB"], uuid)
        self.components = {key: v for kind, key, v in rows if kind == "COMPONENT"}
        attrs = {(v["parentId"], v["key"]): v.get("value") for kind, _, v in rows if kind == "ATTR"}
        self.refs = defaultdict(list)
        self.nets, self.selectors, self.rules = {}, {}, {}
        self.selector_records, self.pad_assignments = {}, []
        self.rule_records = [(kind,key,v) for kind,key,v in rows if kind in {"RULE","RULE_SELECTOR","RULE_TEMPLATE"}]
        self.net_pins, self.pad_nets, self.objects = defaultdict(set), defaultdict(set), defaultdict(list)
        self.footprints = {}
        for uid, records in docs["FOOTPRINT"].items():
            canvas = next((v for k, _, v in records if k == "CANVAS"), {})
            by_number = defaultdict(list)
            for k, _, v in records:
                if k == "PAD":
                    by_number[str(v["num"])].append(v)
            self.footprints[uid] = (canvas, by_number)
        self.part_fp = {}
        device_fp = {uid: (v.get("attributes") or {}).get("Footprint") for uid, entries in docs["DEVICE"].items()
                     for kind, _, v in entries if kind == "META"}
        for cid in self.components:
            ref = attrs.get((cid, "Designator"))
            if ref:
                self.refs[ref].append(cid)
                self.part_fp[cid] = attrs.get((cid, "Footprint")) or device_fp.get(attrs.get((cid, "Device")))
        phys = {json.loads(i)[1]: v for k, i, v in rows if k == "LAYER_PHYS"}
        self.physical = phys
        self.layers = {}
        for kind, key, v in rows:
            if kind == "LAYER" and v.get("use") and v["layerType"] in COPPER_TYPES:
                layer = v["layerId"]
                record = phys.get(layer, {})
                self.layers[layer] = {"id": layer, "name": v["layerName"], "type": v["layerType"],
                                      "order": record.get("zIndex"), "copper_um": None}
                if record.get("thickness", 0) > 0:
                    self.layers[layer]["copper_um"] = record["thickness"] * MM_PER_MIL * 1000
            elif kind == "NET":
                self.nets[json.loads(key)[1]] = v
            elif kind == "RULE_SELECTOR":
                selector = freeze(json.loads(key)[1])
                if selector in self.selectors:
                    raise ValueError(f"重复原生规则选择器 {selector}")
                self.selectors[selector] = v.get("ruleKeyValue", {})
                self.selector_records[selector] = v
            elif kind == "RULE":
                _, rule_type, rule_name = json.loads(key)
                self.rules[rule_type, rule_name] = v
            elif kind == "PAD_NET":
                _, cid, number, *_ = json.loads(key)
                ref = attrs.get((cid, "Designator"))
                net = v.get("padNet")
                name = f"{ref}/{number}" if ref and cid in self.components else None
                self.pad_assignments.append({"pin": name, "net":net, "component_id":cid,
                                             "pad_number":number, "native_assignment_id":key,
                                             "pin_status":"unresolved_component_identity" if name is None else "assigned"})
                if name and net:
                    self.pad_nets[name].add(net)
                    self.net_pins[net].add(name)
            if kind in CONDUCTORS and v.get("netName"):
                self.objects[v["netName"]].append((kind, key, v))
        known = all(layer["order"] is not None for layer in self.layers.values())
        self.order = sorted(self.layers, key=lambda l: self.layers[l]["order"]) if known else []
        for n, layer in enumerate(self.order, 1):
            self.layers[layer]["physical"] = n
        self.unit_evidence = rule_unit_evidence
        self.rule_unit_scales, self.rule_tolerances = load_unit_evidence(self, rule_unit_evidence)

    def pin(self, name):
        ref, number = name.rsplit("/", 1)
        ids, nets = self.refs[ref], self.pad_nets[name]
        if len(ids) != 1 or len(nets) != 1:
            raise ValueError(f"位号或焊盘网络缺失、重复或冲突 {name}: {sorted(nets)}")
        cid = ids[0]
        part = self.components[cid]
        fp = self.footprints.get(self.part_fp.get(cid))
        out = {"pin": name, "net": next(iter(nets)), "component_layer_id": part["layerId"],
               "contact_model_supported": False, "pin_status": "unknown", "physical_pad_centres_mil": []}
        if not fp:
            out["pin_status"] = "missing_footprint"
            return out
        canvas, pads = fp
        actual_pads = pads.get(number, [])
        if not actual_pads:
            out["pin_status"] = "missing_pin_in_footprint"
            return out
        # Preserve physical multiplicity. Centres are anchor coordinates, not exact pad
        # outlines. Multi-pad pins are *not* reduced to the first centre.
        def position(pad):
            values = [pad.get("centerX"), pad.get("centerY"), canvas.get("originX", 0),
                      canvas.get("originY", 0), part.get("x"), part.get("y"), part.get("angle", 0)]
            if part.get("layerId") not in (1, 2) or not all(finite(v) for v in values):
                return None
            dx, dy = values[0]-values[2], values[1]-values[3]
            if part["layerId"] == 2:
                dy = -dy
            a = math.radians(values[6])
            return [values[4]+dx*math.cos(a)-dy*math.sin(a),
                    values[5]+dx*math.sin(a)+dy*math.cos(a)]
        out["physical_pad_centres_mil"] = [position(p) for p in actual_pads]
        out["physical_pad_count"] = len(actual_pads)
        if any(p is None for p in out["physical_pad_centres_mil"]):
            out["pin_status"] = "unknown_transform"
            return out
        if len(actual_pads) != 1:
            out["pin_status"] = "multiple_physical_pads_for_pin"
            return out
        pad = actual_pads[0]
        hole = pad.get("hole")
        # Some SMT library pads encode absence of a drill as a zero-size round hole.
        if (pad.get("layerId") in (1, 2) and hole and hole.get("holeType") == "ROUND"
                and hole.get("width") == hole.get("height") == 0):
            hole = None
        geom = pad.get("defaultPad") or {}
        through = (pad.get("layerId") == 12 and pad.get("plated") is True and hole
                   and hole.get("holeType") == "ROUND" and finite(hole.get("width")) and hole["width"] > 0
                   and hole.get("height") == hole["width"] and not pad.get("specialPad")
                   and not pad.get("unusedInnerLayers") and geom.get("padType") == "ELLIPSE"
                   and geom.get("height") == geom.get("width"))
        smt = pad.get("layerId") in (1, 2) and not hole and not pad.get("specialPad")
        if not (through or smt):
            out["pin_status"] = "unsupported_through_hole_or_special_shape"
            return out
        if geom.get("padType") not in ("RECT", "ELLIPSE", "OVAL") or not all(
                finite(geom.get(k)) and geom[k] > 0 for k in ("width","height")):
            out["pin_status"] = "unsupported_pad_copper_shape"
            return out
        offsets = [pad.get(k) if pad.get(k) is not None else 0 for k in ("padOffsetX","padOffsetY")]
        if not all(finite(v) for v in offsets):
            out["pin_status"] = "unsupported_pad_offset"
            return out
        radius = min(geom["width"], geom["height"])/2-math.hypot(*offsets)
        if radius <= 0 or (through and radius <= hole["width"]/2):
            out["pin_status"] = "unsupported_or_nonpositive_contact_radius"
            return out
        out.update(xy_mil=out["physical_pad_centres_mil"][0], inscribed_radius_mil=radius,
                   contact_model_supported=True, pin_status="supported_conservative_contact")
        if through:
            out["plated_hole_radius_mil"] = hole["width"] / 2
            out["contact_layer_ids"] = sorted(self.layers)
        else:
            out["layer_id"] = pad["layerId"] if part["layerId"] == 1 else 3 - pad["layerId"]
        return out

    def rule(self, net):
        props = self.nets.get(net, {})
        pair, group = props.get("differentialName"), props.get("netType")
        evidence = {}
        for kind, key in (("NET_CLASS", group), ("DIFF_PAIR", pair), ("NET", net)):
            if key:
                evidence[kind] = self.selectors.get((kind, key), {})
        kind = "DIFFER_ENTAIL" if pair else "TRACK"
        widths, layer_status = {}, {}
        for layer in sorted(self.layers):
            selected, reasons, candidates = select_rule(self, net, kind, layer)
            record = {"rule": selected, "candidates": candidates, "status": "unknown", "reasons": reasons}
            if selected is not None:
                raw_rule = self.rules[kind, selected]
                raw_rows, invalid = width_rows(raw_rule, kind)
                context = raw_rule.get("ruleContext", {})
                key = (kind, selected, layer)
                raw = raw_rows.get(layer)
                scale = self.rule_unit_scales.get(key)
                record.update(raw_widths=raw, display_unit=context.get("unit"),
                              raw_available_layer_ids=sorted(raw_rows))
                if raw is None or layer in invalid:
                    record["reasons"].append("layer_table_missing_or_invalid_no_inferred_fallback")
                elif scale is None:
                    record["reasons"].append("native_unit_readback_required")
                    # Official schema currently describes internal 10mil values, while
                    # source-generating tools may produce another representation. Show
                    # source evidence, not a routing constraint until editor readback.
                    record["documented_internal_10mil_widths_mm"] = {k:v*.254 for k,v in raw.items()}
                    record["mil_interpretation_widths_mm"] = {k:v*MM_PER_MIL for k,v in raw.items()}
                else:
                    record.update(status="verified_width", scale_mm_per_raw_unit=scale)
                    widths[layer] = {k:v*scale for k,v in raw.items()}
            layer_status[layer] = record
        chosen_names = {item["rule"] for item in layer_status.values() if item["rule"]}
        chosen = next(iter(chosen_names)) if len(chosen_names) == 1 else None
        # The observed layer subset is useful for existing copper; never imply all
        # potential new layers are supported.
        observed = sorted({v.get("layerId") for typ, _, v in self.objects.get(net, [])
                           if typ in ("LINE", "ARC") and type(v.get("layerId")) is int})
        missing = sorted(set(observed) - set(widths))
        if net not in self.nets:
            status = "unknown_net"
            widths, missing = {}, observed
        elif missing:
            status = "blocked"
        elif not observed:
            status = "no_observed_track"
        else:
            status = "verified_observed_widths"
        observed_skew = [self.rule_tolerances.get((kind, layer_status[l]["rule"], l))
                         for l in observed if l in layer_status]
        skew_value = (observed_skew[0] if pair and not missing and observed_skew and None not in observed_skew
                      and all(x == observed_skew[0] for x in observed_skew)
                      else None)
        return {"net_class": group, "pair": pair, "polarity": ("P" if props.get("isPositiveNet") else "N") if pair else None,
                "equal_length_group": props.get("equalLengthGroupName"), "selectors": evidence, "width_rule": chosen,
                "conflicting_rules": sorted(chosen_names) if len(chosen_names)>1 else [],
                "width_by_layer_mm": widths, "pair_skew_max_mm": skew_value,
                "rule_status": status, "observed_track_layer_ids": observed,
                "unverified_observed_layer_ids": missing,
                "layer_rule_evidence": layer_status, "rule_unit_source": RULE_DOC,
                "covers_all_enabled_layers": set(widths) == set(self.layers)}

    def audit(self, nets=None):
        requested = sorted(set(nets)) if nets is not None else sorted(n for n in self.nets if n)
        if not requested:
            raise ValueError("规则和焊盘验收至少选择一个非空网")
        if any(not isinstance(net,str) or not net for net in requested):
            raise ValueError("网名无效")
        wanted = set(requested)
        pins, unknown, contact = [], [], 0
        anonymous = []
        for assignment in self.pad_assignments:
            if assignment["net"] and (nets is None or assignment["net"] in wanted) and not assignment["pin"]:
                anonymous.append(assignment)
        for name, pin_nets in sorted(self.pad_nets.items()):
            if nets is not None and not (wanted & pin_nets):
                continue
            try:
                pin = self.pin(name)
            except ValueError as exc:
                pin = {"pin": name, "net_candidates": sorted(pin_nets), "pin_status": "ambiguous_identity",
                       "contact_model_supported": False, "reason": str(exc)}
            pins.append(pin)
            if pin.get("contact_model_supported"):
                contact += 1
            else:
                unknown.append(pin)
        unknown.extend(anonymous)
        rules = {net: self.rule(net) for net in requested}
        rule_unknown = {n: {"status":r["rule_status"], "layers":r["unverified_observed_layer_ids"]}
                        for n,r in rules.items() if r["rule_status"] in ("blocked","unknown_net")}
        rule_observed_count = sum(r["rule_status"] == "verified_observed_widths" for r in rules.values())
        pad_count = len(pins) + len(anonymous)
        raw_records = [(kind,key,value) for kind,key,value in self.rule_records]
        raw_hash = canonical_hash(sorted(raw_records, key=lambda x:(x[0],x[1])))
        effective_hash = canonical_hash({"nets":rules,"enabled_layers":self.layers,
                                         "rules":raw_hash,"unit_evidence":self.unit_evidence})
        # An electrical endpoint contact model is not an all-pad polygon/annulus,
        # solder mask, drill or assembly proof. Unassigned objects require their
        # own physical shape inventory, including non-net pads.
        return {"board_sha256": self.sha, "board_uuid": self.uuid,
                "enabled_layer_ids": self.order or sorted(self.layers),
                "scope_nets": requested, "scope_all_nets":nets is None,
                "raw_rule_records": sorted(raw_records,key=lambda x:(x[0],x[1])),
                "raw_rule_records_scope":"原始规则、选择器、模板；未解析条目不证明有效或 DRC",
                "rule_fingerprint_sha256":raw_hash,
                "effective_rule_fingerprint_sha256":effective_hash,
                "unit_evidence_provided":bool(self.unit_evidence),
                "pad_coverage":{"scope":"assigned named electrical endpoints; not full pad outlines, openings or drills",
                    "total":pad_count,"supported":contact,"unknown_count":len(unknown),
                    "unassigned_pad_net_rows":sum(not x["net"] for x in self.pad_assignments),
                    "unknown":unknown,"complete_contact_scope":bool(pad_count) and not unknown,
                    "full_physical_shape_validated":False},
                "rule_coverage":{"scope":"observed LINE/ARC widths only; not clearance, via, current or full DRC",
                    "total_nets":len(rules),"verified_observed_nets":rule_observed_count,
                    "unknown_count":len(rule_unknown),"unknown":rule_unknown,
                    "complete_observed_scope":bool(rule_observed_count) and not rule_unknown,
                    "nets":rules},
                "ready_for_rule_pad_scope":bool(pad_count and rule_observed_count) and not unknown and not rule_unknown}

    def neighbours(self, layer):
        if layer not in self.order:
            return []
        i = self.order.index(layer)
        return [self.layers[self.order[j]]["name"] for j in (i-1, i+1) if 0 <= j < len(self.order)]

def main():
    import argparse
    cli = argparse.ArgumentParser(description="原生规则单位校准和电气焊盘覆盖审计；不写 PCB")
    cli.add_argument("board", type=Path)
    cli.add_argument("--board-uuid")
    cli.add_argument("--nets", help="JSON 非空网名数组；不指定为全板")
    cli.add_argument("--unit-evidence", type=Path)
    cli.add_argument("--out", type=Path)
    cli.add_argument("--require-ready", action="store_true",
                     help="审计未满足所选电气焊盘/已布层线宽时退出码 2，仍保留诊断")
    args = cli.parse_args()
    evidence = json.loads(args.unit_evidence.read_text(encoding="utf-8-sig")) if args.unit_evidence else None
    nets = json.loads(args.nets) if args.nets is not None else None
    if nets is not None and (not isinstance(nets, list) or not all(isinstance(n,str) and n for n in nets)):
        cli.error("--nets 需要 JSON 网名数组")
    result = Board(args.board, args.board_uuid, evidence).audit(nets)
    content = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
    if args.out:
        if args.out.suffix.lower() != ".json":
            cli.error("只允许新 JSON 输出文件")
        with args.out.open("x",encoding="utf-8") as f:
            f.write(content+"\n")
    else:
        print(content)
    if args.require_ready and not result["ready_for_rule_pad_scope"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
