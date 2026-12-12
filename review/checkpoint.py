"""核查嘉立创文件夹工程和已保存的回读记录。默认不读取原理图页面，不启动 EDA。"""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile, BadZipFile


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def doc_ids(path, kind):
    ids = set()
    with path.open("r", encoding="utf-8-sig") as stream:
        for line in stream:
            head, sep, payload = line.partition("||")
            if sep and 'DOCHEAD' in head and json.loads(head).get('type') == 'DOCHEAD':
                value = json.loads(payload.strip().removesuffix('|'))
                if value.get("docType") == kind:
                    ids.add(value['uuid'])
    return ids


def unpack(z, name):
    if z.namelist().count(name) != 1:
        raise ValueError(f"回读包缺项或重名 {name}")
    return json.loads(z.read(name).decode("utf-8-sig"), object_pairs_hook=unique_pairs)


def unique_pairs(items):
    out = {}
    for key, value in items:
        if key in out:
            raise ValueError(f"重复记录 {key}")
        out[key] = value
    return out


def strict_flags(meta, key):
    value = meta.get(key)
    return isinstance(value, list) and tuple(value) == (True, False, True) and all(type(v) is bool for v in value)


def check(project, board, archive, cam=None, check_sch=False, uuid=None):
    project, board = project.resolve(), board.resolve()
    if not board.is_relative_to(project.parent) or board.suffix.lower() != ".epcb2":
        raise ValueError("请提供本工程目录中的 PCB 文件")
    board_sha, index_sha = digest(board), digest(project)
    index = json.loads(project.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_pairs)
    pcb_ids = index["profile"]["pcbs"]
    if uuid is None:
        if len(pcb_ids) != 1:
            raise ValueError("多板工程必须指定 --uuid")
        uuid = next(iter(pcb_ids))
    if uuid not in pcb_ids or uuid not in doc_ids(board, "PCB"):
        raise ValueError("工程索引与板文档 UUID 不一致")
    with ZipFile(archive) as z:
        meta = unpack(z, "工程与规则设置.json")
        drc = unpack(z, "current-drc.json")
        pins = unpack(z, "current-pcb.json")
        if (not isinstance(drc, list) or not isinstance(pins, dict) or not pins
                or not all(isinstance(v, str) for v in pins.values())):
            raise ValueError("PCB 回读格式无效或缺少引脚")
        same = {
            "project_index": meta.get("project_index_sha256") == index_sha,
            "pcb_uuid": meta.get("pcb_document_uuid") == uuid,
            "board": meta.get("board_sha256") == board_sha,
            "drc_flags": strict_flags(meta, "drc_api_flags"),
        }
        result = dict(pcb_uuid=uuid, board_sha256=board_sha, project_index_sha256=index_sha,
                      engine=meta.get("engine"), matches=same, drc_groups=len(drc), pcb_pin_rows=len(pins),
                      cam="未请求核对", schematic="未读取", next_steps=[])
        todo = result['next_steps']
        if not all(same.values()):
            todo.append("核实工程与规则，重新取得同版 PCB 原生网表和严格 DRC，旧制造包仅供对照")
        elif drc:
            todo.append("读取原生 DRC 的具体对象和原因，处理后复验")
        if cam is not None:
            cam_sha = digest(cam)
            keys = [k for k in ("cam_sha256", "gerber_sha256") if k in meta]
            match = bool(keys) and all(meta[k] == cam_sha for k in keys)
            if match:
                with ZipFile(cam) as data:
                    match = any(not i.is_dir() and i.file_size for i in data.infolist()) and data.testzip() is None
            result.update(cam_sha256=cam_sha, cam=bool(match and all(same.values())))
            if not match and all(same.values()):
                todo.append("回到已重开的同一 PCB 导出制造包，再更新依赖实铜的结果")
        if check_sch:
            pages = {p.relative_to(project.parent).as_posix(): digest(p)
                     for p in (project.parent/"sch").rglob("*.esch2") if p.is_file()}
            erc = unpack(z, "current-erc.json")
            logical = unpack(z, "current-sch.json")
            if not isinstance(logical, dict) or not logical or not isinstance(erc, dict):
                raise ValueError("原理图回读格式无效")
            missing = sorted(k for k, v in logical.items() if k not in pins or pins[k] != v)
            extra = sorted(set(pins) - set(logical))
            checks = dict(page_hashes=bool(pages) and pages == meta.get("schematics"),
                          page_count=len(pages) == len(index["profile"]["sheets"]) == erc.get("pages"),
                          erc_clear=erc.get("issues") == [] and strict_flags(meta, "erc_api_flags"),
                          pin_mismatch=missing, pcb_extra=extra)
            result["schematic"] = checks
            if not checks["page_hashes"] or not checks["page_count"] or not checks["erc_clear"]:
                todo.append("核实原理图版本及既有 ERC，按需重新导出")
            if missing or any(not k.endswith(".") or pins[k] != "" for k in extra):
                todo.append("核实逻辑引脚和新增焊盘差异，禁止直接批量同步")
            if extra:
                result['pin_note'] = "额外的空名空网记录需人工判明机械用途，见 pcb_extra"
    if cam is not None and digest(cam) != cam_sha:
        raise ValueError("检查期间制造文件发生变动")
    if digest(project) != index_sha or digest(board) != board_sha:
        raise ValueError("检查期间工程发生变动，重新选择基线")
    result["requested_checks_ok"] = not todo
    result["scope"] = "仅对已保存的记录做一致性检查。未执行 DRC、ERC、重铺或仿真，未验证重铺顺序及成品性能。"
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("project", type=Path)
    cli.add_argument("board", type=Path)
    cli.add_argument("native", type=Path, help="含工程与规则设置、current-drc 和 current-pcb 的 ZIP")
    cli.add_argument("--uuid")
    cli.add_argument("--cam", type=Path)
    cli.add_argument("--check-sch", action="store_true", help="仅在需要复核既有 ERC 与原理图网表时启用")
    args = cli.parse_args()
    try:
        result = check(args.project, args.board, args.native, args.cam, args.check_sch, args.uuid)
    except (BadZipFile, OSError, TypeError, KeyError, AttributeError, ValueError, RuntimeError) as exc:
        cli.exit(2, f"无法确认输入 {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not result["requested_checks_ok"])


if __name__ == "__main__":
    raise SystemExit(main())
