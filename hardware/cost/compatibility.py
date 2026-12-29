"""Offline, fail-closed triage of a reviewed pair of BOM candidates. No EDA or I/O."""
from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
import re

AREAS = frozenset("footprint pinout operating performance temperature application reliability qualification".split())
ECO = {"footprint", "pinout", "application"}
CATEGORIES = {"resistor", "capacitor", "indicator", "connector", "logic", "sensor", "mcu",
              "memory", "power", "protection", "battery", "isolation", "rf", "safety", "other"}
# Minimum named profiles: category headings alone do not cover component-defining ratings.
LOW = {"resistor", "capacitor"}
PROFILE = {
    "resistor": {
        "resistance_ohm": ("performance","exact_num","ohm"),
        "tolerance_pct": ("performance","max","%"),
        "derated_power_w": ("operating","min","W"),
        "working_voltage_v": ("operating","min","V"),
        "tcr_abs_ppm_k": ("performance","max","ppm/K"),
        "load_life_drift_pct": ("reliability","max","%")
    },
    "capacitor": {
        "capacitance_nom_uf": ("performance","exact_num","uF"),
        "tolerance_pct": ("performance","max","%"),
        "working_voltage_v": ("operating","min","V"),
        "worst_case_cap_uf": ("performance","min","uF"),
        "dielectric": ("application","eq","type"),
        "life_drift_pct": ("reliability","max","%")
    }
}
TAGS = {"ordinary", "power", "protection", "battery", "isolation", "rf", "safety",
        "precision", "thermal", "firmware", "calibration", "other"}
BAD_TEXT = {"na", "n/a", "unknown", "tbd", "none", "?", "-", "未知", "待核", "待定"}
LOC = re.compile(r"(?i)(?:\b(?:pp?\.?\s*|pages?\s*)\d|[页表图节]\s*\d|\d+\s*页|§\s*\d|(?:section|table|fig(?:ure)?\.?)\s*\d|\b\d+\.\d+\b)")
DISTRIBUTORS = {"lcsc.com", "szlcsc.com", "jlcpcb.com", "jlcpcb.cn", "digikey.com", "mouser.com"}

def _s(x):
    return isinstance(x, str) and bool(x.strip()) and x.strip().lower() not in BAD_TEXT

def _num(x):
    if isinstance(x, bool) or not isinstance(x, (int, float, str, Decimal)):
        raise ValueError("not a number")
    n = Decimal(str(x))
    if not n.is_finite():
        raise ValueError("not finite")
    return n

def _doc(d, mpn, manufacturer):
    if not isinstance(d, dict) or not all(_s(d.get(k)) for k in
            ("manufacturer", "mpn", "title", "version", "url", "official_host", "verified_on")):
        return False
    if d["manufacturer"] != manufacturer or d["mpn"] != mpn or d.get("verified") is not True:
        return False
    if d.get("source_type") != "manufacturer_datasheet":
        return False
    try:
        u = urlsplit(d["url"])
        host = (u.hostname or "").lower().strip(".")
        official = d["official_host"].lower().strip(".")
        date.fromisoformat(d["verified_on"])
    except (TypeError, ValueError):
        return False
    return (u.scheme == "https" and not u.username and not u.password and "." in official
            and not official.endswith((".test", ".invalid", ".localhost", ".example"))
            and (host == official or host.endswith("." + official))
            and not any(host == h or host.endswith("." + h) for h in DISTRIBUTORS))

def _cmp(op, v, target):
    if op == "exact_num":
        return _num(v) == _num(target)
    if op in {"min", "max"}:
        return _num(v) >= _num(target) if op == "min" else _num(v) <= _num(target)
    if op == "covers":
        if not all(isinstance(t, list) and len(t) == 2 for t in (v, target)):
            raise ValueError("two-element range required")
        a,b = map(_num, v)
        c,d = map(_num, target)
        if a > b or c > d:
            raise ValueError("reversed range")
        return a <= c and d <= b
    if op == "pins":
        if not all(isinstance(t, dict) and t and all(_s(k) and _s(n) for k,n in t.items()) for t in (v,target)):
            raise ValueError("explicit pad-to-function map required")
        return v == target
    if op == "eq":
        if not _s(v) or not _s(target):
            raise ValueError("nonempty normalized strings required")
        return v == target
    raise ValueError("unsupported operator")

