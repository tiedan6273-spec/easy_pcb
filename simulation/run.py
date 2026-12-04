"""运行一组可追溯的电路工况，保留网表、波形、ngspice 日志与结果。"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

MODEL_DIR = Path(__file__).resolve().parent / "models"
SYNTHETIC = """* Illustrative linear bead, uncalibrated. Not a manufacturer model.
.subckt GENERIC_BEAD p n
Rdc p x 0.03
Lb x n 180n
Rloss x n 140
Cp x n 1.2p
.ends GENERIC_BEAD"""
PARAM = re.compile(r"([a-z][a-z0-9_]*)=([-+.\dEe]+)")
SIGNED = {"ambient_c", "skin_c", "hot_c", "start_v", "end_v"}
ALLOW_ZERO = {"idle_a", "self_w", "ripple_peak_v", "load_w", "max_charge_a", "ambient_rh", "board_return_ohm"}


def find_ngspice(explicit=None):
    program = explicit or os.environ.get("NGSPICE")
    if program:
        return shutil.which(program)
    found = shutil.which("ngspice_con") or shutil.which("ngspice")
    if found or os.name != "nt" or "LOCALAPPDATA" not in os.environ:
        return found
    standard = Path(os.environ["LOCALAPPDATA"]) / "Programs/ngspice-47/Spice64/bin/ngspice_con.exe"
    return str(standard) if standard.is_file() else None


def parse_params(netlist, overrides):
    lines = netlist.splitlines()
    defaults = {name: float(raw) for line in lines if line.startswith(".param ")
                for name, raw in PARAM.findall(line)}
    values = defaults.copy()
    for setting in overrides:
        key, sep, raw = setting.partition("=")
        if not sep or key not in values:
            raise ValueError(f"未知参数 {setting}。可用参数 {', '.join(values)}")
        number = float(raw)
        if not math.isfinite(number):
            raise ValueError(f"{key} 必须是有限数")
        if key not in SIGNED and (number < 0 or (number == 0 and key not in ALLOW_ZERO)):
            raise ValueError(f"{key} 取值超出模型范围")
        values[key] = number
    if values.get("efficiency", 1) > 1 or values.get("ambient_rh", 0) > 100:
        raise ValueError("效率和相对湿度超出范围")
    if "edge_s" in values and values["edge_s"] > 5e-6:
        raise ValueError("此网表的固定采样窗口要求上升时间不超过 5 µs")
    if "end_v" in values and values["end_v"] == values["start_v"]:
        raise ValueError("栅极阶跃的起点与终点相同")
    rewritten = [PARAM.sub(lambda m: f"{m[1]}={values[m[1]]:.15g}", line)
                 if line.startswith(".param ") else line for line in lines]
    return "\n".join(rewritten) + "\n", values


def sample(x, y, target, *, logarithmic=False):
    for i in range(1, len(x)):
        if x[i - 1] <= target <= x[i]:
            segment = (math.log(target / x[i - 1]) / math.log(x[i] / x[i - 1])
                       if logarithmic else (target - x[i - 1]) / (x[i] - x[i - 1]))
            return y[i - 1] + segment * (y[i] - y[i - 1])
    raise ValueError(f"目标采样点 {target:g} 在计算范围外")


def crossing(x, y, target, rising=True, logarithmic=False):
    for i in range(1, len(y)):
        start, end = y[i-1:i+1]
        reached = start < target <= end if rising else end <= target < start
        if reached:
            fraction = (target - start) / (end - start)
            if logarithmic:
                return x[i - 1] * (x[i] / x[i - 1]) ** fraction
            return x[i - 1] + fraction * (x[i] - x[i - 1])
    return None


def metrics(case, p, columns):
    x, y, *others = columns
    if case == "load-step":
        steady = [v for t, v in zip(x, y) if 67e-6 <= t <= 79e-6]
        return {"minimum_v": min(y), "maximum_v": max(y),
                "steady_ripple_vpp": max(steady) - min(steady)}
    if case == "i2c":
        lo = crossing(x, y, 0.3 * p["vdd_v"])
        hi = crossing(x, y, 0.7 * p["vdd_v"])
        return {"low_v": y[0], "rise_30_70_ns": None if lo is None or hi is None else (hi-lo)*1e9}
    if case == "audio-input":
        gain = sample(x, y, 1000, logarithmic=True)
        right = next(i for i, freq in enumerate(x) if freq >= 1000)
        return {"tf_gain_1khz_db": gain, "fm_gain_1khz_db": sample(x, others[0], 1000, logarithmic=True),
                "upper_3db_hz": crossing(x[right:], y[right:], gain - 3, rising=False, logarithmic=True),
                "unloaded_corner_hz": 1 / (2 * math.pi * p["filter_ohm"] * p["filter_f"])}
    if case == "speaker-rf":
        levels = [sample(x, v, 98e6, logarithmic=True) for v in (y, *others)]
        return {"bypass_db": levels[0], "bead_db": levels[1], "bead_cap_db": levels[2],
                "extra_attenuation_at_98mhz_db": levels[1] - levels[2]}
    if case == "thermal":
        return {"time_s": x[-1], "probe_c": y[-1], "relative_humidity_percent": others[0][-1]}
    if case == "power-priority":
        return {"available_w": p["input_v"]*p["limit_a"]*p["efficiency"],
                "load_w": y[-1], "charge_a": others[0][-1], "battery_supplement_w": others[1][-1]}
    normalized = [(v - p["start_v"]) / (p["end_v"] - p["start_v"]) for v in y]
    lo = crossing(x, normalized, .10)
    hi = crossing(x, normalized, .90)
    return {"gate_min_v": min(y), "gate_max_v": max(y),
            "edge_10_90_ns": None if lo is None or hi is None else (hi - lo)*1e9}


def execute(args):
    if args.out.exists():
        raise ValueError(f"输出目录已存在，请换一个新目录。{args.out}")
    source = MODEL_DIR / (args.case + ".cir")
    netlist, values = parse_params(source.read_text(encoding="utf8"), args.set)
    bead_provenance = None
    if args.bead_model and args.case != "speaker-rf":
        raise ValueError("磁珠模型只适用于 speaker-rf")
    if args.case == "speaker-rf":
        if args.bead_model:
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]*", args.bead_name):
                raise ValueError("磁珠子电路名称无效")
            model_bytes = args.bead_model.read_bytes()
            bead_provenance = {"subckt": args.bead_name, "file": args.bead_model.name,
                               "sha256": hashlib.sha256(model_bytes).hexdigest()}
            netlist = netlist.replace("* @bead_model@", ".include vendor.mod").replace("@bead_name@", args.bead_name)
        else:
            bead_provenance = {"subckt": "GENERIC_BEAD", "source": "synthetic uncalibrated RLC"}
            netlist = netlist.replace("* @bead_model@", SYNTHETIC).replace("@bead_name@", "GENERIC_BEAD")
    engine = find_ngspice(args.ngspice)
    if not engine:
        raise ValueError("找不到 ngspice，请设置 --ngspice 或 NGSPICE")
    engine = shutil.which(engine) or str(Path(engine).resolve(strict=True))
    board_hash = hashlib.sha256(args.board.read_bytes()).hexdigest() if args.board else None
    with tempfile.TemporaryDirectory(prefix="pcb-spice-") as temp:
        work = Path(temp)
        if args.bead_model:
            (work / "vendor.mod").write_bytes(model_bytes)
        (work / "case.cir").write_text(netlist, encoding="ascii")
        proc = subprocess.run([engine, "-b", "case.cir"], cwd=work, capture_output=True, timeout=120)
        log = proc.stdout + proc.stderr
        waveform = work / "wave.dat"
        if proc.returncode or not waveform.is_file() or re.search(rb"(?im)^\s*(?:fatal|error):", log):
            raise ValueError("ngspice 求解失败\n" + log.decode(errors="replace")[-1800:])
        lines = waveform.read_text(encoding="ascii").splitlines()
        header = lines[0].split()
        rows = [list(map(float, row.split())) for row in lines[1:] if row.strip()]
        if not rows or any(len(row) != len(header) or not all(map(math.isfinite, row)) for row in rows):
            raise ValueError("波形不完整或出现非有限数值")
        result = {"case": args.case, "parameters_si": values, "board_sha256": board_hash,
                  "netlist_sha256": hashlib.sha256((work/"case.cir").read_bytes()).hexdigest(),
                  "bead": bead_provenance, "columns": header, "samples": len(rows),
                  "metrics": metrics(args.case, values, list(zip(*rows)))}
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="result-", dir=args.out.parent) as stage:
            ready = Path(stage)/"results"
            ready.mkdir()
            for name in ("case.cir", "wave.dat"):
                shutil.copyfile(work/name, ready/name)
            (ready/"ngspice.log").write_bytes(log)
            (ready/"result.json").write_text(json.dumps(result, indent=2, allow_nan=False), encoding="utf8")
            ready.rename(args.out)
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("case", choices=sorted(f.stem for f in MODEL_DIR.glob("*.cir")))
    cli.add_argument("--set", action="append", default=[], metavar="NAME=NUMBER")
    cli.add_argument("--out", type=Path)
    cli.add_argument("--parameters", action="store_true", help="查看该模型的 SI 默认参数")
    cli.add_argument("--ngspice", help="ngspice / ngspice_con 的可执行文件")
    cli.add_argument("--board", type=Path, help="本工况取参所依据的板文件，用于记录校验码")
    cli.add_argument("--bead-model", type=Path, help="经授权的独立双端子 SPICE 子电路文件")
    cli.add_argument("--bead-name", default="BLM21PG121SN1")
    try:
        args = cli.parse_args()
        if args.parameters:
            template = (MODEL_DIR/(args.case+".cir")).read_text(encoding="utf8")
            print(json.dumps(parse_params(template, args.set)[1], indent=2))
        elif args.out:
            print(json.dumps(execute(args)["metrics"], indent=2))
        else:
            cli.error("请指定 --out 或 --parameters")
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        cli.exit(2, f"{exc}\n")
