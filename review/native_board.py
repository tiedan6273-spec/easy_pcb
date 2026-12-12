"""Index native PCB pad assignments, embedded footprints and physical copper layers."""
from collections import defaultdict
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "simulation"))
from native_dc import MM_PER_MIL, documents, select_board

COPPER_TYPES = {"TOP", "BOTTOM", "SIGNAL", "POWER", "PLANE"}
CONDUCTORS = {"LINE", "VIA", "ARC", "POLY", "POUR", "POURED", "FILL", "REGION", "PAD"}


class Board:
    def __init__(self, path, uuid=None):
        docs, self.sha = documents(path, {"PCB": None, "FOOTPRINT": {"PAD", "CANVAS"}, "DEVICE": {"META"}})
        rows, self.uuid = select_board(docs["PCB"], uuid)
        self.components = {key: v for kind, key, v in rows if kind == "COMPONENT"}
        attrs = {(v["parentId"], v["key"]): v.get("value") for kind, _, v in rows if kind == "ATTR"}
        self.refs = defaultdict(list)
        self.nets, self.selectors, self.rules = {}, {}, {}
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
                self.selectors[tuple(json.loads(key)[1])] = v.get("ruleKeyValue", {})
            elif kind == "RULE":
                _, rule_type, rule_name = json.loads(key)
                self.rules[rule_type, rule_name] = v
            elif kind == "PAD_NET":
                _, cid, number, *_ = json.loads(key)
                ref = attrs.get((cid, "Designator"))
                net = v.get("padNet")
                if ref and cid in self.components and net:
                    name = f"{ref}/{number}"
                    self.pad_nets[name].add(net)
                    self.net_pins[net].add(name)
            if kind in CONDUCTORS and v.get("netName"):
                self.objects[v["netName"]].append((kind, key, v))
        known = all(layer["order"] is not None for layer in self.layers.values())
        self.order = sorted(self.layers, key=lambda l: self.layers[l]["order"]) if known else []
        for n, layer in enumerate(self.order, 1):
            self.layers[layer]["physical"] = n

    def pin(self, name):
        ref, number = name.rsplit("/", 1)
        ids, nets = self.refs[ref], self.pad_nets[name]
        if len(ids) != 1 or len(nets) != 1:
            raise ValueError(f"位号或焊盘网络缺失、重复或冲突 {name}: {sorted(nets)}")
        cid = ids[0]
        part = self.components[cid]
        fp = self.footprints.get(self.part_fp.get(cid))
        out = {"pin": name, "net": next(iter(nets)), "component_layer_id": part["layerId"]}
        if not fp or len(fp[1][number]) != 1:
            return out
        canvas, pads = fp
        pad = pads[number][0]
        hole = pad.get("hole")
        # Some SMT library pads encode absence of a drill as a zero-size round hole.
        if (pad.get("layerId") in (1, 2) and hole and hole.get("holeType") == "ROUND"
                and hole.get("width") == hole.get("height") == 0):
            hole = None
        geom = pad.get("defaultPad", {})
        through = (pad.get("layerId") == 12 and pad.get("plated") is True and hole
                   and hole.get("holeType") == "ROUND" and hole.get("width", 0) > 0
                   and hole.get("height") == hole["width"] and not pad.get("specialPad")
                   and not pad.get("unusedInnerLayers") and geom.get("padType") == "ELLIPSE"
                   and geom.get("height") == geom.get("width"))
        if part["layerId"] not in (1, 2) or not (through or (pad.get("layerId") in (1, 2) and not hole)):
            return out
        dx = pad["centerX"] - canvas.get("originX", 0)
        dy = pad["centerY"] - canvas.get("originY", 0)
        if part["layerId"] == 2:
            dy = -dy
        a = math.radians(part.get("angle", 0))
        out["xy_mil"] = [part["x"] + dx*math.cos(a) - dy*math.sin(a),
                         part["y"] + dx*math.sin(a) + dy*math.cos(a)]
        if through:
            out["plated_hole_radius_mil"] = hole["width"] / 2
            out["contact_layer_ids"] = sorted(self.layers)
        else:
            out["layer_id"] = pad["layerId"] if part["layerId"] == 1 else 3 - pad["layerId"]
        if geom.get("padType") in ("RECT", "ELLIPSE", "OVAL") and not pad.get("specialPad"):
            shift = math.hypot(pad.get("padOffsetX") or 0, pad.get("padOffsetY") or 0)
            out["inscribed_radius_mil"] = max(0, min(geom["width"], geom["height"])/2 - shift)
        return out

    def rule(self, net):
        props = self.nets.get(net, {})
        pair, group = props.get("differentialName"), props.get("netType")
        evidence = {}
        for kind, key in (("NET_CLASS", group), ("DIFF_PAIR", pair), ("NET", net)):
            if key:
                evidence[kind] = self.selectors.get((kind, key), {})
        kind = "DIFFER_ENTAIL" if pair else "TRACK"
        explicit = {rules[kind] for rules in evidence.values() if rules.get(kind)}
        defaults = [name for (t,name),v in self.rules.items() if t == kind and v.get("ruleState") == "DEFAULT"]
        chosen = next(iter(explicit)) if len(explicit)==1 else None
        if not explicit and len(defaults)==1:
            chosen = defaults[0]
        context = self.rules.get((kind,chosen), {}).get("ruleContext", {})
        table = context.get("stroWidth" if pair else "track", {})
        scale = {"mm": 1, "mil": MM_PER_MIL}.get(context.get("unit"))
        widths = {}
        if scale and table.get("isOpen"):
            for row in table.get("content", []):
                widths[row["layerId"]] = {key: row[key]*scale for key in ("stroMin","stroDef","stroMax") if key in row}
        return {"net_class": group, "pair": pair, "polarity": ("P" if props.get("isPositiveNet") else "N") if pair else None,
                "equal_length_group": props.get("equalLengthGroupName"), "selectors": evidence, "width_rule": chosen,
                "conflicting_rules": sorted(explicit) if len(explicit)>1 else [], "width_by_layer_mm": widths,
                "pair_skew_max_mm": context["differPairLenTolerMax"]*scale if pair and scale and "differPairLenTolerMax" in context else None}

    def neighbours(self, layer):
        if layer not in self.order:
            return []
        i = self.order.index(layer)
        return [self.layers[self.order[j]]["name"] for j in (i-1, i+1) if 0 <= j < len(self.order)]
