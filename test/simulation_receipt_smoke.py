"""Focused offline smoke only. Supply workbench Python and ngspice; no PCB writes."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

BASE=Path(__file__).resolve().parents[1]/"simulation"
def put(p,v):p.write_text(json.dumps(v,allow_nan=False),encoding="utf8")
def read(p):return json.loads(p.read_text(encoding="utf8"))
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()


def main():
    with tempfile.TemporaryDirectory(prefix="local-evidence-smoke-") as tmp:
        w=Path(tmp); board=BASE/"examples"/"trace-via-coupon.epcb2"
        dr=BASE/"examples"/"native-dc.json"
        rc=w/"rc.json";put(rc,{"r_ohm":1,"c_f":2.2e-6})
        def cli(label, expected, args):
            proc=subprocess.run([sys.executable,"-B",*map(str,args)],capture_output=True,encoding="utf8",cwd=w,
                                env={**os.environ,"PYTHONUTF8":"1"},timeout=90)
            if proc.returncode!=expected: raise AssertionError(f"{label}: got {proc.returncode} expected {expected}: {proc.stdout} {proc.stderr}")
            print(label, "exit", proc.returncode)
            return json.loads(proc.stdout)
        def ev(label,code,mode,model,config,bundle,*flags,used_board=board):
            rec=cli(label,code,[BASE/"validate_receipt.py",mode,model,"--board",used_board,"--config",config,"--bundle",bundle,*flags])
            assert rec["whole_board_validated"] is False
            return rec
        for model,config in (("rc-step",rc),("native-dc",dr)):
            out=w/model
            ev("run-"+model,0,"run",model,config,out)
            assert ev("replay-"+model,0,"verify",model,config,out,"--evidence-only")["solver_status"]=="local_replay_verified"
        out=w/"rc-step"; fake=w/"fake";fake.mkdir()
        put(fake/"receipt.json",{"board_sha256":sha(board),"gerber_sha256":sha(rc)})
        ident=BASE/"verify_post_pour.py"
        assert cli("legacy-hash-only",3,[ident,board,rc,"--paired",fake/"receipt.json"])["solver_status"]=="not_verified"
        assert cli("explicit-input-identity",0,[ident,board,rc,"--paired",fake/"receipt.json","--identity-only"])["all_match_scope"]=="input_identity_only"
        ev("hash-only-is-not-solve",2,"verify","rc-step",rc,fake,"--evidence-only")
        for tag in ("missing-wave","wrong-port","nan-wave","short-window","convergence","forged-metric","wrong-board"):
            dest=w/tag;shutil.copytree(out,dest)
            rec=read(dest/"receipt.json"); wave=dest/"wave.dat"; layout=board
            if tag=="missing-wave": wave.unlink()
            if tag in {"wrong-port","nan-wave","short-window"}:
                lines=wave.read_text(encoding="ascii").splitlines()
                if tag=="wrong-port":lines[0]=lines[0].replace("v(out)","v(else)")
                elif tag=="nan-wave":lines[8]=lines[8].split()[0]+" NaN NaN"
                else:lines=lines[:-40]
                wave.write_text("\n".join(lines)+"\n",encoding="ascii")
                rec["outputs"]["wave.dat"]=sha(wave)
            if tag=="convergence":
                log=dest/"ngspice.log";log.write_bytes(log.read_bytes()+b"\ntransient analysis aborted\n")
                rec["outputs"]["ngspice.log"]=sha(log)
            if tag=="forged-metric":rec["metrics"]["final_v"]=99
            if tag=="wrong-board":
                layout=w/"different.epcb2";layout.write_bytes(board.read_bytes()+b"\n")
            put(dest/"receipt.json",rec)
            ev(tag,2,"verify","rc-step",rc,dest,"--evidence-only",used_board=layout)
        criteria=w/"criteria.json";c={"model":"rc-step","basis":"analytical nominal RC coupon test, not a design limit",
                                     "metrics":{"rise_10_90_s":[4.8e-6,4.9e-6]}}
        put(criteria,c)
        assert ev("positive-test-bound",0,"verify","rc-step",rc,out,"--criteria",criteria)["design_status"]=="local_criteria_met"
        c["metrics"]["rise_10_90_s"]=[0,1e-8];put(criteria,c)
        assert ev("threshold-failed",1,"verify","rc-step",rc,out,"--criteria",criteria)["design_status"]=="local_criteria_failed"
        dc=w/"native-dc";rec=read(dc/"receipt.json");fake_sol=read(dc/"solution.json")
        fake_sol["paths"][0]["edges"][0]["current_fraction"]=0
        put(dc/"solution.json",fake_sol);rec["outputs"]["solution.json"]=sha(dc/"solution.json");put(dc/"receipt.json",rec)
        ev("altered-dc-replayed",2,"verify","native-dc",dr,dc,"--evidence-only")
    print("Focused local simulation receipt smoke passed.")


if __name__=="__main__":main()
