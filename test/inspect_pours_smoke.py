"""Smoke-test a solid pour with outline-only geometry and replacement cache snapshots."""
import json
from pathlib import Path
import runpy

tool = runpy.run_path(str(Path(__file__).resolve().parents[1] / "eda/inspect_pours.py"))


def row(kind, key, item, ticket=None):
    header = {"type": kind, "id": key}
    if ticket is not None:
        header["ticket"] = ticket
    body = "" if item is None else json.dumps(item)
    return json.dumps(header) + "||" + body + "|"


def check(entries, style=None):
    definition = {"layerId": 1, "netName": "GND"}
    if style is not None:
        definition["pourType"] = style
    records = [row("DOCHEAD", "d", {"docType": "PCB"}),
               row("LAYER", '["LAYER",1]', {"use": True, "layerId": 1, "layerType": "TOP"}),
               row("POUR", "p", definition), *entries]
    board = tool["inspect_board"]("\n".join(records).encode())
    layer, = board["layer_summary"]
    assert layer["status"] == board["status"]
    report = tool["markdown"]([{"path": "example.epcb2", "boards": [board]}])
    assert tool["STATUS_TEXT"][board["status"]] in report and "待实测" in report
    return board["status"], layer["cached_shapes"], layer["solid_shapes"]


def main():
    outline = {"path": [1, 2, 3], "fill": False}
    solid = dict(outline, fill=True)
    empty = {"pourFill": []}
    assert check([row("POURED", "p", outline)]) == ("paths_without_solid", 1, 0)
    assert check([row("POURED", "p", outline)], ["SOLID", 0]) == ("solid_fill_missing", 1, 0)
    assert tool["path_count"]({"path": [[1, 2, 3], [], [4, 5, 6]]}) == 2
    old = row("POURED", "p", solid, 1)
    cleared = row("POURED", "p", empty, 2)
    assert check([old, cleared]) == check([cleared, old]) == ("missing_cached_fill", 0, 0)
    assert check([old, row("POURED", "p", None, 2)]) == ("missing_cached_fill", 0, 0)
    assert check([row("POURED", "p", solid), row("POURED", "p", empty)]) == (
        "current_fill_unconfirmed", None, None)
    assert check([old, row("POURED", "p", empty, 1)]) == ("current_fill_unconfirmed", None, None)
    # Independent pieces for the same pour survive an update to their sibling.
    part = row("POURED", "piece", dict(solid, targetId="p"), 3)
    assert check([old, part, cleared]) == ("cached_fill_present", 1, 1)
    print("PASS: outline-only, cache replacement, ambiguous revisions and independent pieces")


if __name__ == "__main__":
    main()
