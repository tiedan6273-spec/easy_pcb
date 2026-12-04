"""Read one EasyEDA PCB in millimetres, compare foundry rules, or export a routing plan."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
UPSTREAM = HERE / "upstream"
sys.path.insert(0, str(UPSTREAM / "scripts"))
import fab_rules

EXTENSION = "eext/lpiot-routing-check/release/lpiot-routing-check_v0.1.0.eext"


def extension_source():
    artifact = UPSTREAM / EXTENSION
    manifest = json.loads((HERE / "upstream-files.json").read_text(encoding="utf-8"))
    if hashlib.sha256(artifact.read_bytes()).hexdigest() != manifest["files"][EXTENSION]:
        raise ValueError("布线扩展与锁定的发行件不同，请核对校验清单")
    with ZipFile(artifact) as package:
        return package.read("dist/index.js").decode("utf-8")


def read_native(args):
    """Run only the locked extension's read adapter through the documented CLI."""
    source = extension_source()
    start = source.index("// src/eda.ts")
    end = source.index("  async function locate(", start)
    # The bundled adapter uses the editor's mil geometry and converts it to mm.
    code = source[start:end] + r"""
const pcb = await eda.dmt_Pcb.getCurrentPcbInfo();
if (!pcb || pcb.name !== __CLI__.args.name) throw Error('当前 PCB 与期望名称不符');
const result = await readBoard();
const observed = await eda.pcb_PrimitiveVia.getAll();
const holes = observed.map(v => ({
 net: v.getState_Net(), outer_mm: mm(v.getState_Diameter()),
 drill_mm: mm(v.getState_HoleDiameter())
}));
const api = eda.pcb_Document;
const grouped = ['beginCommandGroup','commitCommandGroup','rollbackCommandGroup']
 .every(name => typeof api[name] === 'function');
return {...result, kind:'easyeda-workbench-board', pcb:{name:pcb.name, uuid:pcb.uuid},
  vias_mm:holes, command_group_api:grouped};
"""
    binary = args.cli or shutil.which("lceda-pro") or shutil.which("lceda-pro.exe")
    if not binary:
        raise ValueError("未找到嘉立创命令行，请提供 --cli")
    command = [binary, "invoke", "--session", args.session, "--code", code,
               "--args", json.dumps({"name": args.pcb}, ensure_ascii=False), "--timeout", "60000"]
    result = subprocess.run(command, encoding="utf-8", errors="replace", capture_output=True, timeout=75)
    try:
        reply = json.loads(result.stdout.strip())
    except (ValueError, TypeError) as exc:
        raise ValueError("嘉立创命令行未返回 JSON，请核对当前会话") from exc
    if result.returncode or not reply.get("ok"):
        raise ValueError(str(reply.get("error", "原生读板失败")))
    return reply["value"]


