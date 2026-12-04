"""检查本机 Run API Gateway，可按需启动已安装的 Bridge。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener


def local_health(port):
    try:
        opener = build_opener(ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/health", timeout=0.8) as reply:
            data = json.load(reply)
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError, URLError):
        return {}


def gateway_status():
    ports = range(49620, 49630)
    with ThreadPoolExecutor(max_workers=len(ports)) as pool:
        services = [{"port": port, "windows": info.get("edaWindowCount", 0)}
                    for port, info in zip(ports, pool.map(local_health, ports))
                    if info.get("service") == "easyeda-bridge"]
    if any(service["windows"] for service in services):
        state = "connected"
    else:
        state = "waiting_for_editor" if services else "service_missing"
    return {"state": state, "services": services}


def start_gateway(api_dir):
    script = api_dir / "scripts/bridge-server.mjs"
    node = shutil.which("node")
    if not node:
        raise ValueError("需要现有的 Node.js")
    if not script.is_file() or not (api_dir / "node_modules/ws/package.json").is_file():
        raise ValueError("缺少 Bridge 或 ws。用 --api-dir 指向已经安装依赖的 EasyEDA API 目录")
    log_dir = Path(tempfile.mkdtemp(prefix="pcb-workbench-gateway-"))
    log_file = log_dir / "bridge.log"
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
    with log_file.open("wb") as log:
        proc = subprocess.Popen([node, str(script)], cwd=api_dir, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT, **kwargs)
    return proc, log_file


def default_api_dir():
    skill_dir = Path(os.environ.get("CODEX_HOME") or Path.home()/".codex") / "skills"
    candidates = [
        Path(os.environ.get("LOCALAPPDATA", Path.home())) / "pcb-design-workbench/easyeda-api-0394d633",
        skill_dir / "magpie-skills/.skills/easyeda-api",
        skill_dir / "easyeda-api",
    ]
    return next((p for p in candidates if (p/"scripts/bridge-server.mjs").is_file()
                 and (p/"node_modules/ws/package.json").is_file()), candidates[0])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", action="store_true", help="仅在未找到服务时启动 Bridge")
    parser.add_argument("--api-dir", type=Path, help="已有 EasyEDA API 及 npm 依赖的目录")
    parser.add_argument("--wait", type=int, default=35, help="启动后最多等待多少秒让客户端重连")
    args = parser.parse_args()
    if args.wait < 0:
        parser.error("--wait 不能小于 0")
    report = gateway_status()
    if not args.start:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    api_dir = args.api_dir or default_api_dir()
    proc = None
    if report["state"] == "service_missing":
        try:
            proc, log = start_gateway(api_dir.resolve())
        except (OSError, ValueError) as error:
            print(json.dumps({**report, "error": str(error)}, ensure_ascii=False))
            return 1
    deadline = time.monotonic() + args.wait
    while report["state"] != "connected" and time.monotonic() < deadline:
        time.sleep(min(1, max(0, deadline - time.monotonic())))
        report = gateway_status()
        if proc and proc.poll() is not None and not report["services"]:
            break
    if proc:
        report.update({"started_pid": proc.pid, "log": str(log), "process_exit": proc.poll()})
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(report["state"] != "connected")


if __name__ == "__main__":
    raise SystemExit(main())
