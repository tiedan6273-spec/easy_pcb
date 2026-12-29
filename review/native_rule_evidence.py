"""Read-only native rule and endpoint checks; format and geometry are not DRC evidence."""
import hashlib
import json
import math

MM_PER_MIL = 0.0254
RULE_DOC = "https://prodocs.lceda.cn/cn/format/schemas/t-rule-context/"
SELECTOR_DOC = "https://prodocs.easyeda.com/en/api/guide/cli.html"
WIDTH_FIELDS = ("stroMin", "stroDef", "stroMax")
RULE_TYPES = {"TRACK": "track", "DIFFER_ENTAIL": "stroWidth"}
ACTIVE = ("DEFAULT", "NORMAL", 0, 1)
DEFAULT = ("DEFAULT", 1)


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def canonical_hash(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def row_values(row):
    values = {k: row.get(k) for k in WIDTH_FIELDS}
    if not all(finite(v) and v > 0 for v in values.values()):
        return None
    if not values["stroMin"] <= values["stroDef"] <= values["stroMax"]:
        return None
    return values


def width_rows(rule, kind):
    rows = rule.get("ruleContext", {}).get(RULE_TYPES[kind], {}).get("content", [])
    mapping, invalid = {}, set()
    for row in rows:
        lid = row.get("layerId")
        if type(lid) is not int or lid in mapping or lid in invalid or row_values(row) is None:
            invalid.add(lid)
            mapping.pop(lid, None)
        else:
            mapping[lid] = row_values(row)
    return mapping, invalid


def load_unit_evidence(board, evidence):
    """Accept independently read same-snapshot minimum/default/maximum width examples only.
    A display unit cannot identify stored rule units. Evidence must bind to a saved PCB
    and explicitly cover a rule/layer row. No cross-version propagation.
    """
    if evidence is None:
        return {}, {}
    if (not isinstance(evidence, dict) or evidence.get("board_sha256") != board.sha
            or evidence.get("board_uuid") != board.uuid or not evidence.get("source")
            or not evidence.get("editor_version")):
        raise ValueError("规则单位证据须绑定同版 PCB SHA/UUID、原生编辑器版本及只读来源")
    probes = evidence.get("probes")
    if not isinstance(probes, list) or not probes:
        raise ValueError("规则单位证据缺少 probes")
    scales, tolerances = {}, {}
    for probe in probes:
        kind, name, lid = probe.get("rule_type"), probe.get("rule_name"), probe.get("layer_id")
        key = (kind, name, lid)
        if key in scales or kind not in RULE_TYPES or (kind, name) not in board.rules:
            raise ValueError(f"未知/重复规则校准探针 {key}")
        raw, invalid = width_rows(board.rules[kind, name], kind)
        vals = raw.get(lid)
        actual = probe.get("editor_widths_mm")
        if lid in invalid or not vals or not isinstance(actual, dict) or set(actual) != set(WIDTH_FIELDS):
            raise ValueError(f"校准必须对应原生规则的实际层及三项线宽 {key}")
        if len(set(vals.values())) < 2 or not all(finite(v) and v > 0 for v in actual.values()):
            raise ValueError(f"校准探针不足或单位无效 {key}")
        # UI values can be rounded. A failed check is unknown, never an inferred fallback.
        matches = [scale for scale in (MM_PER_MIL, 10*MM_PER_MIL, 1.)
                   if all(math.isclose(actual[k], vals[k]*scale, rel_tol=1e-5, abs_tol=.001)
                          for k in WIDTH_FIELDS)]
        if len(matches) != 1:
            raise ValueError(f"规则原值与原生毫米读回无法唯一对应 {key}")
        scales[key] = matches[0]
        if "editor_pair_skew_mm" in probe:
            ctx = board.rules[kind, name].get("ruleContext", {})
            raw_tol = ctx.get("differPairLenTolerMax")
            measured = probe["editor_pair_skew_mm"]
            dim = ctx.get("toleranceUnit", ctx.get("unit"))
            if (kind != "DIFFER_ENTAIL" or dim not in ("mil", "mm", "inch", "in")
                    or not finite(raw_tol) or raw_tol < 0 or not finite(measured) or measured < 0
                    or not math.isclose(measured, raw_tol*matches[0], rel_tol=1e-5, abs_tol=.001)):
                raise ValueError(f"差分公差量纲/读回不匹配 {key}")
            tolerances[key] = raw_tol * matches[0]
    return scales, tolerances


def select_rule(board, net, kind, layer):
    props = board.nets.get(net, {})
    known = {"NET": net, "NET_CLASS": props.get("netType"), "DIFF_PAIR": props.get("differentialName"),
             "EQ_LEN_GRP": props.get("equalLengthGroupName"), "LAYER": layer}
    candidates, unknown = [], []
    for selector, values in board.selectors.items():
        name = values.get(kind)
        if not name:
            continue
        if len(selector) != 2 or selector[0] not in known:
            # Component/region/compound selectors need actual object position. Do not
            # guess whether an applicable higher-priority override can be ignored.
            unknown.append(str(selector))
            continue
        if known[selector[0]] is None or selector[1] != known[selector[0]]:
            continue
        order = board.selector_records.get(selector, {}).get("ruleOrder")
        if type(order) is not int or order < 0:
            unknown.append(str(selector))
        else:
            candidates.append((order, name, str(selector)))
    if unknown:
        return None, ["unresolved_selector:" + s for s in unknown], candidates
    if candidates:
        names = sorted({v for order, v, _ in candidates if order == min(c[0] for c in candidates)})
        if len(names) != 1:
            return None, ["equal_priority_conflict:" + ",".join(names)], candidates
        chosen = names[0]
    else:
        defaults = [name for (t, name), rule in board.rules.items()
                    if t == kind and rule.get("ruleState") in DEFAULT]
        if len(defaults) != 1:
            return None, ["default_missing_or_ambiguous"], candidates
        chosen = defaults[0]
    selected = board.rules.get((kind, chosen))
    if not selected or selected.get("ruleState") not in ACTIVE:
        return None, ["selected_rule_missing_or_disabled:" + chosen], candidates
    return chosen, [], candidates