def snapshot(path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if data.get("kind") != "easyeda-workbench-board" or data.get("board", {}).get("units") != "mm":
        raise ValueError("需要本工具 read 生成的毫米快照")
    return data


def review_snapshot(path):
    """Run the released extension's pure check and preview on a local snapshot."""
    board = snapshot(path)["board"]
    source = extension_source()
    start = source.index("// src/core/geom.ts")
    end = source.index("// src/ai.ts", start)
    run_core = source[start:end] + r"""
const fs = require('node:fs');
const board = JSON.parse(fs.readFileSync(0, 'utf8'));
const report = analyze(board);
const order = routingOrder(board.nets, report.classes);
const preview = planFix(board);
process.stdout.write(JSON.stringify({report, order, preview}));
"""
    node = shutil.which("node")
    if not node:
        raise ValueError("运行发行版检查与修复预览需要 Node.js")
    with tempfile.TemporaryDirectory(prefix="pcb-extension-review-") as work:
        program = Path(work) / "core.cjs"
        program.write_text(run_core, encoding="utf-8")
        result = subprocess.run([node, str(program)], input=json.dumps(board), capture_output=True,
                                encoding="utf-8", errors="replace", timeout=75)
    if result.returncode:
        raise ValueError("布线扩展检查失败：" + result.stderr.strip())
    return json.loads(result.stdout)


def route_plan(data):
    board = data["board"]
    plan = {"units": "mm", "ydown": False, "layers": board["layers"], "segs": [], "vias": [], "pads": []}
    for net in board["nets"]:
        name = net["name"]
        for seg in net["segs"]:
            plan["segs"].append([*seg[:6], name, bool(seg[6])])
        for via in net["vias"]:
            plan["vias"].append([*via[:3], name])
        for pad in net["pads"]:
            plan["pads"].append({"ref": pad["ref"], "pin": pad["pin"], "layer": pad["l"],
                "x": pad["x"], "y": pad["y"], "w": pad["w"], "h": pad["h"],
                "rot": pad["rot"], "shape": pad["shape"], "net": name})
    return plan


def foundry_report(args):
    data = snapshot(args.input)
    board = data["board"]
    design = fab_rules.read_design(args.rules or [])
    widths, sizes = {}, {}
    for net in board["nets"]:
        for seg in net["segs"]:
            row = widths.setdefault(round(seg[5], 8), [0, net["name"]])
            row[0] += 1
    for via in data["vias_mm"]:
        size = round(via["outer_mm"], 8), round(via["drill_mm"], 8)
        if min(size) <= 0:
            raise ValueError("存在零尺寸过孔，请核对快照")
        row = sizes.setdefault(size, [0, via["net"]])
        row[0] += 1
    design["actual"] = {"layers": len(board["layers"]),
                        "tracks": sorted([k, *v] for k, v in widths.items()),
                        "vias": sorted([*k, *v] for k, v in sizes.items())}
    profile = fab_rules.load_profile(args.profile)
    report = fab_rules.check(design, profile, len(board["layers"]), args.copper_oz)
    report["pcb"] = data["pcb"]
    report["coverage"] = {"measured": ["走线线宽", "过孔内外径"], "rule_files": design["files"],
                          "to_review": ["铜边净距与板边净距", "通孔焊盘环宽", "阻焊桥", "槽孔及层间能力"]}
    return report


def save_json(path, data):
    target = Path(path)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False) as output:
        tmp = Path(output.name)
        try:
            json.dump(data, output, ensure_ascii=False, indent=2, allow_nan=False)
            output.write("\n")
        except BaseException:
            output.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="task", required=True)
    read = commands.add_parser("read", help="读取当前活动 PCB 的实线、过孔和焊盘")
    read.add_argument("--session", required=True)
    read.add_argument("--pcb", required=True, help="当前 PCB 的名字，按原生工程精确匹配")
    read.add_argument("--cli")
    review = commands.add_parser("review", help="用扩展发行版原算法离线检查读板快照、排序并生成修复预览")
    review.add_argument("input")
    plan = commands.add_parser("plan", help="转换为上游布线约束、检查和修复工具的中立走线计划")
    plan.add_argument("input")
    fab = commands.add_parser("fab", help="将原生实测几何和可选导出规则与板厂档案对照")
    fab.add_argument("input")
    fab.add_argument("--profile")
    fab.add_argument("--rules", nargs="+", help="原生规则导出或带单位的工艺规则 CSV")
    fab.add_argument("--copper-oz", type=float, required=True)
    for sub in (read, review, plan, fab):
        sub.add_argument("-o", "--output", required=True)
    args = parser.parse_args()
    if args.task == "read":
        output = read_native(args)
    elif args.task == "review":
        output = review_snapshot(args.input)
    elif args.task == "plan":
        output = route_plan(snapshot(args.input))
    else:
        if not args.copper_oz > 0:
            parser.error("铜厚 oz 必须为正")
        output = foundry_report(args)
    save_json(args.output, output)
    return int(args.task == "fab" and any(item["sev"] == "P0" for item in output["findings"]))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
