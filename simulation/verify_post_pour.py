"""核对求解记录中的 SHA-256 是否对应指定的重铺 PCB 和制造包。"""
import argparse
import hashlib
import json
from pathlib import Path


def digest(path):
    with path.open("rb") as source:
        h = hashlib.sha256()
        for block in iter(lambda: source.read(1024*1024), b""):
            h.update(block)
    return h.hexdigest()


def verify(board, gerber, paired, board_only):
    expected = {"board_sha256": digest(board), "gerber_sha256": digest(gerber)}
    rows = []
    for path, require_gerber in [(p, True) for p in paired] + [(p, False) for p in board_only]:
        receipt = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(receipt, dict):
            raise ValueError(f"{path} 需要包含校验字段的 JSON 对象")
        # Native exports also use cam_sha256. Verify every declared alias, even
        # in board-only mode. A paired record cannot omit both fields.
        aliases = [k for k in ("gerber_sha256", "cam_sha256") if k in receipt]
        keys = ["board_sha256"] + (aliases or (["gerber_sha256"] if require_gerber else []))
        mismatches = [k for k in keys
                      if str(receipt.get(k, "")).lower() != expected.get(k, expected["gerber_sha256"])]
        rows.append({"file": str(path), "checked": keys, "mismatches": mismatches})
    matched = bool(rows) and all(not row["mismatches"] for row in rows)
    return {**expected, "all_match": matched, "identity_match": matched,
            "all_match_scope": "input_identity_only", "solver_status": "not_verified",
            "whole_board_validated": False, "results": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", type=Path)
    parser.add_argument("gerber", type=Path)
    parser.add_argument("--paired", type=Path, nargs="+", default=[], help="须有 board_sha256 和 gerber_sha256 或 cam_sha256，双字段均核对")
    parser.add_argument("--board-only", type=Path, nargs="+", default=[], help="仅从板源取几何的截面或 SPICE 工况")
    parser.add_argument("--identity-only", action="store_true", help="仅检查文件身份，不证明真实求解")
    args = parser.parse_args()
    if not (args.paired or args.board_only):
        parser.error("请提供至少一份求解记录")
    try:
        result = verify(args.board, args.gerber, args.paired, args.board_only)
    except (OSError, ValueError) as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit((0 if args.identity_only else 3) if result["all_match"] else 1)
