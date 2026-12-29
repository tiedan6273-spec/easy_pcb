"""Normalize explicitly mapped EDA BOM CSV offline; no automatic variant/SKU assumption."""
import argparse,csv,hashlib,json,re
from pathlib import Path
from budget import obj,index_bom,SCHEMA

PART_FIELDS=("channel","sku","manufacturer","mpn","market","service","warehouse")


def normalize(csv_path,mapping):
    columns=mapping.get("columns",{})
    defaults=mapping.get("defaults",{})
    if not isinstance(columns,dict) or not isinstance(defaults,dict):raise ValueError("columns/defaults必须为对象")
    for key in ("refs","qty_per_board"):
        if not columns.get(key):raise ValueError("必须明确位号和单板数量列")
    delim=mapping.get("delimiter",",")
    if not isinstance(delim,str) or len(delim)!=1:raise ValueError("CSV 分隔符须一个字符")
    enc=mapping.get("encoding","utf-8-sig")
    with open(csv_path,encoding=enc,newline="") as f:
        reader=csv.DictReader(f,delimiter=delim)
        if not reader.fieldnames or len(reader.fieldnames)!=len(set(reader.fieldnames)):
            raise ValueError("CSV 列名缺失或重名")
        if any(v not in reader.fieldnames for v in columns.values()):
            raise ValueError("映射列不存在")
        def value(row,key):
            if key in columns:
                return row.get(columns[key])
            return defaults.get(key)
        truth={str(v).strip().lower() for v in mapping.get("fitted_values",[])}
        falsehood={str(v).strip().lower() for v in mapping.get("dnp_values",[])}
        if truth&falsehood:raise ValueError("装配/DNP映射冲突")
        lines=[]
        for n,row in enumerate(reader,1):
            if None in row:raise ValueError("CSV存在超出表头的列")
            raw=value(row,"refs")
            refs=[x for x in re.split(r"[,;，、\s]+",str(raw or "").strip()) if x]
            # Do not silently expand R1-R5 or infer DNP from an omitted field.
            if any("-" in r for r in refs):
                raise ValueError(f"CSV行 {n}: 位号范围请在原导出或本地明确展开")
            count=int(str(value(row,"qty_per_board")).strip())
            fitted=value(row,"fitted")
            if type(fitted)is not bool:
                v=str(fitted or "").strip().lower()
                if v in truth:fitted=True
                elif v in falsehood:fitted=False
                else:raise ValueError(f"CSV行 {n}: 装配/DNP未确认")
            item={"line_id":str(value(row,"line_id") or "BOM-"+str(n)),"refs":refs,"qty_per_board":count,
                  "fitted":fitted,"assembly":value(row,"assembly"),
                  "part":{k:value(row,"part."+k) for k in PART_FIELDS}}
            j=value(row,"joints_per_part")
            if j is not None and str(j).strip():item["joints_per_part"]=int(str(j).strip())
            lines.append(item)
    result={"schema":SCHEMA,"currency":mapping.get("currency"),"budget":mapping.get("budget"),
            "board":mapping.get("board"),"source_bom_sha256":hashlib.sha256(csv_path.read_bytes()).hexdigest(),
            "lines":lines,"limitations":"用户确认的列映射和装配版本；未独立核对原理图/PCB及物料身份"}
    index_bom(result)
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("csv",type=Path);p.add_argument("mapping",type=Path);p.add_argument("--output",type=Path,required=True)
    args=p.parse_args()
    try:
        result=normalize(args.csv,obj(args.mapping))
        with args.output.open("x",encoding="utf-8") as f:json.dump(result,f,ensure_ascii=False,indent=2)
        print(json.dumps({"lines":len(result["lines"]),"fitted_lines":sum(x["fitted"] for x in result["lines"]),
                          "output":str(args.output),"source_bom_sha256":result["source_bom_sha256"]},ensure_ascii=False))
        return 0
    except (ValueError,KeyError,TypeError,OSError) as e:
        print(json.dumps({"status":"BLOCKED","reason":str(e)},ensure_ascii=False));return 2


if __name__=="__main__":raise SystemExit(main())
