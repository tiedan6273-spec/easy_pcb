"""针对分支配长、回读续跑、制造版本的离线冒烟测试。"""
from collections import defaultdict
import json
import math
from pathlib import Path
import sys
import tempfile
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "review"))
sys.path.insert(0, str(ROOT / "simulation"))
from differential import measure, span
from checkpoint import check, digest
from verify_post_pour import verify


class Fixture:
    order = [1, 2]
    layers = {1: {"order": 1}, 2: {"order": 3}}
    physical = {1: dict(zIndex=1, thickness=1), 361: dict(zIndex=2, thickness=39),
                2: dict(zIndex=3, thickness=1)}
    sha = "f"*64
    uuid = "board"

    def __init__(self):
        self.objects = defaultdict(list)
        self.net_pins = defaultdict(set)
        self.pins = {}
        for net, y in (("P", 0), ("M", 100)):
            for ref, x, dy, layer in (("IC", 0, 0, 1), ("D", 10, 0, 1),
                                     ("A", 50, 0, 2), ("B", 30, 20, 2)):
                name = ref + "/" + net
                self.pins[name] = dict(pin=name, layer_id=layer, xy_mil=[x, y+dy],
                                       inscribed_radius_mil=2, net=net)
                self.net_pins[net].add(name)
            def line(x0, y0, x1, y1, layer, angle=0):
                fields = dict(layerId=layer, startX=x0, startY=y0+y, endX=x1,
                              endY=y1+y, angle=angle, arcType="DOT", width=4)
                self.objects[net].append(("ARC" if angle else "LINE", str(len(self.objects[net])), fields))
            line(0, 0, 20, 0, 1)
            self.objects[net].append(("VIA", "v", dict(viaType="NORMAL", centerX=20, centerY=y)))
            line(20, 0, 50, 0, 2)
            line(30, 0, 30, 20, 2, 90 if net == "P" else 0)

    def pin(self, name):
        return self.pins[name]


def geometry():
    board = Fixture()
    args = (["IC/P", "IC/M"], [["A", "A/P", "A/M"], ["B", "B/P", "B/M"]], ["D/P","D/M"], .01)
    q = measure(board, *args)
    a, b = q["orientations"]
    assert a["within_length_limit"] and not b["within_length_limit"]
    assert a["esd_inline"] and b["esd_inline"]
    assert abs(a["positive_mm"] - 90*.0254) < 1e-9
    assert abs(b["delta_mm"] - 20*.0254*(math.pi/math.sqrt(8)-1)) < 1e-9
    assert abs(span((0,0), (2,0), -180)-math.pi) < 1e-10
    board.objects["P"][1][2]["viaType"] = "BLIND"
    try:
        measure(board, *args)
    except ValueError:
        pass
    else:
        raise AssertionError("未支持的过孔不得被计作普通孔")


def receipts(tmp):
    idx = tmp/"工程.eprj3"
    idx.write_text(json.dumps(dict(profile=dict(pcbs={"a": {}}, sheets={"b": {}}))),"utf8")
    board = tmp/"板.epcb2"
    board.write_text('{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"a"}|\n',"utf8")
    cam = tmp/"制造.zip"
    with ZipFile(cam, "w") as z:
        z.writestr("a.GTL", "example")
    meta = dict(engine="fixture", pcb_document_uuid="a", drc_api_flags=[True, False, True],
                project_index_sha256=digest(idx), board_sha256=digest(board), cam_sha256=digest(cam))
    native = tmp/"复核.zip"
    def write(drc):
        with ZipFile(native, "w") as z:
            z.writestr("工程与规则设置.json", json.dumps(meta))
            z.writestr("current-drc.json", json.dumps(drc))
            z.writestr("current-pcb.json", '{"U.1":"X"}')
    write([])
    assert check(idx, board, native, cam)["requested_checks_ok"]
    write([{"name":"open"}])
    assert not check(idx, board, native, cam)["requested_checks_ok"]
    write([])
    report = tmp/"数据.json"
    report.write_text(json.dumps(meta),"utf8")
    assert verify(board, cam, [report], [])["all_match"]
    meta["gerber_sha256"] = "0"*64
    report.write_text(json.dumps(meta),"utf8")
    assert not verify(board, cam, [report], [])["all_match"]
    assert not verify(board, cam, [], [report])["all_match"]
    del meta["cam_sha256"]
    meta["gerber_sha256"] = digest(cam)
    report.write_text(json.dumps(meta),"utf8")
    assert verify(board, cam, [report], [])["all_match"]
    with ZipFile(cam, "w") as z:
        z.writestr("a.GTL", "changed")
    assert not check(idx, board, native, cam)["requested_checks_ok"]
    assert not verify(board, cam, [report], [])["all_match"]
    board.write_text(board.read_text("utf8")+"\n","utf8")
    assert not check(idx, board, native)["requested_checks_ok"]


if __name__ == "__main__":
    geometry()
    with tempfile.TemporaryDirectory() as working:
        receipts(Path(working))
    print("分叉、圆弧、过孔、未加载原理图、DRC 非空、过期板源和制造哈希核查通过")
