"""在临时目录验证电源、总线、音频、热、铜路及截面的最小工况。"""
import argparse
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile

SIM = Path(__file__).resolve().parents[1] / "simulation"


def call(script, *args):
    proc = subprocess.run([sys.executable, "-B", str(SIM/script), *map(str, args)], capture_output=True)
    if proc.returncode:
        raise RuntimeError(proc.stderr.decode(errors="replace"))
    return proc.stdout


def close(actual, expected, tolerance):
    if not math.isclose(actual, expected, abs_tol=tolerance, rel_tol=0):
        raise ValueError(f"{actual} exceeds tolerance {tolerance} for {expected}")


def smoke(opts):
    with tempfile.TemporaryDirectory(prefix="pcb-sim-smoke-") as temp:
        work = Path(temp)

        def run(case, name="", settings=(), vendor=False):
            target = work/(name or case)
            cmd = [case, "--out", target]
            if opts.ngspice:
                cmd += ["--ngspice", opts.ngspice]
            if vendor:
                cmd += ["--bead-model", opts.bead_model, "--bead-name", "BLM21PG121SN1"]
            for setting in settings:
                cmd.extend(["--set", setting])
            call("run.py", *cmd)
            return json.loads((target/"result.json").read_bytes())["metrics"]

        close(run("load-step")["minimum_v"], 3.189, .002)
        better = run("load-step", "short", ("wire_ohm=.020", "wire_h=8e-8", "local_cap_f=47e-6", "local_esr_ohm=.016"))
        close(better["minimum_v"], 3.261, .002)
        close(run("i2c")["rise_30_70_ns"], 299, 2)
        close(run("audio-input")["upper_3db_hz"], 25680, 300)
        close(run("thermal")["probe_c"], 25.332, .01)
        close(run("power-priority")["battery_supplement_w"], 1.09, .001)
        if run("speaker-rf")["extra_attenuation_at_98mhz_db"] <= 0:
            raise ValueError("合成示例滤波电容未产生预期的衰减")
        if opts.bead_model:
            close(run("speaker-rf", "vendor", vendor=True)["extra_attenuation_at_98mhz_db"], 11.2, .25)
        gate = run("gate-step")
        if not 0 < gate["edge_10_90_ns"] < 100:
            raise ValueError("栅极上升沿超出示例范围")
        for kind in ("copper", "fields"):
            call(kind+".py", SIM/"examples"/(kind+".json"), "--out", work/(kind+".json"))
        dc = json.loads((work/"copper.json").read_bytes())
        close(dc["paths"][0]["operating_points"][0]["drop_v"], .11804, 1e-5)
        close(dc["paths"][1]["operating_points"][0]["drop_v"], .033676, 1e-5)
        close(dc["stereo"]["left_minus_right_db"], .30303, 1e-4)
        close(dc["energy"][0]["allowable_average_w"], 6.66, 1e-6)
        close(dc["kelvin"][0]["pickup_error_percent"], 10, 1e-6)
        field = json.loads((work/"fields.json").read_bytes())
        for section, expected in zip(field["sections"], (49.664, 90.915)):
            close(section["solves"][-1]["impedance_ohm"], expected, .1)
        ideal_sheet = 1.724e-8 / 35e-6 * 3.5 * 1000
        close(field["sheets"][0]["solves"][-1]["resistance_mohm"], ideal_sheet, .02)
    print("PASS: ngspice, DC networks, sensor and battery budgets, field and sheet solves")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ngspice")
    parser.add_argument("--bead-model", help="可选的本地授权村田文件")
    smoke(parser.parse_args())
