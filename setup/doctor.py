"""逐项检查本次调用使用的解释器、工具和可选的本地编辑器连接。"""
import argparse
import importlib
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "simulation"))
from run import find_ngspice


def executable(env_names, commands, candidates=()):
    for variable in env_names:
        if os.environ.get(variable):
            return shutil.which(os.environ[variable])
    for command in commands:
        match = shutil.which(command)
        if match:
            return match
    return next((str(p) for p in candidates if p.is_file()), None)


def output(binary, *args):
    if not binary:
        return ""
    try:
        with tempfile.TemporaryDirectory() as cwd:
            run = subprocess.run([binary, *args], cwd=cwd, capture_output=True, timeout=20)
        if run.returncode:
            return ""
        return (run.stdout + run.stderr).decode("utf-8", errors="replace").strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def local_health(port):
    try:
        opener = build_opener(ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/health", timeout=0.8) as reply:
            data = json.load(reply)
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError, URLError):
        return {}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--desktop", action="store_true", help="另查客户端 doctor 的实际连接状态")
    parser.add_argument("--bridges", action="store_true", help="另查回环 HTTP Bridge 和已连入的窗口或扩展")
    args = parser.parse_args()
    print(f"Python {sys.version.split()[0]}  {sys.executable}")
    issues = []
    for line in (ROOT / "setup/requirements.txt").read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        dist, expected = line.split("==")
        try:
            importlib.import_module("PIL" if dist.lower() == "pillow" else dist)
            actual = importlib.metadata.version(dist)
            print(f"{dist} {actual}" + ("" if expected == actual else f"  随包验证版 {expected}"))
        except (ImportError, OSError):
            issues.append(f"{dist} 需要安装或修复，见 setup/requirements.txt")
    node = output(shutil.which("node"), "--version")
    if node:
        print("Node.js", node)
    else:
        issues.append("Node.js 未就绪，工程生成和布线桥需要 Node.js")
    spice = find_ngspice()
    description = output(spice, "--version")
    version_line = next((s.strip(" *") for s in description.splitlines() if "ngspice-" in s.lower()), "")
    if version_line:
        print(f"{version_line}  {spice}")
    else:
        issues.append("ngspice 未返回版本，请将 NGSPICE 指向命令行可执行文件")
    program_files = Path(os.environ.get("ProgramFiles", "."))
    cli = executable(["LCEDA_PRO_CLI", "EASYEDA_PRO_CLI"], ["lceda-pro", "easyeda-pro"],
                     [program_files / "lceda-pro/lceda-pro.exe", program_files / "EasyEDA Pro/easyeda-pro.exe"])
    if not cli:
        issues.append("嘉立创 CLI 未定位，打开客户端并设置 LCEDA_PRO_CLI")
    else:
        print("嘉立创 CLI", cli)
        if args.desktop:
            value = {}
            for response in output(cli, "doctor").splitlines():
                if response.startswith("{"):
                    record = json.loads(response)
                    if record.get("ok"):
                        value = record.get("value") or {}
                        break
            if value.get("connected"):
                print("原生连接成功，bridgeVersion", value.get("bridgeVersion", "未提供"))
            else:
                issues.append("原生 CLI 未报告已连接，打开客户端并检查服务，再运行 --desktop")
    if args.bridges:
        with ThreadPoolExecutor(max_workers=10) as pool:
            gateways = list(pool.map(local_health, range(49620, 49630)))
        matches = [x for x in gateways if x.get("service") == "easyeda-bridge"]
        print("通用 Gateway 已连窗口数", sum(x.get("edaWindowCount", 0) for x in matches))
        port = int(os.environ.get("LPIOT_HTTP_PORT", "49732"))
        info = local_health(port)
        print("布线扩展 HTTP 模式", "已连扩展" if info.get("extension") is True else "未查到已连接的扩展")
    for issue in issues:
        print("[待处理]", issue)
    print("离线生成、库查询和实际编辑读写分别用安装指南中的样板验证。")
    return int(bool(issues))


if __name__ == "__main__":
    sys.exit(main())