def assess_candidate(requirements, candidate):
    """PASS is a shortlist verdict only. Datasheet provenance/actual conditions must be reviewed upstream."""
    r = requirements if isinstance(requirements, dict) else {}
    c = candidate if isinstance(candidate, dict) else {}
    gaps, hard, eco, review, ev = [], [], [], [], []
    rd, cd = r.get("datasheet"), c.get("datasheet")
    docs_ok = True
    for label, d, mpn, mfr in (("original", rd, r.get("original_mpn"), r.get("manufacturer")),
                                ("candidate", cd, c.get("mpn"), c.get("manufacturer"))):
        if not _doc(d, mpn, mfr):
            gaps.append(label + ": verified manufacturer datasheet, exact MPN, revision/date or official host missing")
            docs_ok = False
    for k in ("schematic_ref", "design_conditions"):
        if not _s(r.get(k)):
            gaps.append(k + ": missing actual design evidence")
    cat, risk, tags = r.get("category"), r.get("risk"), r.get("use_tags")
    cat = cat if isinstance(cat, str) else ""
    risk = risk if isinstance(risk, str) else ""
    if cat not in CATEGORIES or risk not in {"low", "medium", "high"}:
        gaps.append("missing known category and risk")
    if not isinstance(tags, list) or not tags or not all(isinstance(t,str) and t in TAGS for t in tags):
        gaps.append("use_tags: explicit intended roles required")
        tags = []
    if "ordinary" in tags and len(set(tags)) != 1:
        gaps.append("use_tags: ordinary conflicts with additional roles")
    if risk != "low" or cat not in LOW or set(tags) - {"ordinary"}:
        review.append("critical or non-routine use: engineering review and relevant board verification required")
    rows = r.get("checks")
    if not isinstance(rows, list) or not rows:
        gaps.append("requirements.checks missing")
        rows = []
    provided = c.get("checks")
    provided = provided if isinstance(provided, dict) else {}
    seen, areas, named = set(), set(), set()
    for row in rows:
        if not isinstance(row, dict) or not _s(row.get("key")) or not _s(row.get("area")):
            gaps.append("malformed check")
            continue
        key, area = row["key"], row["area"]
        if key in seen or area not in AREAS:
            gaps.append(key + ": duplicate key or unknown area")
            continue
        seen.add(key); areas.add(area)
        o = provided.get(key)
        if not isinstance(o,dict) or not all(
                _s(q.get("locator")) and LOC.search(q["locator"]) for q in (row, o)):
            gaps.append(key + ": missing original/candidate page, table, figure or section")
            continue
        if not _s(row.get("condition")) or not _s(o.get("conditions")) or o.get("condition_match") is not True:
            gaps.append(key + ": missing reviewed design/test condition applicability")
            continue
        if not _s(row.get("unit")) or row["unit"] != o.get("unit"):
            gaps.append(key + ": unit mismatch; normalize explicitly")
            continue
        op = row.get("op")
        if (not isinstance(op,str) or (area == "pinout" and op != "pins")
                or (area in {"operating", "temperature", "performance"} and op not in {"min", "max", "exact_num", "covers"})):
            gaps.append(key + ": unsupported comparison or missing complete pin map")
            continue
        if key in PROFILE.get(cat, {}):
            if (area, op, row["unit"]) != PROFILE[cat][key]:
                gaps.append(key + ": category parameter semantics or unit mismatch")
                continue
            named.add(key)
        basis = o.get("basis")
        allowed = {"guaranteed", "recommended"} if area in {"operating","temperature","performance"} else {"guaranteed","recommended","specified"}
        if not isinstance(basis,str) or basis not in allowed:
            gaps.append(key + ": typical/absolute-maximum/unsupported data cannot prove compliance")
            continue
        try:
            good = _cmp(op, o.get("value"), row.get("target"))
        except (TypeError, ValueError, InvalidOperation):
            gaps.append(key + ": invalid value or comparison")
            continue
        ev.append({"key":key, "area":area, "original_locator":row["locator"], "candidate_locator":o["locator"],
                   "target":row["target"], "candidate_value":o["value"], "unit":row["unit"],
                   "design_condition":row["condition"], "datasheet_condition":o["conditions"], "meets":good})
        if not good and docs_ok:
            (eco if area in ECO else hard).append(key + ": requirement not met")
    for missing in sorted(set(PROFILE.get(cat, {})) - named):
        gaps.append("missing required category parameter: " + missing)
    for missing in sorted(AREAS - areas):
        gaps.append("missing area: " + missing)
    if hard:
        status, cls = "FAIL", "INCOMPATIBLE"
    elif eco:
        status, cls = "BLOCKED", "ECO_REQUIRED"
    elif gaps:
        status, cls = "BLOCKED", "INSUFFICIENT_EVIDENCE"
    elif review:
        status, cls = "BLOCKED", "REVIEW_REQUIRED"
    else:
        status, cls = "PASS", "DIRECT_CANDIDATE"
    return {"status":status, "classification":cls, "reasons":hard + eco + gaps + review,
            "evidence":ev, "automatic_replacement":False}
