"""Small positive/negative smoke for native track geometry and pin comparison."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "review"))
from track_contacts import contacts, read_tracks


def native_record(header, data):
    return json.dumps(header) + "||" + json.dumps(data) + "|\n"


def main():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        path = folder / "fixture.epcb2"
        records = native_record({"type": "DOCHEAD"}, {"docType": "PCB", "uuid": "sample"})
        for key, start, end, layer in (("a", 0, 100, 1), ("b", 106.77, 190, 1),
                                        ("c", 190, 220, 1), ("d", 205, 217, 1),
                                        ("e", 0, 100, 2)):
            records += native_record({"type": "LINE", "ticket": 1, "id": key},
                                     {"netName": "A", "layerId": layer, "width": 10,
                                      "startX": start, "startY": 0, "endX": end, "endY": 0})
        path.write_text(records.rstrip("\n|"), encoding="utf-8")
        _, _, tracks = read_tracks(path, "A", None)
        findings = list(contacts(tracks))
        assert len(findings) == 2, findings
        assert abs(findings[0]["centreline_gap_mm"] - 0.172) < 0.0001, findings
        assert findings[1]["ids"] == ["c", "d"]
        first, second = folder / "a.json", folder / "b.json"
        first.write_text('{"pins":{"U1":{"1":"VCC","2":""}}}', encoding="utf-8")
        cmd = [sys.executable, str(ROOT / "review" / "compare_netlists.py"), str(first), str(second)]
        for data, code in ((first.read_text(), 0), ('{"pins":{"U1":{"1":"GND","2":""}}}', 1),
                           ('{"pins":{}}', 2)):
            second.write_text(data, encoding="utf-8")
            proc = subprocess.run(cmd, capture_output=True)
            assert proc.returncode == code, proc.stderr
        # Use the desktop export shape for a missing footprint and a later circuit revision.
        parts = {"U26": {"8": "CFG"}, "J17": {"1": "VCC", "2": ""}}
        def export(pin_map, path):
            data = {ref: {"props": {"Designator": ref},
                          "pinInfoMap": {pin: {"net": net} for pin, net in pins.items()}}
                    for ref, pins in pin_map.items()}
            path.write_text(json.dumps({"components": data}), encoding="utf-8")

        export(parts, first)
        export({"U26": parts["U26"]}, second)
        missing = subprocess.run(cmd, capture_output=True)
        assert missing.returncode == 1 and b"J17" in missing.stdout
        revised = {**parts, "R145": {"1": "CFG", "2": "GND"}, "C174": {"1": "CFG", "2": "GND"}}
        export(revised, first)
        export(parts, second)
        stale = subprocess.run(cmd, capture_output=True)
        assert stale.returncode == 1 and b"R145" in stale.stdout and b"C174" in stale.stdout
        export(revised, second)
        assert subprocess.run(cmd, capture_output=True).returncode == 0
    print("PASS: track geometry, 0.172 mm gap, layer isolation, J17 absence, two-part ECO and pin maps")


if __name__ == "__main__":
    main()
