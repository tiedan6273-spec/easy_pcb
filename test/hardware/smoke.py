"""Run the hardware CLI smoke on anonymous fixtures after unpacking the skill."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
FIX = Path(__file__).resolve().parent / "fixture"
UP = ROOT / "hardware/upstream"
SCRIPTS = UP / "scripts"
ASSETS = UP / "assets"


def run(script, *args, expected=(0,)):
    proc = subprocess.run([sys.executable, "-B", str(script), *map(str, args)], cwd=ROOT,
                          env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"},
                          capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    if proc.returncode not in expected:
        raise RuntimeError(f"{script.name} returned {proc.returncode}\n{proc.stdout}\n{proc.stderr}")
    return proc.stdout


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    manifest = load(ROOT / "hardware/upstream-files.json")
    patches = manifest.get("local_patches", {})
    assert set(patches).issubset(manifest["files"])
    for relative, sha in manifest["files"].items():
        patch = patches.get(relative)
        if patch is not None:
            assert patch["upstream_sha256"] == sha and patch.get("reason"), relative
        expected = patch["packaged_sha256"] if patch else sha
        assert hashlib.sha256((UP / relative).read_bytes()).hexdigest() == expected, relative
    with ZipFile(next((UP / "eext/lpiot-routing-check/release").glob("*.eext"))) as bundle:
        assert bundle.testzip() is None
        assert json.loads(bundle.read("extension.json"))["version"] == "0.1.0"
        assert bundle.getinfo("dist/index.js").file_size > 0 and bundle.getinfo("iframe/index.html").file_size > 0
    report = {"upstream_files":len(manifest["files"]), "extension_version":"0.1.0"}
    with tempfile.TemporaryDirectory(prefix="pcb-hardware-check-") as out:
        out = Path(out)
        budget = json.loads(run(SCRIPTS / "power_budget.py", ASSETS / "power-budget-example.json", "--json"))
        assert len(budget["rows"]) > 1
        run(SCRIPTS / "hw_calc.py", "i2c-pullup", "--vdd", 3.3, "--cb-pf", 75, "--speed", "400k")
        run(SCRIPTS / "hw_calc.py", "jitter", "--fin-mhz", 10, "--tj-ps", 5)
        source = FIX / "native.json"
        tool = ROOT / "hardware/board.py"
        native, plan = out / "fab.json", out / "plan.json"
        extension_report = out / "extension.json"
        run(tool, "review", source, "-o", extension_report)
        release = load(extension_report)
        assert len(release["report"]["metrics"]) == 14 and len(release["order"]) == 2
        assert release["preview"]["changes"] == []
        report["release_score"] = release["report"]["score"]
        oblique = load(source)
        link = oblique["board"]["nets"][0]
        link["segs"][0][4] += 2
        link["pads"][1]["y"] += 2
        altered = out / "oblique.json"
        altered.write_text(json.dumps(oblique), encoding="utf-8")
        run(tool, "review", altered, "-o", extension_report)
        changes = load(extension_report)["preview"]["changes"]
        assert len(changes) == 1 and changes[0]["net"] == "LINK"
        assert len(changes[0]["remove"]) == 1 and len(changes[0]["add"]) >= 2
        report["release_preview_new_segments"] = len(changes[0]["add"])
        run(tool, "fab", source, "--copper-oz", 1, "--rules", FIX / "rule-table.csv", "-o", native)
        fab = load(native)
        tracks = next(item for item in fab["items"] if item["label"]=="实际最小线宽")
        via = next(item for item in fab["items"] if item["key"]=="via")
        assert abs(tracks["value"]-0.254) < 1e-6 and via["value"] == [0.3048,0.6604]
        assert any(item["key"]=="clearance" for item in fab["items"])
        report["native_track_and_via_mm"]=[tracks["value"],*via["value"]]
        run(SCRIPTS / "fab_rules.py", "emit", "--tier", "standard", "--layers", 4, "-o", out)
        assert (out / "netclasses.md").is_file()
        run(SCRIPTS / "fab_rules.py","import", ASSETS / "fab-profiles/jlcpcb.json", "-o", out / "profile.json")
        assert load(out / "profile.json")["tiers"]
        run(tool, "plan", source, "-o", plan)
        assert len(load(plan)["segs"])==4
        lint = SCRIPTS / "route_lint.py"
        run(lint, "constraints", plan, "-o", out/"constraints.json")
        run(lint, "order", plan, "--json", out/"order.json")
        run(lint, "lint", plan, "--json", out/"lint.json", expected=(0,1))
        assert load(out/"lint.json")["metrics"] and load(out/"order.json")
        bad = {"units":"mm","layers":["TOP","BOTTOM"],"segs":[["TOP",1,1,6,4,0.25,"LINK"]],
               "pads":[{"ref":"R1","pin":"1","net":"LINK","layer":"TOP","x":1,"y":1,"w":0.5,"h":0.5},
                       {"ref":"R2","pin":"2","net":"LINK","layer":"TOP","x":6,"y":4,"w":0.5,"h":0.5}]}
        (out/"bend.json").write_text(json.dumps(bad),encoding="utf-8")
        run(lint, "gate",out/"bend.json",expected=(1,))
        run(SCRIPTS / "route_fix.py",out/"bend.json","-o",out/"fixed.json","--diff",out/"diff.json")
        run(lint, "gate",out/"fixed.json")
        report["fixed_segments"]=len(load(out/"fixed.json")["segs"])
        copper=out/"copper.json"
        run(SCRIPTS / "extract_copper.py", "--gerber", FIX/"top.gtl", FIX/"bottom.gbl",
            "--outline", FIX/"outline.gko", "--ipc356", FIX/"pads.d356", "--res",0.1, "--cells",40,"-o",copper)
        pack=load(copper)
        assert len(pack["layers"])==2 and {n["name"] for n in pack["nets"]}=={"LINK","GND"}
        assert all(len(n["pads"])==2 and len(n["segs"])==1 for n in pack["nets"])
        for verifier in (False,True):
            target=out/("verify.html" if verifier else "layout.html")
            args=["--verifier","--copper",copper] if verifier else []
            layout = FIX/"layout.json" if verifier else ASSETS/"layout-project-example.json"
            run(SCRIPTS/"make_layout_project.py",layout,*args,"-o",target)
            assert target.stat().st_size>10000
        report["gerber_layers_nets_pads"]=[2,2,4]
    print(json.dumps(report,ensure_ascii=False))


if __name__ == "__main__":
    main()
