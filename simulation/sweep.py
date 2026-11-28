"""批量运行工况表，将电路、每个参数组合及其结果放入同一个新目录。"""
import argparse
import hashlib
from itertools import product
import json
from pathlib import Path
import tempfile

from run import execute


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("config", type=Path, help="包含 case、series 及 axes 的 JSON")
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--board", type=Path, help="与参数来源板核对 SHA-256")
    cli.add_argument("--ngspice")
    cli.add_argument("--bead-model", type=Path)
    cli.add_argument("--bead-name", default="BLM21PG121SN1")
    args = cli.parse_args()
    cfg = json.loads(args.config.read_text(encoding="utf-8-sig"))
    if args.board and cfg.get("parameter_source_sha256"):
        if hashlib.sha256(args.board.read_bytes()).hexdigest() != cfg["parameter_source_sha256"]:
            cli.error("工况参数来源与指定板 SHA-256 不同")
    if args.out.exists():
        cli.error("请指定新输出目录")
    kind = cfg["case"]
    if kind not in {p.stem for p in (Path(__file__).parent/"models").glob("*.cir")}:
        cli.error("未知模型")
    axes = cfg.get("axes", {})
    if not cfg.get("series") or any(not values for values in axes.values()):
        cli.error("缺少工况或扫描值")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sweep-", dir=args.out.parent) as temp:
        root = Path(temp)/"results"
        root.mkdir()
        rows = []
        for series in cfg["series"]:
            for combination in product(*axes.values()):
                overlap = set(series["set"]) & set(axes)
                if overlap:
                    cli.error(f"固定参数与扫描轴重复 {sorted(overlap)}")
                params = {**series["set"], **dict(zip(axes, combination))}
                folder = f"case-{len(rows)+1:03d}"
                options = argparse.Namespace(case=kind, set=[f"{k}={v}" for k,v in params.items()],
                                             out=root/folder, board=args.board, ngspice=args.ngspice,
                                             bead_model=args.bead_model, bead_name=args.bead_name)
                result = execute(options)
                rows.append({"label": series["name"], "case_dir": folder,
                             "settings": params, "metrics": result["metrics"]})
        summary = {"case": kind, "parameter_source_sha256": cfg.get("parameter_source_sha256"),
                   "board_sha256": result["board_sha256"], "count": len(rows), "cases": rows}
        (root/"summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False,
                                                   allow_nan=False), encoding="utf8")
        root.rename(args.out)
    print(f"{len(rows)} cases -> {args.out/'summary.json'}")


if __name__ == "__main__":
    main()
