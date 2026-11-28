"""Exercise the unplaced entry point, fixed obstacle, pad-net check and repeatability."""
import copy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hardware" / "placement"))
from place import Search
from trial_loops import solve

data = json.loads((ROOT / "hardware/placement/example.json").read_text(encoding="utf8"))
assert all("start" not in part for part in data["parts"].values())
search = Search(data)
plans = [search.solve(weights, 26, 6) for weights in data["profiles"].values()]
assert plans[0]["poses"] != plans[1]["poses"]
for p in plans:
    assert set(p["poses"]) == set(data["parts"])
    (missing, length), _ = solve(data, p["poses"], 0.3, 0.15, 0.15)
    assert missing == 0 and length > 0
assert search.solve(data["profiles"]["A"], 26, 6) == plans[0]
bad = copy.deepcopy(data)
bad["parts"]["Q1"]["pads"]["D"][2] = "wrong net"
try:
    Search(bad)
except ValueError as error:
    assert "Different nets" in str(error)
else:
    raise AssertionError("Different-net endpoint accepted")
print("PASS: empty start, two profiles, net identity, geometry, loop trial and repeatability")
