"""Replay two explicit local physics models. A matching digest is never a solver result."""
import argparse
import json
import math
import re
import subprocess
import tempfile
from pathlib import Path

from verify_post_pour import digest

SCHEMA = "pcb-local-evidence/v1"
FILES = {"rc-step": ("case.cir", "wave.dat", "ngspice.log", "version.log"),
         "native-dc": ("geometry.json", "solution.json")}
BASE = Path(__file__).resolve().parent


def need(condition, reason):
    if not condition:
        raise ValueError(reason)


def obj(path):
    def pairs(items):
        out = {}
        for key, val in items:
            need(key not in out, "duplicate JSON key: " + key)
            out[key] = val
        return out
    def nonfinite(val):
        raise ValueError("non-finite JSON: " + val)
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=pairs,
                      parse_constant=nonfinite)


def emit(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf8")


def num(x):
    need(type(x) in (int, float) and math.isfinite(x), "expected finite numeric value")
    return x


def rc_spec(cfg):
    need(isinstance(cfg, dict) and set(cfg) == {"r_ohm", "c_f"}, "rc-step config requires r_ohm and c_f only")
    r, c = num(cfg["r_ohm"]), num(cfg["c_f"])
    need(0 < r and 0 < c and 1e-12 <= r*c <= 1e4, "RC time constant outside supported range")
    return r, c, r*c


def deck(cfg):
    r, c, tau = rc_spec(cfg)
    return (f"Local unloaded RC: external component values; not a board/charger model\n"
            f"Vsrc src 0 pulse(0 1 {tau/10:.15g} {tau/1000:.15g} {tau/1000:.15g} {tau*20:.15g} {tau*40:.15g})\n"
            f"Rseries src out {r:.15g}\nCshunt out 0 {c:.15g}\n.control\nset wr_singlescale\n"
            f"set wr_vecnames\nset numdgt=12\ntran {tau/100:.15g} {tau*12:.15g}\n"
            "wrdata wave.dat v(src) v(out)\nquit\n.endc\n.end\n")


def rc_metrics(where, cfg):
    from run import crossing
    tau = rc_spec(cfg)[2]
    need((where/"case.cir").read_text(encoding="ascii") == deck(cfg), "unrecognized netlist")
    log = (where/"ngspice.log").read_text(encoding="utf8", errors="replace")
    need(not re.search(r"(?im)\b(?:fatal|error|aborted|singular matrix|timestep too small|convergence failed)\b", log),
         "solver log contains an error or convergence failure")
    lines = (where/"wave.dat").read_text(encoding="ascii").splitlines()
    need(lines and lines[0].lower().split() == ["time", "v(src)", "v(out)"], "missing or wrong waveform columns")
    rows = [list(map(float, line.split())) for line in lines[1:] if line.strip()]
    need(len(rows) >= 700 and all(len(row)==3 and all(math.isfinite(v) for v in row) for row in rows), "incomplete or nonfinite wave")
    need([int(n) for n in re.findall(r"No\. of Data Rows\s*:\s*(\d+)", log, re.I)] == [len(rows)], "log/wave row counts differ")
    t, src, out = zip(*rows)
    need(t[0] == 0 and abs(t[-1]/tau-12)<1e-5 and all(0<(b-a)/tau<0.011 for a,b in zip(t,t[1:])), "wave window/step invalid")
    for time, start, value in rows:
        s = min(1., max(0., (time/tau-.1)/.001))
        need(abs(start-s) < 1e-5 and abs(value-(1-math.exp(-max(0., time/tau-.1)))) < .002,
             "stimulus or response does not match local RC physics")
    lo, hi = crossing(t,out,.1), crossing(t,out,.9)
    need(lo is not None and hi is not None and abs((hi-lo)/(math.log(9)*tau)-1)<.002, "RC rise time inconsistent")
    return {"rise_10_90_s": hi-lo, "final_v": out[-1]}


def engine_id(model):
    import platform
    from importlib.metadata import version
    codes = ["validate_receipt.py", "verify_post_pour.py"] + (["run.py"] if model=="rc-step" else ["native_dc.py", "copper.py"])
    result = {"python":platform.python_version(), "code":{f:digest(BASE/f) for f in codes}}
    if model == "rc-step":
        from run import find_ngspice
        exe = find_ngspice()
        need(exe, "ngspice unavailable")
        result["ngspice_sha256"] = digest(Path(exe))
    else:
        result["packages"] = {p:version(p) for p in ("scipy","numpy","shapely")}
    return result


def run_local(model, where, board, cfg):
    if model == "rc-step":
        from run import find_ngspice
        exe = find_ngspice()
        need(exe, "ngspice unavailable")
        version = subprocess.run([exe,"--version"], cwd=where, capture_output=True, timeout=15)
        ver = version.stdout+version.stderr
        need(version.returncode==0 and re.search(rb"(?i)ngspice[- ]\d+",ver), "unrecognized ngspice version")
        (where/"version.log").write_bytes(ver)
        (where/"case.cir").write_text(deck(cfg), encoding="ascii")
        # Run only the generated allowlisted deck, never execute a receipt or its netlist.
        proc = subprocess.run([exe,"-n","-b","case.cir"], cwd=where, capture_output=True, timeout=30)
        (where/"ngspice.log").write_bytes(proc.stdout+proc.stderr)
        need(proc.returncode==0, f"ngspice exited {proc.returncode}")
        return rc_metrics(where,cfg)
    from native_dc import extract
    from copper import calculate
    need(isinstance(cfg,dict) and len(cfg.get("nets",[]))==1, "one declared local native net required")
    net = cfg["nets"][0]
    need(net["source"] in net["pads"] and net["sink"] in net["pads"] and not net.get("ports"),
         "require declared pad terminals for this local validator")
    need(len(net["operating_points"])==1, "one declared operating point required")
    op=net["operating_points"][0]
    need(num(op["current_a"])>0 and -100<=num(op["copper_c"])<=200, "require physical nonzero test current/temperature")
    geometry=extract(board,cfg)
    solution=calculate(geometry)
    emit(where/"geometry.json", geometry)
    emit(where/"solution.json", solution)
    route=solution["paths"][0]
    operating=route["operating_points"][0]
    r=num(route["r_ohm_20c"])
    need(r>0 and all(e["kind"] in ("trace","via") and num(e["r_ohm_20c"])>0 for e in route["edges"]), "unsupported edge")
    loss=sum(num(e["current_fraction"])**2*e["r_ohm_20c"] for e in route["edges"])
    need(math.isclose(r,loss,rel_tol=1e-6,abs_tol=1e-12), "DC energy balance failed")
    return {"r_ohm_20c":r, "drop_v":num(operating["drop_v"]), "loss_w":num(operating["loss_w"])}


def status(model):
    return {"schema":SCHEMA, "model":model, "scope": "unloaded_local_rc" if model=="rc-step" else "single_named_trace_via_path",
            "whole_board_validated":False,"solver_status":"not_verified","design_status":"not_evaluated"}


def validate(mode, model, board, config, bundle, criteria=None):
    cfg=obj(config)
    data=status(model)
    binding={"schema":SCHEMA,"model":model,"board_sha256":digest(board),"config_sha256":digest(config),"dependencies":engine_id(model)}
    bundle=Path(bundle)
    if mode=="run":
        need(not bundle.exists(), "bundle exists; no overwrite")
        with tempfile.TemporaryDirectory(dir=bundle.parent) as tmp:
            work=Path(tmp)/"results";work.mkdir()
            metrics=run_local(model,work,board,cfg)
            need(binding["board_sha256"]==digest(board) and binding["config_sha256"]==digest(config), "inputs changed during solve")
            row={**binding,"outputs":{f:digest(work/f) for f in FILES[model]},"metrics":metrics,"solver_exit":0}
            emit(work/"receipt.json",row)
            work.rename(bundle)
        return {**data,"solver_status":"local_run_completed","metrics":metrics}
    rec=obj(bundle/"receipt.json")
    need(all(rec.get(k)==v for k,v in binding.items()) and type(rec.get("solver_exit")) is int and rec["solver_exit"]==0,
         "wrong board/config/model/implementation or missing successful exit")
    need(rec.get("outputs")=={f:digest(bundle/f) for f in FILES[model]}, "missing, stale or altered solver outputs")
    if model=="rc-step":
        stored=rc_metrics(bundle,cfg)
    else:
        stored=None
    # Rebuild from caller-selected inputs using trusted local code; receipt metadata alone is insufficient.
    with tempfile.TemporaryDirectory(prefix="pcb-local-replay-") as tmp:
        work=Path(tmp)
        replay=run_local(model,work,board,cfg)
        if model=="native-dc":
            for f in FILES[model]:
                need(obj(work/f)==obj(bundle/f), f+" differs from native extraction/solve")
        else:
            need((work/"version.log").read_bytes()==(bundle/"version.log").read_bytes(), "solver version log differs")
    need(binding["board_sha256"]==digest(board) and binding["config_sha256"]==digest(config), "inputs changed during verification")
    for other in [rec.get("metrics"), stored] if stored is not None else [rec.get("metrics")]:
        need(isinstance(other,dict) and set(other)==set(replay) and all(math.isclose(num(other[k]),v,rel_tol=1e-9,abs_tol=1e-18) for k,v in replay.items()), "metrics differ on replay")
    data.update(solver_status="local_replay_verified",metrics=replay,board_sha256=binding["board_sha256"],
                config_sha256=binding["config_sha256"])
    if criteria:
        c=obj(criteria)
        need(set(c)=={"model","metrics","basis"} and c["model"]==model and isinstance(c["basis"],str) and c["basis"].strip(), "criteria require model, basis and metrics")
        need(isinstance(c["metrics"],dict) and 0<len(c["metrics"])<=len(replay), "at least one independent bound required")
        checks={}
        for name, limits in c["metrics"].items():
            need(name in replay and isinstance(limits,list) and len(limits)==2, "unknown metric or malformed bounds")
            low,high=map(num,limits);need(low<=high,"reversed limits")
            checks[name]=low<=replay[name]<=high
        data.update(design_status="local_criteria_met" if all(checks.values()) else "local_criteria_failed",checks=checks,criteria_sha256=digest(criteria))
    return data


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=["run","verify"]);p.add_argument("model",choices=list(FILES))
    for name in ("board","config","bundle"):p.add_argument("--"+name,type=Path,required=True)
    g=p.add_mutually_exclusive_group();g.add_argument("--criteria",type=Path);g.add_argument("--evidence-only",action="store_true")
    a=p.parse_args()
    if a.mode=="verify" and not(a.criteria or a.evidence_only):p.error("verify requires --criteria or explicit --evidence-only")
    if a.mode=="run" and (a.criteria or a.evidence_only):p.error("bounds are verified independently in verify mode")
    try:
        result=validate(a.mode,a.model,a.board,a.config,a.bundle,a.criteria)
    except (OSError,ValueError,TypeError,KeyError,IndexError,ImportError,ArithmeticError,subprocess.SubprocessError) as exc:
        print(json.dumps({**status(a.model),"reason":str(exc)},ensure_ascii=True));return 2
    print(json.dumps(result,ensure_ascii=True));return int(result["design_status"]=="local_criteria_failed")


if __name__=="__main__":
    raise SystemExit(main())
